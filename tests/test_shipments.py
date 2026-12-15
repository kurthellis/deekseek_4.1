"""Partial shipments across transactions, fulfillment, and per-shipment return limits."""

import unittest

from base import DomainCase
from app import returns, sales
from app.errors import ConflictError


class ShipmentTests(DomainCase):
    def test_partial_shipments_fulfillment_and_return_per_shipment(self):
        order = self.so([("G-200", 10)])
        line = order["lines"][0]["id"]
        sales.allocate_sales_order(self.db, order["id"], {"idempotency_key": "a"})
        p1 = sales.ship_sales_order(self.db, order["id"], {
            "idempotency_key": "s1", "lines": [{"order_line_id": line, "quantity": 4}]})
        self.assertEqual(p1["order"]["status"], "OPEN")
        self.assertEqual((p1["order"]["lines"][0]["qty_shipped"], p1["order"]["lines"][0]["qty_reserved"]), (4, 6))
        self.assertEqual(self.stock_map("G-200")["A-01"], (16, 6))
        with self.assertRaises(ConflictError) as ctx:
            sales.ship_sales_order(self.db, order["id"], {
                "idempotency_key": "s-too-much", "lines": [{"order_line_id": line, "quantity": 7}]})
        self.assertEqual(ctx.exception.code, "INSUFFICIENT_RESERVED")
        p2 = sales.ship_sales_order(self.db, order["id"], {"idempotency_key": "s2"})
        self.assertEqual(p2["order"]["status"], "FULFILLED")
        self.assertEqual(p2["shipment"]["totals"]["shipped"], 6)
        self.assertEqual(self.stock_map("G-200")["A-01"], (10, 0))
        with self.assertRaises(ConflictError) as ctx:
            sales.ship_sales_order(self.db, order["id"], {"idempotency_key": "s3"})
        self.assertEqual(ctx.exception.code, "ORDER_NOT_SHIPPABLE")
        with self.assertRaises(ConflictError) as ctx:
            sales.cancel_sales_order(self.db, order["id"], {"idempotency_key": "c-ful"})
        self.assertEqual(ctx.exception.code, "NOTHING_TO_CANCEL")
        sl1 = p1["shipment"]["lines"][0]["id"]
        sl2 = p2["shipment"]["lines"][0]["id"]
        returns.create_return(self.db, {"idempotency_key": "r1", "shipment_id": p1["shipment"]["id"],
                                        "location_id": self.loc("B-01"),
                                        "lines": [{"shipment_line_id": sl1, "quantity": 3}]})
        with self.assertRaises(ConflictError):
            returns.create_return(self.db, {"idempotency_key": "r1b", "shipment_id": p1["shipment"]["id"],
                                            "location_id": self.loc("B-01"),
                                            "lines": [{"shipment_line_id": sl1, "quantity": 2}]})
        returns.create_return(self.db, {"idempotency_key": "r2", "shipment_id": p2["shipment"]["id"],
                                        "location_id": self.loc("B-01"),
                                        "lines": [{"shipment_line_id": sl2, "quantity": 2}]})
        self.assertEqual(self.stock_map("G-200")["B-01"], (5, 0))
        final = sales.get_sales_order(self.db, order["id"])
        self.assertEqual(final["status"], "FULFILLED")
        self.assertEqual((final["lines"][0]["qty_shipped"], final["lines"][0]["qty_remaining"]), (10, 0))
        self.assert_reconciles()
