"""Behavioural tests against the real service layer and a real SQLite file (no mocks)."""
import os
import sqlite3
import tempfile
import threading
import unittest

from warehouse import db, queries, seed
from warehouse.services import Conflict, DomainError, Warehouse


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "t.db")
        self.wh = Warehouse(self.path)
        seed.seed(self.wh, extras=False)
        c = self.conn()
        self.W = c.execute("SELECT id FROM product WHERE sku='W-100'").fetchone()[0]
        self.G = c.execute("SELECT id FROM product WHERE sku='G-200'").fetchone()[0]
        self.A = c.execute("SELECT id FROM location WHERE code='A-01'").fetchone()[0]
        self.B = c.execute("SELECT id FROM location WHERE code='B-01'").fetchone()[0]
        self.sup = c.execute("SELECT id FROM supplier").fetchone()[0]
        self.c1, self.c2 = [r[0] for r in c.execute("SELECT id FROM customer ORDER BY id")]
        c.close()

    def tearDown(self):
        self.tmp.cleanup()

    def conn(self):
        return db.connect(self.path)

    def totals(self, pid):
        c = self.conn()
        r = c.execute("SELECT SUM(on_hand), SUM(reserved) FROM stock WHERE product_id=?", (pid,)).fetchone()
        c.close()
        return {"on_hand": r[0], "reserved": r[1], "available": r[0] - r[1]}

    def bin(self, pid, lid):
        c = self.conn()
        r = c.execute("SELECT on_hand, reserved FROM stock WHERE product_id=? AND location_id=?", (pid, lid)).fetchone()
        c.close()
        return tuple(r) if r else (0, 0)

    def so(self, cust, qty, pid=None):
        r = self.wh.create_so({"customer_id": cust, "confirm": True, "lines": [{"product_id": pid or self.W, "qty": qty}]})
        c = self.conn()
        line = c.execute("SELECT id FROM so_line WHERE so_id=?", (r["id"],)).fetchone()[0]
        c.close()
        return r["id"], line

    def line(self, table, col, val):
        c = self.conn()
        r = dict(c.execute(f"SELECT * FROM {table} WHERE {col}=?", (val,)).fetchone())
        c.close()
        return r

    def assertReconciled(self):
        c = self.conn()
        rec = queries.reconciliation(c)
        c.close()
        self.assertTrue(rec["ok"], [ch for ch in rec["checks"] if not ch["ok"]])


