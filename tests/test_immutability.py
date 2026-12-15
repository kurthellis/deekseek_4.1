"""Draft editing versus posted-history immutability, enforced in both services and SQLite triggers."""

import sqlite3
import unittest

from base import DomainCase
from app import db as dbm, purchasing, sales
from app.errors import ConflictError


class ImmutabilityTests(DomainCase):
    def test_draft_editing_and_posted_order_immutability(self):
        draft = self.so([("W-100", 5)], post_now=False)
        self.assertEqual(draft["status"], "DRAFT")
        with self.assertRaises(ConflictError) as ctx:
            sales.allocate_sales_order(self.db, draft["id"], {"idempotency_key": "draft-alloc"})
        self.assertEqual(ctx.exception.code, "ORDER_NOT_ALLOCATABLE")
        edited = sales.update_sales_order(self.db, draft["id"], {
            "customer_id": self.customers["CUST-002"]["id"],
            "lines": [{"product_id": self.sku("G-200"), "quantity": 7}]})
        self.assertEqual(edited["customer_code"], "CUST-002")
        self.assertEqual((edited["lines"][0]["sku"], edited["lines"][0]["qty_ordered"]), ("G-200", 7))
        posted = sales.post_sales_order(self.db, draft["id"])
        self.assertEqual(posted["status"], "OPEN")
        with self.assertRaises(ConflictError) as ctx:
            sales.update_sales_order(self.db, draft["id"], {
                "customer_id": self.customers["CUST-001"]["id"],
                "lines": [{"product_id": self.sku("G-200"), "quantity": 99}]})
        self.assertEqual(ctx.exception.code, "ORDER_NOT_EDITABLE")
        with self.assertRaises(ConflictError) as ctx:
            sales.post_sales_order(self.db, draft["id"])
        self.assertEqual(ctx.exception.code, "ORDER_NOT_EDITABLE")
        with dbm.read_conn(self.db) as conn:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE sales_order_lines SET qty_ordered = qty_ordered + 1 WHERE id = ?",
                             (edited["lines"][0]["id"],))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM sales_orders WHERE id = ?", (draft["id"],))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE stock_movements SET qty_delta = qty_delta WHERE id = 1")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM stock_movements WHERE id = 1")

    def test_purchase_order_draft_and_posted_immutability(self):
        po = self.po([("W-100", 5)], post_now=False)
        po = purchasing.update_purchase_order(self.db, po["id"], {
            "supplier_id": self.suppliers["SUP-002"]["id"],
            "lines": [{"product_id": self.sku("W-100"), "quantity": 8}]})
        self.assertEqual(po["lines"][0]["qty_ordered"], 8)
        po = purchasing.post_purchase_order(self.db, po["id"])
        self.assertEqual(po["status"], "OPEN")
        with self.assertRaises(ConflictError) as ctx:
            purchasing.update_purchase_order(self.db, po["id"], {
                "supplier_id": self.suppliers["SUP-001"]["id"],
                "lines": [{"product_id": self.sku("W-100"), "quantity": 1}]})
        self.assertEqual(ctx.exception.code, "ORDER_NOT_EDITABLE")
        with dbm.read_conn(self.db) as conn:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM purchase_order_lines WHERE id = ?", (po["lines"][0]["id"],))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE purchase_order_lines SET qty_ordered = 99 WHERE id = ?",
                             (po["lines"][0]["id"],))
