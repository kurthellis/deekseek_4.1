"""Run from the checkout root with python -m unittest discover -s tests -v."""

import csv
import io
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from warehouse import queries
from warehouse.__main__ import Server
from warehouse.service import Rejected, Warehouse


class WarehouseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "demo.sqlite"
        self.warehouse = Warehouse(self.path, demo=True)
        self.warehouse.initialize()

    def read(self, function, *args, **kwargs):
        with closing(self.warehouse.connect()) as db, db:
            db.execute("BEGIN")
            return function(db, *args, **kwargs)

    def sql(self, statement):
        return self.read(lambda db: [tuple(row) for row in db.execute(statement)])

    def command(self, action, key=None, **data):
        return self.warehouse.command({"action": action, **data}, key or uuid4().hex)[0]

    def order(self, kind, quantities, party=None, submit=True, **fields):
        order = self.command("draft", kind=kind, party_id=party or (1 if kind == "purchase" else 2),
                             lines=[{"product_id": product, "qty": qty} for product, qty in quantities], **fields)
        if submit:
            self.command("submit", order_id=order["order_id"], revision=1)
        detail = self.read(queries.order_detail, order["order_id"])
        return detail["id"], [line["id"] for line in detail["lines"]]

    def stock(self, sku="W-100"):
        record, = self.read(queries.inventory, query=sku)
        return record["on_hand"], record["reserved"], record["available"]

    def history_count(self):
        return self.sql("SELECT (SELECT COUNT(*) FROM operation), (SELECT COUNT(*) FROM movement), "
                        "(SELECT COUNT(*) FROM order_event)")[0]

    def test_comparable_fixture_workflow_and_database_reopen(self):
        first, (first_line,) = self.order("sale", [(1, 75)])
        second, (second_line,) = self.order("sale", [(1, 40)], party=3, due="2000-01-01")
        purchase, (purchase_line,) = self.order("purchase", [(1, 30)])

        self.assertEqual(self.stock(), (100, 0, 100))
        self.assertEqual(self.command("allocate", order_id=first)["allocated"], 75)
        self.assertEqual(self.command("allocate", order_id=second)["allocated"], 25)
        self.assertEqual(self.stock(), (100, 100, 0))
        second_order = self.read(queries.order_detail, second)
        self.assertEqual(second_order["remaining"] - second_order["reserved"], 15)
        self.assertEqual(self.read(queries.dashboard)["counts"]["late"], 1)

        payload = {"action": "receive", "order_id": purchase,
                   "lines": [{"line_id": purchase_line, "qty": 10, "bin_id": 2}]}
        initial, replay = self.warehouse.command(payload, "purchase-receipt-1")
        self.assertFalse(replay)
        self.assertEqual(self.warehouse.command(payload, "purchase-receipt-1"), (initial, True))
        self.assertEqual(self.read(queries.order_detail, purchase)["remaining"], 20)
        self.assertEqual(self.command("allocate", order_id=second)["allocated"], 10)
        self.assertEqual(self.stock(), (110, 110, 0))
        second_order = self.read(queries.order_detail, second)
        self.assertEqual(second_order["remaining"] - second_order["reserved"], 5)

        payload = {"action": "ship", "order_id": first, "lines": [{"line_id": first_line, "qty": 20}]}
        shipment, replay = self.warehouse.command(payload, "partial-shipment-1")
        self.assertFalse(replay)
        self.assertEqual(self.warehouse.command(payload, "partial-shipment-1"), (shipment, True))
        self.assertEqual(self.stock(), (90, 90, 0))
        first_order = self.read(queries.order_detail, first)
        self.assertEqual((first_order["remaining"], first_order["reserved"], first_order["fulfilled"]), (55, 55, 20))
        self.command("cancel", order_id=first, reason="Customer requested cancellation")
        self.assertEqual(self.stock(), (90, 35, 55))
        first_order = self.read(queries.order_detail, first)
        self.assertEqual((first_order["remaining"], first_order["reserved"], first_order["fulfilled"],
                          first_order["canceled"], first_order["status"]), (0, 0, 20, 55, "Closed with cancellation"))

        shipment_id, = shipment["shipments"]
        body = {"action": "return", "order_id": first, "reason": "Approved unused product",
                "lines": [{"shipment_id": shipment_id, "qty": 5, "bin_id": 1}]}
        returned, _ = self.warehouse.command(body, "customer-return-1")
        self.assertEqual(self.warehouse.command(body, "customer-return-1"), (returned, True))
        self.assertEqual(self.stock(), (95, 35, 60))
        invalid = [("return", {"order_id": first, "reason": "Excess return",
                               "lines": [{"shipment_id": shipment_id, "qty": 16, "bin_id": 1}]}),
                   ("receive", {"order_id": purchase, "lines": [{"line_id": purchase_line, "qty": 21, "bin_id": 2}]}),
                   ("adjust", {"product_id": 1, "bin_id": 2, "qty": -20, "reason": "Would break commitments"}),
                   ("transfer", {"product_id": 1, "bin_id": 1, "to_bin_id": 2, "qty": 61, "reason": "Invalid move"})]
        unchanged = self.history_count()
        for action, fields in invalid:
            with self.subTest(action=action), self.assertRaises(Rejected):
                self.command(action, **fields)
        self.assertEqual(self.history_count(), unchanged)
        self.assertEqual(self.stock(), (95, 35, 60))

        self.command("transfer", product_id=1, bin_id=1, to_bin_id=2, qty=10, reason="Rebalance pick faces")
        self.assertEqual(self.stock(), (95, 35, 60))
        self.assertEqual(self.sql("SELECT on_hand,reserved FROM stock WHERE product_id=1 ORDER BY bin_id"),
                         [(35, 0), (60, 35)])
        self.assertEqual(self.sql(f"SELECT shipment_id FROM movement WHERE id={returned['returns'][0]}"), [(shipment_id,)])
        self.assertEqual(self.read(queries.order_detail, first)["status"], "Closed with cancellation")
        history = self.read(queries.ledger)
        self.warehouse = Warehouse(self.path, demo=True)
        self.warehouse.initialize()
        self.assertEqual(self.stock(), (95, 35, 60))
        self.assertEqual(self.read(queries.ledger), history)
        self.assertTrue(self.read(queries.reconcile)["balanced"])

    def test_multiline_receipt_and_pick_rollback_then_retry(self):
        order, (widget, gasket) = self.order("purchase", [(1, 12), (2, 4)])
        payload = {"action": "receive", "order_id": order,
                   "lines": [{"line_id": widget, "qty": 6, "bin_id": 1},
                             {"line_id": widget, "qty": 6, "bin_id": 2},
                             {"line_id": gasket, "qty": 5, "bin_id": 2}]}
        before = self.history_count()
        with self.assertRaisesRegex(Rejected, "exceeds"):
            self.warehouse.command(payload, "multiline-receipt")
        self.assertEqual(self.history_count(), before)
        self.assertEqual(self.stock(), (100, 0, 100))
        self.assertEqual(self.read(queries.order_detail, order)["remaining"], 16)
        payload["lines"][-1]["qty"] = 4
        self.assertEqual(self.warehouse.command(payload, "multiline-receipt")[0]["status"], "Received")
        payload["lines"][-1]["qty"] = 3
        with self.assertRaisesRegex(Rejected, "different request"):
            self.warehouse.command(payload, "multiline-receipt")

        sale, (widget, gasket) = self.order("sale", [(1, 70), (2, 5)])
        self.command("allocate", order_id=sale)
        count = self.history_count()
        with self.assertRaisesRegex(Rejected, "exceeds"):
            self.command("ship", order_id=sale, lines=[{"line_id": widget, "qty": 70}, {"line_id": gasket, "qty": 6}])
        self.assertEqual(self.history_count(), count)
        self.assertEqual(self.stock(), (112, 70, 42))
        result = self.command("ship", order_id=sale, lines=[{"line_id": widget, "qty": 70}, {"line_id": gasket, "qty": 2}])
        self.assertEqual(len(result["shipments"]), 3)
        self.assertEqual(self.read(queries.order_detail, sale)["remaining"], 3)
        self.assertTrue(self.read(queries.reconcile)["balanced"])

    def test_draft_revision_validation_and_audit_immutability(self):
        order, _ = self.order("sale", [(1, 12)], submit=False)
        edit = {"kind": "sale", "party_id": 3, "order_id": order, "revision": 1,
                "lines": [{"product_id": 2, "qty": 9}], "due": "2026-12-31"}
        self.command("draft", **edit)
        with self.assertRaisesRegex(Rejected, "draft changed"):
            self.command("draft", **edit)
        self.command("submit", order_id=order, revision=2)
        with self.assertRaisesRegex(Rejected, "drafts"):
            self.command("draft", **edit)
        self.assertEqual(self.read(queries.order_detail, order)["requested"], 9)
        for bad in (True, 1.3, 0, -1, 10**10):
            with self.subTest(qty=bad), self.assertRaises(Rejected):
                self.command("draft", kind="sale", party_id=2, lines=[{"product_id": 1, "qty": bad}])
        with self.assertRaises(Rejected):
            self.command("draft", kind="sale", party_id=1, lines=[{"product_id": 1, "qty": 1}])
        with self.assertRaisesRegex(Rejected, "fixed"):
            self.command("master", kind="product", id=1, name="Widget", unit="crate", reorder_point=20)
        with closing(self.warehouse.connect()) as db:
            for table in ("movement", "operation", "order_event"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(f"DELETE FROM {table}")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE line SET requested=requested+1 WHERE order_id=?", (order,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE orders SET reference='changed' WHERE id=?", (order,))

    def test_demo_reset_is_isolated_and_reconciliation_detects_tampering(self):
        working = Warehouse(self.path.with_name("working.sqlite"))
        working.initialize()
        working.command({"action": "master", "kind": "product", "sku": "REAL-01", "name": "Working SKU",
                         "unit": "ea", "reorder_point": 0}, "working-create-1")
        with self.assertRaises(ValueError):
            working.initialize(reset=True)
        with closing(self.warehouse.connect()) as db:
            db.execute("UPDATE stock SET on_hand=on_hand+1 WHERE product_id=1 AND bin_id=1")
        recon = self.read(queries.reconcile)
        self.assertFalse(recon["balanced"])
        row, = recon["stock_errors"]
        self.assertEqual((row["physical"], row["ledger_physical"]), (61, 60))
        self.assertEqual(self.stock(), (101, 0, 101))
        self.warehouse.initialize(reset=True)
        self.assertEqual(self.stock(), (100, 0, 100))
        self.assertTrue(self.read(queries.reconcile)["balanced"])
        with closing(working.connect()) as db:
            self.assertEqual(queries.catalog(db)["products"][0]["sku"], "REAL-01")

    def http_server(self):
        server = Server(self.warehouse, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_http_race_for_last_units_and_simultaneous_retries(self):
        self.command("adjust", product_id=2, bin_id=1, qty=-15, reason="Set up last-unit race")
        first, _ = self.order("sale", [(2, 5)])
        second, _ = self.order("sale", [(2, 5)], party=3)
        url = self.http_server() + "/api/commands"
        barrier = threading.Barrier(2)

        def allocate(order_id, key):
            payload = json.dumps({"action": "allocate", "order_id": order_id}).encode()
            req = Request(url, payload, {"Content-Type": "application/json", "Idempotency-Key": key})
            barrier.wait(timeout=5)
            try:
                with urlopen(req, timeout=10) as response:
                    return response.status, json.load(response)
            except HTTPError as error:
                with error:
                    return error.code, json.load(error)

        with ThreadPoolExecutor(2) as workers:
            futures = [workers.submit(allocate, first, "race-first-order"), workers.submit(allocate, second, "race-second-order")]
            results = [f.result() for f in futures]
        self.assertEqual(sorted(status for status, _ in results), [200, 409])
        self.assertEqual(self.stock("G-200"), (5, 5, 0))

        winner = first if results[0][0] == 200 else second
        winning_key = "race-first-order" if winner == first else "race-second-order"
        before = self.history_count()
        with ThreadPoolExecutor(2) as workers:
            futures = [workers.submit(allocate, winner, winning_key) for _ in range(2)]
            repeats = [f.result() for f in futures]
        self.assertEqual(repeats[0], repeats[1])
        self.assertTrue(repeats[0][1]["replayed"])
        self.assertEqual(self.history_count(), before)

        self.command("adjust", product_id=2, bin_id=1, qty=3, reason="Set up same-key first posting race")
        other = second if winner == first else first
        before = self.history_count()
        with ThreadPoolExecutor(2) as workers:
            futures = [workers.submit(allocate, other, "same-key-new-order") for _ in range(2)]
            results = [f.result() for f in futures]
        self.assertEqual([status for status, _ in results], [200, 200])
        self.assertEqual(sorted(body["replayed"] for _, body in results), [False, True])
        self.assertEqual(results[0][1]["operation_id"], results[1][1]["operation_id"])
        self.assertEqual(self.history_count(), tuple(count + 1 for count in before))
        self.assertEqual(self.stock("G-200"), (8, 8, 0))
        self.assertTrue(self.read(queries.reconcile)["balanced"])

    def test_http_smoke_and_export(self):
        url = self.http_server()
        with urlopen(url) as response:
            self.assertIn(b"Warehouse-001", response.read())
        for asset in ("app.js", "views.js", "forms.js", "styles.css"):
            with urlopen(f"{url}/{asset}") as response:
                self.assertGreater(len(response.read()), 100)
        with urlopen(url + "/api/identity") as response:
            self.assertEqual(json.load(response)["mode"], "demo")
        with urlopen(url + "/api/inventory?bin=2&q=W-100") as response:
            record, = json.load(response)["rows"]
            self.assertEqual(record["available"], 40)
        with urlopen(url + "/api/orders?stage=receiving") as response:
            self.assertEqual(json.load(response)["rows"], [])
        with urlopen(url + "/api/reconcile") as response:
            self.assertTrue(json.load(response)["balanced"])
        with urlopen(url + "/api/inventory.csv") as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            records = list(csv.DictReader(io.StringIO(response.read().decode("utf-8-sig"))))
            self.assertEqual([(r["sku"], r["bin"], int(r["on_hand"])) for r in records],
                             [("G-200", "A-01", 20), ("W-100", "A-01", 60), ("W-100", "B-01", 40)])
        foreign = Request(url + "/api/identity", headers={"Origin": "http://other.example"})
        with self.assertRaises(HTTPError) as error:
            urlopen(foreign)
        self.assertEqual(error.exception.code, 403)
        error.exception.close()


if __name__ == "__main__":
    unittest.main()