class FixtureScenario(Base):
    """README scenario steps 1-5, with expected vs observed values asserted exactly."""

    def test_full_scenario(self):
        self.assertEqual(self.totals(self.W), {"on_hand": 100, "reserved": 0, "available": 100})
        self.assertEqual(self.totals(self.G), {"on_hand": 20, "reserved": 0, "available": 20})
        # 1. allocate 75 then 40
        so1, l1 = self.so(self.c1, 75)
        so2, l2 = self.so(self.c2, 40)
        self.wh.allocate_so(so1)
        r = self.wh.allocate_so(so2)
        self.assertEqual(r["unallocated_qty"], 15)
        self.assertEqual(self.totals(self.W), {"on_hand": 100, "reserved": 100, "available": 0})
        self.assertEqual(self.line("sales_order", "id", so2)["status"], "BACKORDERED")
        # 2. receive 10 of 30 into B-01; allocate up to 10 more to order 2
        po = self.wh.create_po({"supplier_id": self.sup, "issue": True, "lines": [{"product_id": self.W, "qty": 30}]})["id"]
        pl = self.line("po_line", "po_id", po)["id"]
        self.wh.receive_po(po, {"lines": [{"po_line_id": pl, "qty": 10, "location_id": self.B}]})
        self.assertEqual(self.line("po_line", "id", pl)["qty_ordered"] - self.line("po_line", "id", pl)["qty_received"], 20)
        self.assertEqual(self.line("purchase_order", "id", po)["status"], "PARTIAL")
        self.wh.allocate_so(so2, {"lines": [{"so_line_id": l2, "max_qty": 10}]})
        self.assertEqual(self.totals(self.W), {"on_hand": 110, "reserved": 110, "available": 0})
        L2 = self.line("so_line", "id", l2)
        self.assertEqual(L2["qty_ordered"] - L2["qty_reserved"] - L2["qty_shipped"] - L2["qty_canceled"], 5)
        # 3. ship 20 from order 1, then cancel its balance
        ship = self.wh.ship_so(so1, {"lines": [{"so_line_id": l1, "qty": 20}]})
        self.assertEqual(self.totals(self.W), {"on_hand": 90, "reserved": 90, "available": 0})
        self.assertEqual(self.line("so_line", "id", l1)["qty_reserved"], 55)
        self.wh.cancel_so(so1)
        self.assertEqual(self.totals(self.W), {"on_hand": 90, "reserved": 35, "available": 55})
        L1 = self.line("so_line", "id", l1)
        self.assertEqual((L1["qty_shipped"], L1["qty_canceled"], L1["qty_reserved"]), (20, 55, 0))
        self.assertEqual(self.line("sales_order", "id", so1)["status"], "CLOSED")
        # 4. return 5 from that shipment; reject 16 more; transfer 10
        sl = self.line("shipment_line", "shipment_id", ship["shipment_id"])
        self.wh.post_return({"reason": "Customer over-ordered", "lines": [{"shipment_line_id": sl["id"], "qty": 5}]})
        self.assertEqual(self.totals(self.W), {"on_hand": 95, "reserved": 35, "available": 60})
        self.assertEqual(self.line("sales_order", "id", so1)["status"], "CLOSED")  # returns do not reopen demand
        with self.assertRaises(Conflict):
            self.wh.post_return({"reason": "again", "lines": [{"shipment_line_id": sl["id"], "qty": 16}]})
        self.assertEqual(self.totals(self.W)["on_hand"], 95)
        a_free = self.bin(self.W, self.A)[0] - self.bin(self.W, self.A)[1]
        self.assertGreaterEqual(a_free, 10)
        self.wh.transfer({"product_id": self.W, "from_location_id": self.A, "to_location_id": self.B, "qty": 10})
        self.assertEqual(self.totals(self.W), {"on_hand": 95, "reserved": 35, "available": 60})
        self.assertReconciled()
        # 5. restart: a brand-new service object over the same file sees identical state and history
        c = self.conn()
        before = (c.execute("SELECT COUNT(*) FROM movement").fetchone()[0], c.execute("SELECT COUNT(*) FROM op").fetchone()[0])
        c.close()
        wh2 = Warehouse(self.path)
        c = wh2.connect()
        after = (c.execute("SELECT COUNT(*) FROM movement").fetchone()[0], c.execute("SELECT COUNT(*) FROM op").fetchone()[0])
        self.assertEqual(before, after)
        self.assertEqual(c.execute("SELECT SUM(qty) FROM movement WHERE product_id=?", (self.W,)).fetchone()[0], 95)
        c.close()
        self.assertEqual(self.totals(self.W), {"on_hand": 95, "reserved": 35, "available": 60})
        self.assertReconciled()


