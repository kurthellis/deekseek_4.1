"""Deterministic demo fixture, posted through the same commands the UI uses."""
import datetime
import json

from .commands import execute
from .common import Conflict
from .db import connect


def seed(db_path) -> bool:
    """Seed an empty database. Returns False if it already holds products.

    Every step has a fixed idempotency key, so two processes (or an interrupted first
    run) cannot post anything twice."""
    conn = connect(db_path, read_only=True)
    try:
        if conn.execute("SELECT 1 FROM operations WHERE idem_key='seed-complete'").fetchone():
            return False
        if conn.execute("SELECT 1 FROM products").fetchone() and \
                not conn.execute("SELECT 1 FROM operations WHERE idem_key LIKE 'seed-%'").fetchone():
            return False
    finally:
        conn.close()

    step = iter(range(1, 1000))

    def run(name, payload, key=None):
        key = key or f"seed-{next(step):04d}"
        try:
            return execute(db_path, name, payload, key)[0]
        except Conflict:
            # A first run interrupted on an earlier day: that step (its dates differ) already posted.
            reader = connect(db_path, read_only=True)
            try:
                return json.loads(reader.execute("SELECT result_json FROM operations WHERE idem_key=?",
                                                 (key,)).fetchone()[0])
            finally:
                reader.close()

    today = datetime.date.today()
    day = lambda n: (today + datetime.timedelta(days=n)).isoformat()

    w = run("product.save", {"sku": "W-100", "name": "Widget", "unit": "each", "reorder_point": 25})["id"]
    g = run("product.save", {"sku": "G-200", "name": "Gasket", "unit": "each", "reorder_point": 10})["id"]
    a = run("location.save", {"code": "A-01", "description": "Aisle A, shelf 1"})["id"]
    b = run("location.save", {"code": "B-01", "description": "Aisle B, shelf 1"})["id"]
    supplier = run("supplier.save", {"name": "Acme Supply Co (demo)", "contact": "orders@acme.example"})["id"]
    run("customer.save", {"name": "Northwind Traders (demo)", "contact": "ap@northwind.example"})
    run("customer.save", {"name": "Contoso Workshop (demo)", "contact": "buy@contoso.example"})
    run("stock.opening", {"product_id": w, "location_id": a, "quantity": 60})
    run("stock.opening", {"product_id": w, "location_id": b, "quantity": 40})
    run("stock.opening", {"product_id": g, "location_id": a, "quantity": 20})
    # Extra records use separate SKUs so W-100 / G-200 stay a clean scenario.
    bolt = run("product.save", {"sku": "B-300", "name": "Bolt M8 (box of 100)", "unit": "box", "reorder_point": 15})["id"]
    run("stock.opening", {"product_id": bolt, "location_id": b, "quantity": 8})
    po = run("purchase.save", {"supplier_id": supplier, "expected_date": day(-2), "note": "Restock bolts",
                               "lines": [{"product_id": bolt, "quantity": 40}]})["id"]
    run("purchase.confirm", {"id": po})
    run("product.save", {"sku": "S-400", "name": "Sealant tube", "unit": "each", "reorder_point": 0}, "seed-complete")
    return True
