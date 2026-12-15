"""Real-database test support: every test gets its own seeded SQLite file."""
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

from warehouse import queries, reconcile
from warehouse.commands import execute
from warehouse.db import migrate, read_snapshot
from warehouse.seed import seed


class DbTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = Path(self.dir) / "test.db"
        migrate(self.db)
        seed(self.db)
        ids = self.read(queries.masterdata)
        self.products = {p["sku"]: p["id"] for p in ids["products"]}
        self.bins = {l["code"]: l["id"] for l in ids["locations"]}
        self.supplier = ids["suppliers"][0]["id"]
        self.customers = [c["id"] for c in ids["customers"]]

    def read(self, fn, *args):
        with read_snapshot(self.db) as conn:
            return fn(conn, *args)

    def do(self, command, payload, key=None):
        return execute(self.db, command, payload, key or str(uuid.uuid4()))[0]

    def product(self, sku):
        return next(p for p in self.read(queries.stock_summary) if p["sku"] == sku)

    def totals(self, sku="W-100"):
        p = self.product(sku)
        return p["on_hand"], p["reserved"], p["available"]

    def order(self, quantity, sku="W-100", confirm=True):
        oid = self.do("sales.save", {"customer_id": self.customers[0],
                                     "lines": [{"product_id": self.products[sku], "quantity": quantity}]})["id"]
        if confirm:
            self.do("sales.confirm", {"id": oid})
        return oid

    def line(self, oid):
        return self.read(queries.sales_detail, oid)["lines"][0]

    def purchase(self, quantity, sku="W-100"):
        pid = self.do("purchase.save", {"supplier_id": self.supplier,
                                        "lines": [{"product_id": self.products[sku], "quantity": quantity}]})["id"]
        self.do("purchase.confirm", {"id": pid})
        return pid, self.read(queries.purchase_detail, pid)["lines"][0]["id"]

    def movement_count(self):
        return self.read(lambda c: c.execute("SELECT COUNT(*) FROM stock_movements").fetchone()[0])

    def snapshot(self):
        """Everything a rejected operation must leave untouched."""
        tables = ["stock", "reservations", "stock_movements", "reservation_events", "operations",
                  "sales_order_lines", "purchase_order_lines", "shipments", "shipment_lines",
                  "returns", "order_events"]
        return self.read(lambda c: {t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY rowid")]
                                    for t in tables})

    def assert_reconciled(self):
        report = self.read(reconcile.run)
        self.assertTrue(report["ok"], [c for c in report["checks"] if not c["ok"]])
