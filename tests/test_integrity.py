"""Retries, races, atomicity, crashes, immutability, reconciliation and export."""
import json
import sqlite3
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from unittest import mock

from warehouse import queries, reconcile
from warehouse.commands import Context, execute
from warehouse.common import Conflict, DomainError
from warehouse.db import connect

from .helpers import DbTest

REPO = Path(__file__).resolve().parent.parent

# A separate OS process: waits for the go signal, then issues one command.
CHILD = """
import json, sys
from warehouse.commands import execute
db, command, payload, key = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4]
print("ready", flush=True)
sys.stdin.readline()
try:
    result, replayed = execute(db, command, payload, key)
    print(json.dumps({"ok": True, "result": result, "replayed": replayed}))
except Exception as error:
    print(json.dumps({"ok": False, "error": str(error)}))
"""


class Integrity(DbTest):
    def race(self, jobs):
        procs = [subprocess.Popen([sys.executable, "-c", CHILD, str(self.db), c, json.dumps(p), k], cwd=REPO,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for c, p, k in jobs]
        for p in procs:
            self.assertEqual(p.stdout.readline().strip(), "ready")
        for p in procs:
            p.stdin.write("go\n"), p.stdin.flush()
        return [json.loads(p.communicate(timeout=60)[0]) for p in procs]

    def test_two_processes_race_for_last_units(self):
        orders = [self.order(80), self.order(80)]
        results = self.race([("sales.allocate", {"id": o}, str(uuid.uuid4())) for o in orders])
        self.assertEqual(sorted(r["result"]["allocated"] for r in results), [20, 80])
        self.assertEqual(self.totals(), (100, 100, 0))
        self.assert_reconciled()

    def test_many_threads_never_oversell(self):
        orders = [self.order(9) for _ in range(20)]  # 180 wanted, 100 exist
        errors = []

        def go(order_id):
            try:
                self.do("sales.allocate", {"id": order_id})
            except Exception as error:  # pragma: no cover - reported below
                errors.append(error)

        threads = [threading.Thread(target=go, args=(o,)) for o in orders]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.totals(), (100, 100, 0))
        self.assert_reconciled()

    def test_duplicate_receipt_and_shipment_keys(self):
        po, line = self.purchase(30)
        receipt = {"id": po, "lines": [{"line_id": line, "quantity": 10, "location_id": self.bins["B-01"]}]}
        first = execute(self.db, "purchase.receive", receipt, "receipt-key-1")
        again = execute(self.db, "purchase.receive", receipt, "receipt-key-1")
        self.assertEqual((first[0], True), (again[0], again[1]))
        self.assertEqual(self.totals()[0], 110)

        oid = self.order(20)
        self.do("sales.allocate", {"id": oid})
        ship = {"id": oid, "lines": [{"line_id": self.line(oid)["id"], "quantity": 5}]}
        before = self.movement_count()
        results = self.race([("sales.ship", ship, "ship-key-0001")] * 3)
        self.assertTrue(all(r["ok"] for r in results), results)
        self.assertEqual(sorted(r["replayed"] for r in results), [False, True, True])
        self.assertEqual(self.movement_count(), before + 1)
        self.assertEqual(self.totals(), (105, 15, 90))
        with self.assertRaises(Conflict):  # same key, different request
            self.do("sales.ship", {**ship, "lines": [{**ship["lines"][0], "quantity": 6}]}, "ship-key-0001")

    def test_rejected_key_can_be_retried(self):
        payload = {"product_id": self.products["W-100"], "location_id": self.bins["A-01"],
                   "delta": -70, "reason": "x"}
        with self.assertRaises(DomainError):
            self.do("stock.adjust", payload, "retry-key-01")
        self.do("stock.adjust", {**payload, "delta": -7}, "retry-key-01")
        self.assertEqual(self.totals()[0], 93)

    def test_multi_line_failure_changes_nothing(self):
        oid = self.do("sales.save", {"customer_id": self.customers[0], "lines": [
            {"product_id": self.products["W-100"], "quantity": 10},
            {"product_id": self.products["G-200"], "quantity": 5}]})["id"]
        self.do("sales.confirm", {"id": oid})
        self.do("sales.allocate", {"id": oid})
        first, second = self.read(queries.sales_detail, oid)["lines"]
        before = self.snapshot()
        with self.assertRaises(DomainError):
            self.do("sales.ship", {"id": oid, "lines": [{"line_id": first["id"], "quantity": 10},
                                                        {"line_id": second["id"], "quantity": 6}]})
        self.assertEqual(self.snapshot(), before)

        # An unexpected fault after the first line has already been written.
        real, calls = Context.move, []

        def failing(ctx, *args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise sqlite3.OperationalError("disk I/O error (injected)")
            return real(ctx, *args, **kwargs)

        with mock.patch.object(Context, "move", failing), self.assertRaises(sqlite3.OperationalError):
            self.do("sales.ship", {"id": oid, "lines": [{"line_id": first["id"], "quantity": 10},
                                                        {"line_id": second["id"], "quantity": 5}]})
        self.assertEqual(self.snapshot(), before)

    def test_process_killed_mid_transaction_leaves_no_trace(self):
        po, line = self.purchase(30)
        before = self.snapshot()
        payload = {"id": po, "lines": [{"line_id": line, "quantity": 10, "location_id": self.bins["A-01"]}]}
        script = ("import json, os, sys\n"
                  "from warehouse.commands import Context, execute\n"
                  "real = Context.move\n"
                  "def die(*a, **k):\n    real(*a, **k)\n    os._exit(7)\n"
                  "Context.move = die\n"
                  "execute(sys.argv[1], 'purchase.receive', json.loads(sys.argv[2]), 'crash-key-01')\n")
        done = subprocess.run([sys.executable, "-c", script, str(self.db), json.dumps(payload)], cwd=REPO, timeout=60)
        self.assertEqual(done.returncode, 7)
        self.assertEqual(self.snapshot(), before)
        self.do("purchase.receive", payload, "crash-key-01")  # the retry then posts exactly once
        self.assertEqual(self.totals()[0], 110)
        self.assert_reconciled()

    def test_database_itself_refuses_history_rewrites_and_impossible_stock(self):
        conn = connect(self.db)
        self.addCleanup(conn.close)
        for sql in ("UPDATE stock_movements SET quantity = 1", "DELETE FROM stock_movements",
                    "DELETE FROM order_events", "UPDATE stock SET on_hand = -1",
                    "UPDATE stock SET reserved = on_hand + 1",
                    "INSERT INTO stock_movements(operation_id, product_id, location_id, quantity, kind, created_at)"
                    " VALUES (1, 1, 1, -1000, 'adjustment', 'now')"):
            with self.assertRaises(sqlite3.IntegrityError, msg=sql):
                conn.execute(sql)

    def test_reconciliation_reports_tampering_without_repairing(self):
        conn = connect(self.db)
        conn.execute("UPDATE stock SET on_hand = on_hand + 3 WHERE product_id=? AND location_id=?",
                     (self.products["W-100"], self.bins["A-01"]))
        conn.close()
        report = self.read(reconcile.run)
        self.assertFalse(report["ok"])
        bad = next(c for c in report["checks"] if not c["ok"])
        self.assertEqual(bad["discrepancies"][0], {"sku": "W-100", "bin": "A-01", "current": 63, "ledger": 60})
        self.assertEqual(self.totals()[0], 103, "reconciliation must not repair")

    def test_export_is_complete_and_formula_safe(self):
        self.do("stock.adjust", {"product_id": self.products["W-100"], "location_id": self.bins["A-01"],
                                 "delta": -1, "reason": "=HYPERLINK(1)"})
        movements = self.read(queries.export_csv, "movements")
        self.assertEqual(len(movements.strip().splitlines()), 1 + self.movement_count())
        self.assertIn("'=HYPERLINK(1)", movements)
        self.assertIn(",-1,", movements)
        self.assertIn("W-100,Widget,each,A-01,59,0,59", self.read(queries.export_csv, "stock"))
