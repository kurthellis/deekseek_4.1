"""Idempotent retries for adjustments, transfers and returns."""

import unittest

from base import DomainCase
from app import adjustments, ledger, operations, returns, sales
from app.errors import ValidationError


class IdempotencyTests(DomainCase):
    def test_missing_key_is_rejected(self):
        with self.assertRaises(ValidationError) as ctx:
            adjustments.adjust_stock(self.db, {
                "product_id": self.sku("G-200"), "location_id": self.loc("A-01"),
                "qty_delta": 1, "reason": "missing key"})
        self.assertEqual(ctx.exception.code, "IDEMPOTENCY_KEY_REQUIRED")

    def test_adjustment_transfer_and_return_replays(self):
        body = {"idempotency_key": "adj-dup", "product_id": self.sku("G-200"),
                "location_id": self.loc("A-01"), "qty_delta": 2, "reason": "cycle count"}
        a1 = adjustments.adjust_stock(self.db, body)
        a2 = adjustments.adjust_stock(self.db, body)
        self.assertTrue(a2["replayed"])
        self.assertEqual(a1["adjustment"]["id"], a2["adjustment"]["id"])
        self.assertEqual(self.stock_map("G-200")["A-01"], (22, 0))
        self.assertEqual(len(ledger.list_movements(self.db, movement_type="ADJUSTMENT")), 1)

        tbody = {"idempotency_key": "trf-dup", "product_id": self.sku("G-200"),
                 "from_location_id": self.loc("A-01"), "to_location_id": self.loc("C-01"), "quantity": 5}
        t1 = operations.transfer_stock(self.db, tbody)
        t2 = operations.transfer_stock(self.db, tbody)
        self.assertTrue(t2["replayed"])
        self.assertEqual(t1["transfer"]["id"], t2["transfer"]["id"])
        self.assertEqual(self.stock_map("G-200"), {"A-01": (17, 0), "B-01": (0, 0), "C-01": (5, 0)})
        self.assertEqual(len(ledger.list_movements(self.db, movement_type="TRANSFER_OUT")), 1)
        self.assertEqual(len(ledger.list_movements(self.db, movement_type="TRANSFER_IN")), 1)

        order = self.so([("G-200", 5)])
        sales.allocate_sales_order(self.db, order["id"], {"idempotency_key": "ga"})
        shipped = sales.ship_sales_order(self.db, order["id"], {"idempotency_key": "gs"})
        shipment = shipped["shipment"]
        rbody = {"idempotency_key": "ret-dup", "shipment_id": shipment["id"],
                 "location_id": self.loc("A-01"),
                 "lines": [{"shipment_line_id": shipment["lines"][0]["id"], "quantity": 2}]}
        r1 = returns.create_return(self.db, rbody)
        r2 = returns.create_return(self.db, rbody)
        self.assertTrue(r2["replayed"])
        self.assertEqual(r1["return"]["id"], r2["return"]["id"])
        # 20 opening + 2 adjusted - 5 transferred - 5 shipped + 2 returned = 14
        self.assertEqual(self.stock_map("G-200")["A-01"], (14, 0))
        self.assertEqual(len(ledger.list_movements(self.db, movement_type="RETURN")), 1)
        self.assert_reconciles()