class Rejections(Base):
    def unchanged(self, fn, exc=DomainError):
        c = self.conn()
        snap = lambda: (list(map(tuple, c.execute("SELECT * FROM stock ORDER BY 1,2"))), c.execute("SELECT COUNT(*) FROM op").fetchone()[0],
                        c.execute("SELECT COUNT(*) FROM movement").fetchone()[0])
        before = snap()
        with self.assertRaises(exc):
            fn()
        self.assertEqual(before, snap())
        c.close()

    def test_excess_receipt_rejected(self):
        po = self.wh.create_po({"supplier_id": self.sup, "issue": True, "lines": [{"product_id": self.W, "qty": 30}]})["id"]
        pl = self.line("po_line", "po_id", po)["id"]
        self.unchanged(lambda: self.wh.receive_po(po, {"lines": [{"po_line_id": pl, "qty": 31, "location_id": self.A}]}))
        self.wh.receive_po(po, {"lines": [{"po_line_id": pl, "qty": 25, "location_id": self.A}]})
        self.unchanged(lambda: self.wh.receive_po(po, {"lines": [{"po_line_id": pl, "qty": 6, "location_id": self.A}]}))

    def test_draft_po_cannot_be_received_and_issued_cannot_be_edited(self):
        po = self.wh.create_po({"supplier_id": self.sup, "lines": [{"product_id": self.W, "qty": 5}]})["id"]
        pl = self.line("po_line", "po_id", po)["id"]
        self.unchanged(lambda: self.wh.receive_po(po, {"lines": [{"po_line_id": pl, "qty": 1, "location_id": self.A}]}))
        self.wh.update_po(po, {"lines": [{"product_id": self.W, "qty": 8}]})
        self.wh.issue_po(po)
        self.unchanged(lambda: self.wh.update_po(po, {"lines": [{"product_id": self.W, "qty": 1}]}))

    def test_invalid_transfer_and_adjustment(self):
        self.unchanged(lambda: self.wh.transfer({"product_id": self.G, "from_location_id": self.A, "to_location_id": self.B, "qty": 21}))
        self.unchanged(lambda: self.wh.transfer({"product_id": self.G, "from_location_id": self.A, "to_location_id": self.A, "qty": 1}))
        self.unchanged(lambda: self.wh.transfer({"product_id": self.G, "from_location_id": self.B, "to_location_id": self.A, "qty": 1}))
        self.unchanged(lambda: self.wh.adjust({"product_id": self.G, "location_id": self.A, "delta": -21, "reason": "count"}))
        self.unchanged(lambda: self.wh.adjust({"product_id": self.G, "location_id": self.A, "delta": -1, "reason": ""}))
        self.unchanged(lambda: self.wh.adjust({"product_id": self.G, "location_id": self.A, "delta": 1.5, "reason": "x"}))
        # reserved stock is a commitment: cannot adjust below it, cannot transfer it
        so, l = self.so(self.c1, 15, self.G)
        self.wh.allocate_so(so)
        self.unchanged(lambda: self.wh.adjust({"product_id": self.G, "location_id": self.A, "counted": 14, "reason": "count"}))
        self.unchanged(lambda: self.wh.transfer({"product_id": self.G, "from_location_id": self.A, "to_location_id": self.B, "qty": 6}))
        self.wh.adjust({"product_id": self.G, "location_id": self.A, "counted": 15, "reason": "cycle count"})
        self.assertEqual(self.bin(self.G, self.A), (15, 15))
        self.assertReconciled()

    def test_ship_more_than_reserved_and_cancel_after_ship(self):
        so, l = self.so(self.c1, 10, self.G)
        self.unchanged(lambda: self.wh.ship_so(so, {"lines": [{"so_line_id": l, "qty": 1}]}))
        self.wh.allocate_so(so)
        self.unchanged(lambda: self.wh.ship_so(so, {"lines": [{"so_line_id": l, "qty": 11}]}))
        self.wh.ship_so(so, {"lines": [{"so_line_id": l, "qty": 10}]})
        self.assertEqual(self.line("sales_order", "id", so)["status"], "SHIPPED")
        self.unchanged(lambda: self.wh.cancel_so(so))

    def test_posted_history_is_append_only(self):
        c = self.conn()
        with self.assertRaises(sqlite3.IntegrityError):
            c.execute("UPDATE movement SET qty = qty + 1")
        with self.assertRaises(sqlite3.IntegrityError):
            c.execute("DELETE FROM op")
        with self.assertRaises(sqlite3.IntegrityError):  # CHECK: reserved <= on_hand
            c.execute("UPDATE stock SET reserved = on_hand + 1")
        c.close()


