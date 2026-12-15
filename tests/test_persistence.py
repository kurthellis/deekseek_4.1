"""Reconciliation tamper detection, demo reset, master data and validation."""

import os
import unittest

from base import DomainCase
from app import catalog, db as dbm, purchasing, reporting, sales
from app.errors import ConflictError, NotFoundError, ValidationError
from app.reporting import RESET_PHRASE


class ReconciliationTests(DomainCase):
    def test_reconciliation_detects_tampering_and_never_repairs(self):
        with dbm.connect(self.db) as conn:
            conn.execute("UPDATE stock SET on_hand = on_hand + 2, reserved = reserved + 1"
                         " WHERE product_id = ? AND location_id = ?", (self.sku("W-100"), self.loc("A-01")))
        rec = reporting.reconcile(self.db)
        self.assertFalse(rec["ok"])
        codes = {i["code"] for i in rec["issues"]}
        self.assertIn("ON_HAND_MISMATCH", codes)
        self.assertIn("RESERVED_MISMATCH", codes)
        self.assertEqual(rec["totals"]["on_hand"], 167)  # 165 opening across all SKUs + 2 tampered
        self.assertEqual(rec["totals"]["ledger_on_hand"], 165)
        self.assertEqual(rec["totals"]["ledger_reserved"], 0)
        row = [c for c in rec["stock_checks"] if c["sku"] == "W-100" and c["location_code"] == "A-01"][0]
        self.assertEqual((row["on_hand"], row["ledger_on_hand"], row["reserved"], row["ledger_reserved"]),
                         (62, 60, 1, 0))
        self.assertEqual((row["on_hand_diff"], row["reserved_diff"]), (2, 1))
        # read-only: reconciliation does not repair the projection
        self.assertEqual(catalog.get_product(self.db, self.sku("W-100"))["reserved"], 1)
        with dbm.connect(self.db) as conn:
            conn.execute("UPDATE stock SET on_hand = on_hand - 2, reserved = reserved - 1"
                         " WHERE product_id = ? AND location_id = ?", (self.sku("W-100"), self.loc("A-01")))
        self.assert_reconciles()


class ResetTests(DomainCase):
    def test_reset_requires_exact_confirmation_and_backs_up(self):
        order = self.so([("W-100", 10)])
        sales.allocate_sales_order(self.db, order["id"], {"idempotency_key": "a"})
        self.assertEqual(self.product("W-100")["reserved"], 10)
        with self.assertRaises(ValidationError) as ctx:
            reporting.reset_demo(self.db, "RESET")
        self.assertEqual(ctx.exception.code, "CONFIRMATION_REQUIRED")
        self.assertEqual(self.product("W-100")["reserved"], 10)
        self.assertEqual(len(sales.list_sales_orders(self.db)), 1)
        backups = os.path.join(self.tmp, "backups")
        result = reporting.reset_demo(self.db, RESET_PHRASE, backups_dir=backups)
        self.assertTrue(result["ok"])
        backup = os.path.join(backups, result["backup_file"])
        self.assertTrue(os.path.isfile(backup))
        self.assertEqual(self.stock_map("W-100"), {"A-01": (60, 0), "B-01": (40, 0), "C-01": (0, 0)})
        self.assertEqual(sales.list_sales_orders(self.db), [])
        self.assertEqual(len(purchasing.list_purchase_orders(self.db)), 1)
        self.assertEqual(self.product("W-100")["on_hand"], 100)
        self.assert_reconciles()


class MasterDataTests(DomainCase):
    def test_create_and_update_products_locations_and_parties(self):
        product = catalog.create_product(self.db, {
            "sku": "X-900", "name": "Test Bracket", "unit": "box", "reorder_point": 5})
        self.assertEqual(product["on_hand"], 0)
        self.assertEqual(len(product["stock_by_location"]), 3)
        with self.assertRaises(ConflictError) as ctx:
            catalog.create_product(self.db, {"sku": "x-900", "name": "Duplicate", "unit": "each"})
        self.assertEqual(ctx.exception.code, "DUPLICATE_RECORD")
        updated = catalog.update_product(self.db, product["id"], {"name": "Test Bracket v2", "reorder_point": 2})
        self.assertEqual(updated["name"], "Test Bracket v2")
        location = catalog.create_location(self.db, {"code": "D-01", "name": "Aisle D — Reserve", "description": "test"})
        self.assertEqual(location["on_hand"], 0)
        self.assertEqual(len(location["stock"]), len(catalog.list_products(self.db)))
        with self.assertRaises(ConflictError):
            catalog.create_location(self.db, {"code": "d-01", "name": "dupe"})
        supplier = catalog.create_supplier(self.db, {"code": "SUP-009", "name": "Test Supply", "email": "x@example"})
        customer = catalog.create_customer(self.db, {"code": "CUST-009", "name": "Test Buyer"})
        self.assertEqual((supplier["code"], customer["code"]), ("SUP-009", "CUST-009"))
        with self.assertRaises(ConflictError):
            catalog.create_customer(self.db, {"code": "cust-009", "name": "dupe"})
        found = catalog.list_products(self.db, search="bracket")
        self.assertEqual([p["sku"] for p in found], ["X-900"])
        with self.assertRaises(NotFoundError):
            catalog.get_product(self.db, 99999)

    def test_input_validation_rejects_bad_quantities_and_empty_orders(self):
        with self.assertRaises(ValidationError):
            self.so([("W-100", 0)])
        with self.assertRaises(ValidationError):
            self.so([("W-100", -4)])
        with self.assertRaises(ValidationError):
            self.so([("W-100", 2.5)])
        with self.assertRaises(ValidationError):
            sales.create_sales_order(self.db, {"customer_id": self.customers["CUST-001"]["id"], "lines": []})
        with self.assertRaises(ValidationError):
            purchasing.create_purchase_order(self.db, {
                "supplier_id": self.suppliers["SUP-001"]["id"],
                "lines": [{"product_id": self.sku("W-100"), "quantity": 5}], "post_now": "yes"})
        with self.assertRaises(ValidationError) as ctx:
            sales.create_sales_order(self.db, {
                "customer_id": self.customers["CUST-001"]["id"], "due_date": "2026-13-40",
                "lines": [{"product_id": self.sku("W-100"), "quantity": 1}]})
        self.assertEqual(ctx.exception.code, "INVALID_DATE")
        self.assertEqual(self.product("W-100")["on_hand"], 100)
