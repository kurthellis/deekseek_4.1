"""Shared test helpers (not a test module)."""

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app import catalog, db as dbm, purchasing, reporting, sales  # noqa: E402
from app.fixture import seed_if_empty  # noqa: E402


class DomainCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="warehouse001_")
        self.db = os.path.join(self.tmp, "warehouse.db")
        dbm.init_db(self.db)
        seed_if_empty(self.db)
        self.products = {p["sku"]: p for p in catalog.list_products(self.db)}
        self.locations = {l["code"]: l for l in catalog.list_locations(self.db)}
        self.suppliers = {s["code"]: s for s in catalog.list_suppliers(self.db)}
        self.customers = {c["code"]: c for c in catalog.list_customers(self.db)}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sku(self, code):
        return self.products[code]["id"]

    def loc(self, code):
        return self.locations[code]["id"]

    def so(self, lines, customer="CUST-001", post_now=True, **extra):
        body = {"customer_id": self.customers[customer]["id"],
                "lines": [{"product_id": self.sku(s), "quantity": q} for s, q in lines],
                "post_now": post_now}
        body.update(extra)
        return sales.create_sales_order(self.db, body)

    def po(self, lines, post_now=True, supplier="SUP-001", **extra):
        body = {"supplier_id": self.suppliers[supplier]["id"],
                "lines": [{"product_id": self.sku(s), "quantity": q} for s, q in lines],
                "post_now": post_now}
        body.update(extra)
        return purchasing.create_purchase_order(self.db, body)

    def stock_map(self, sku):
        with dbm.read_conn(self.db) as conn:
            rows = conn.execute(
                "SELECT l.code, s.on_hand, s.reserved FROM stock s JOIN locations l ON l.id = s.location_id"
                " WHERE s.product_id = ? ORDER BY l.code", (self.sku(sku),)).fetchall()
        return {r["code"]: (r["on_hand"], r["reserved"]) for r in rows}

    def product(self, sku):
        return catalog.get_product(self.db, self.sku(sku))

    def assert_reconciles(self):
        rec = reporting.reconcile(self.db)
        self.assertTrue(rec["ok"], rec["issues"])
        return rec