class Idempotency(Base):
    def test_duplicate_receipt_and_shipment_with_same_key(self):
        po = self.wh.create_po({"supplier_id": self.sup, "issue": True, "lines": [{"product_id": self.W, "qty": 30}]})["id"]
        pl = self.line("po_line", "po_id", po)["id"]
        body = {"lines": [{"po_line_id": pl, "qty": 10, "location_id": self.B}]}
        r1 = self.wh.receive_po(po, body, "rcv-1")
        r2 = self.wh.receive_po(po, body, "rcv-1")
        self.assertFalse(r1["replayed"]); self.assertTrue(r2["replayed"]); self.assertEqual(r1["op_id"], r2["op_id"])
        self.assertEqual(self.line("po_line", "id", pl)["qty_received"], 10)
        self.assertEqual(self.totals(self.W)["on_hand"], 110)
        with self.assertRaises(Conflict):  # same key, different request
            self.wh.receive_po(po, {"lines": [{"po_line_id": pl, "qty": 11, "location_id": self.B}]}, "rcv-1")
        so, l = self.so(self.c1, 20)
        self.wh.allocate_so(so)
        s = {"lines": [{"so_line_id": l, "qty": 5}]}
        self.wh.ship_so(so, s, "ship-1"); self.wh.ship_so(so, s, "ship-1")
        self.assertEqual(self.line("so_line", "id", l)["qty_shipped"], 5)
        self.assertEqual(self.totals(self.W)["on_hand"], 105)
        self.assertReconciled()

    def test_failed_request_is_not_remembered(self):
        """An invalid request posts nothing, so a corrected retry with the same key may succeed."""
        g = {"product_id": self.G, "from_location_id": self.A, "to_location_id": self.B}
        with self.assertRaises(Conflict):
            self.wh.transfer(dict(g, qty=99), "t-1")
        self.wh.transfer(dict(g, qty=5), "t-2")
        self.assertEqual(self.bin(self.G, self.B), (5, 0))


class Atomicity(Base):
    def test_failure_mid_multiline_shipment_rolls_back_everything(self):
        so = self.wh.create_so({"customer_id": self.c1, "confirm": True, "lines": [{"product_id": self.W, "qty": 10}, {"product_id": self.G, "qty": 5}]})["id"]
        self.wh.allocate_so(so)
        c = self.conn(); ls = [r[0] for r in c.execute("SELECT id FROM so_line WHERE so_id=? ORDER BY line_no", (so,))]; c.close()
        def boom(stage, i):
            if stage == "ship" and i == 1:
                raise RuntimeError("simulated crash after second line written")
        self.wh.fault_hook = boom
        before = (self.totals(self.W), self.totals(self.G))
        with self.assertRaises(RuntimeError):
            self.wh.ship_so(so, {"lines": [{"so_line_id": ls[0], "qty": 10}, {"so_line_id": ls[1], "qty": 5}]}, "ship-x")
        self.wh.fault_hook = None
        self.assertEqual(before, (self.totals(self.W), self.totals(self.G)))
        c = self.conn()
        self.assertEqual(c.execute("SELECT COUNT(*) FROM shipment").fetchone()[0], 0)
        self.assertIsNone(c.execute("SELECT 1 FROM op WHERE idem_key='ship-x'").fetchone())
        c.close()
        # retry with the same key after the fault succeeds exactly once
        self.wh.ship_so(so, {"lines": [{"so_line_id": ls[0], "qty": 10}, {"so_line_id": ls[1], "qty": 5}]}, "ship-x")
        self.assertEqual(self.totals(self.W)["on_hand"], 90)
        self.assertReconciled()

    def test_invalid_second_line_rejects_whole_receipt(self):
        po = self.wh.create_po({"supplier_id": self.sup, "issue": True, "lines": [{"product_id": self.W, "qty": 5}, {"product_id": self.G, "qty": 5}]})["id"]
        c = self.conn(); ls = [r[0] for r in c.execute("SELECT id FROM po_line WHERE po_id=? ORDER BY line_no", (po,))]; c.close()
        with self.assertRaises(Conflict):
            self.wh.receive_po(po, {"lines": [{"po_line_id": ls[0], "qty": 5, "location_id": self.A}, {"po_line_id": ls[1], "qty": 9, "location_id": self.A}]})
        self.assertEqual(self.totals(self.W)["on_hand"], 100)
        self.assertEqual(self.line("po_line", "id", ls[0])["qty_received"], 0)


