"""Atomic multi-line receipts and duplicate receipt/shipment idempotency keys."""

import unittest

from base import DomainCase
from app import ledger, purchasing, sales
from app.errors import ConflictError


class AtomicityTests(DomainCase):
    def test_excessive_receipt_is_atomic_across_lines(self):
        po = self.po([("W-100", 5), ("G-200", 5)])
        line_w, line_g = po["lines"][0]["id"], po["lines"][1]["id"]
        before_w, before_g = self.stock_map("W-100"), self.stock_map("G-200")
        before_moves = len(ledger.list_movements(self.db, limit=100000))
        with self.assertRaises(ConflictError) as ctx:
            purchasing.receive_purchase_order(self.db, po["id"], {
                "idempotency_key": "bad-rcpt", "lines": [
                    {"po_line_id": line_w, "quantity": 5, "location_id": self.loc("A-01")},
                    {"po_line_id": line_g, "quantity": 6, "location_id": self.loc("A-01")}]})
        self.assertEqual(ctx.exception.code, "EXCESSIVE_RECEIPT")
        self.assertEqual(self.stock_map("W-100"), before_w)
        self.assertEqual(self.stock_map("G-200"), before_g)
        self.assertEqual(len(ledger.list_movements(self.db, limit=100000)), before_moves)
        detail = purchasing.get_purchase_order(self.db, po["id"])
        self.assertEqual(detail["status"], "OPEN")
        self.assertEqual([l["qty_received"] for l in detail["lines"]], [0, 0])
        self.assertEqual(detail["receipts"], [])
        ok = purchasing.receive_purchase_order(self.db, po["id"], {
            "idempotency_key": "good-rcpt", "lines": [
                {"po_line_id": line_w, "quantity": 5, "location_id": self.loc("A-01")},
                {"po_line_id": line_g, "quantity": 2, "location_id": self.loc("B-01")}]})
        self.assertEqual(ok["order"]["status"], "PARTIALLY_RECEIVED")
        self.assertEqual([l["qty_outstanding"] for l in ok["order"]["lines"]], [0, 3])
        self.assertEqual(self.stock_map("W-100")["A-01"], (65, 0))
        self.assertEqual(self.stock_map("G-200")["B-01"], (2, 0))
        with self.assertRaises(ConflictError) as ctx:
            purchasing.receive_purchase_order(self.db, po["id"], {
                "idempotency_key": "over-rcpt", "lines": [
                    {"po_line_id": line_w, "quantity": 1, "location_id": self.loc("A-01")}]})
        self.assertEqual(ctx.exception.code, "EXCESSIVE_RECEIPT")
        self.assert_reconciles()

    def test_duplicate_receipt_and_shipment_keys_do_not_repeat_movements(self):
        po = self.po([("W-100", 10)])
        line = po["lines"][0]["id"]
        body = {"idempotency_key": "rcpt-dup", "lines": [
            {"po_line_id": line, "quantity": 4, "location_id": self.loc("B-01")}]}
        first = purchasing.receive_purchase_order(self.db, po["id"], body)
        second = purchasing.receive_purchase_order(self.db, po["id"], body)
        self.assertFalse(first.get("replayed", False))
        self.assertTrue(second["replayed"])
        self.assertEqual(first["receipt"]["id"], second["receipt"]["id"])
        self.assertEqual(self.stock_map("W-100")["B-01"], (44, 0))
        self.assertEqual(len(ledger.list_movements(self.db, movement_type="RECEIPT")), 1)
        with self.assertRaises(ConflictError) as ctx:
            purchasing.receive_purchase_order(self.db, po["id"], {
                "idempotency_key": "rcpt-dup", "lines": [
                    {"po_line_id": line, "quantity": 5, "location_id": self.loc("B-01")}]})
        self.assertEqual(ctx.exception.code, "IDEMPOTENCY_CONFLICT")
        self.assertEqual(self.stock_map("W-100")["B-01"], (44, 0))

        order = self.so([("W-100", 10)])
        order_line = order["lines"][0]["id"]
        sales.allocate_sales_order(self.db, order["id"], {"idempotency_key": "alloc-for-ship"})
        ship_body = {"idempotency_key": "ship-dup", "lines": [
            {"order_line_id": order_line, "quantity": 3}]}
        s1 = sales.ship_sales_order(self.db, order["id"], ship_body)
        s2 = sales.ship_sales_order(self.db, order["id"], ship_body)
        self.assertTrue(s2["replayed"])
        self.assertEqual(s1["shipment"]["id"], s2["shipment"]["id"])
        self.assertEqual(len(sales.get_sales_order(self.db, order["id"])["shipments"]), 1)
        self.assertEqual(len(ledger.list_movements(self.db, movement_type="SHIPMENT")), 1)
        self.assertEqual(self.product("W-100")["on_hand"], 101)  # 100 + 4 received - 3 shipped
        self.assertEqual(self.product("W-100")["reserved"], 7)
