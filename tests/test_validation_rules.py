"""Invalid transfer/adjustment rules leave state unchanged; valid ones reconcile."""

import unittest

from base import DomainCase
from app import adjustments, operations, sales
from app.errors import ConflictError, ValidationError


class ValidationRuleTests(DomainCase):
    def test_invalid_transfers_and_adjustments_change_nothing(self):
        order = self.so([("W-100", 70)])
        sales.allocate_sales_order(self.db, order["id"], {"idempotency_key": "a70"})
        base_w = self.stock_map("W-100")   # A-01 60/60 reserved, B-01 40/10 reserved -> 30 available
        base_g = self.stock_map("G-200")
        cases = [
            (operations.transfer_stock, {
                "idempotency_key": "t-bad1", "product_id": self.sku("W-100"),
                "from_location_id": self.loc("A-01"), "to_location_id": self.loc("B-01"), "quantity": 1},
             ConflictError, "INSUFFICIENT_AVAILABLE"),
            (operations.transfer_stock, {
                "idempotency_key": "t-bad2", "product_id": self.sku("W-100"),
                "from_location_id": self.loc("B-01"), "to_location_id": self.loc("B-01"), "quantity": 1},
             ValidationError, "SAME_LOCATION"),
            (operations.transfer_stock, {
                "idempotency_key": "t-bad3", "product_id": self.sku("W-100"),
                "from_location_id": self.loc("B-01"), "to_location_id": self.loc("A-01"), "quantity": 31},
             ConflictError, "INSUFFICIENT_AVAILABLE"),
            (adjustments.adjust_stock, {
                "idempotency_key": "adj-bad1", "product_id": self.sku("W-100"),
                "location_id": self.loc("A-01"), "qty_delta": -1, "reason": "damage"},
             ConflictError, "ADJUSTMENT_BELOW_RESERVED"),
            (adjustments.adjust_stock, {
                "idempotency_key": "adj-bad2", "product_id": self.sku("G-200"),
                "location_id": self.loc("A-01"), "qty_delta": -21, "reason": "count"},
             ConflictError, "INSUFFICIENT_ON_HAND"),
            (adjustments.adjust_stock, {
                "idempotency_key": "adj-bad3", "product_id": self.sku("G-200"),
                "location_id": self.loc("A-01"), "qty_delta": 0, "reason": "count"},
             ValidationError, "INVALID_ADJUSTMENT"),
            (adjustments.adjust_stock, {
                "idempotency_key": "adj-bad4", "product_id": self.sku("G-200"),
                "location_id": self.loc("A-01"), "qty_delta": 1, "reason": "   "},
             ValidationError, "REQUIRED_FIELD"),
            (adjustments.adjust_stock, {
                "idempotency_key": "adj-bad5", "product_id": self.sku("G-200"),
                "location_id": self.loc("A-01"), "qty_delta": 1.5, "reason": "count"},
             ValidationError, "INVALID_INTEGER"),
            (adjustments.adjust_stock, {
                "idempotency_key": "adj-bad6", "product_id": self.sku("G-200"),
                "location_id": self.loc("A-01"), "qty_delta": True, "reason": "count"},
             ValidationError, "INVALID_INTEGER"),
        ]
        for fn, body, exc_type, code in cases:
            with self.subTest(code=code, key=body["idempotency_key"]):
                with self.assertRaises(exc_type) as ctx:
                    fn(self.db, body)
                self.assertEqual(ctx.exception.code, code)
        self.assertEqual(self.stock_map("W-100"), base_w)
        self.assertEqual(self.stock_map("G-200"), base_g)
        operations.transfer_stock(self.db, {
            "idempotency_key": "t-ok", "product_id": self.sku("W-100"),
            "from_location_id": self.loc("B-01"), "to_location_id": self.loc("A-01"), "quantity": 5})
        adjustments.adjust_stock(self.db, {
            "idempotency_key": "adj-ok1", "product_id": self.sku("W-100"),
            "location_id": self.loc("A-01"), "qty_delta": 3, "reason": "found on shelf"})
        adjustments.adjust_stock(self.db, {
            "idempotency_key": "adj-ok2", "product_id": self.sku("W-100"),
            "location_id": self.loc("B-01"), "qty_delta": -1, "reason": "water damage"})
        # A-01: 60 + 5 transferred + 3 adjusted = 68 (60 reserved); B-01: 40 - 5 - 1 = 34 (10 reserved)
        self.assertEqual(self.stock_map("W-100"), {"A-01": (68, 60), "B-01": (34, 10), "C-01": (0, 0)})
        self.assert_reconciles()