class Concurrency(Base):
    def test_race_for_last_units_two_connections(self):
        """Many threads, each with its own Warehouse object (own connections), compete for 20 G-200."""
        orders = [self.so(c, 15, self.G)[0] for c in (self.c1, self.c2, self.c1, self.c2, self.c1, self.c2)]
        barrier = threading.Barrier(len(orders))
        errors = []
        def go(so):
            wh = Warehouse(self.path)
            barrier.wait()
            try:
                wh.allocate_so(so)
            except Exception as e:  # pragma: no cover - reported below
                errors.append(e)
        ts = [threading.Thread(target=go, args=(o,)) for o in orders]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual(self.totals(self.G), {"on_hand": 20, "reserved": 20, "available": 0})
        self.assertReconciled()

    def test_concurrent_duplicate_key_posts_once(self):
        so, l = self.so(self.c1, 20, self.G)
        self.wh.allocate_so(so)
        barrier = threading.Barrier(8)
        results = []
        def go():
            wh = Warehouse(self.path)
            barrier.wait()
            results.append(wh.ship_so(so, {"lines": [{"so_line_id": l, "qty": 4}]}, "dup-ship"))
        ts = [threading.Thread(target=go) for _ in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(sum(1 for r in results if not r["replayed"]), 1)
        self.assertEqual(len({r["op_id"] for r in results}), 1)
        self.assertEqual(self.line("so_line", "id", l)["qty_shipped"], 4)
        self.assertReconciled()


class ReconciliationDetects(Base):
    def test_tampered_projection_is_reported_not_repaired(self):
        c = self.conn()
        c.execute("UPDATE stock SET on_hand = on_hand + 3 WHERE product_id=? AND location_id=?", (self.W, self.A))
        rec = queries.reconciliation(c)
        self.assertFalse(rec["ok"])
        bad = [ch for ch in rec["checks"] if not ch["ok"]]
        self.assertEqual(bad[0]["discrepancies"][0]["recorded"] - bad[0]["discrepancies"][0]["ledger"], 3)
        self.assertEqual(c.execute("SELECT on_hand FROM stock WHERE product_id=? AND location_id=?", (self.W, self.A)).fetchone()[0], 63)
        c.close()

    def test_csv_export(self):
        c = self.conn()
        fn, cols = queries.EXPORTS["stock"]
        text = queries.to_csv(fn(c, {}), cols)
        c.close()
        self.assertIn("W-100,Widget,ea,A-01,60,0,60", text.replace("\r", ""))


class DemoSeed(unittest.TestCase):
    def test_full_demo_seed_reconciles_and_keeps_fixture_independent(self):
        with tempfile.TemporaryDirectory() as d:
            wh = Warehouse(os.path.join(d, "x.db"))
            seed.seed(wh)
            c = wh.connect()
            self.assertTrue(queries.reconciliation(c)["ok"])
            w = c.execute("SELECT SUM(s.on_hand), SUM(s.reserved) FROM stock s JOIN product p ON p.id=s.product_id WHERE p.sku='W-100'").fetchone()
            self.assertEqual(tuple(w), (100, 0))
            c.close()


if __name__ == "__main__":
    unittest.main()
