"""Time the slowest paths on a synthetic warehouse in a temporary database.

  python tools/perf.py [--orders 2000]"""
import argparse
import random
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from warehouse import queries, reconcile  # noqa: E402
from warehouse.commands import execute  # noqa: E402
from warehouse.db import migrate, read_snapshot  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--orders", type=int, default=2000)
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="wh-perf-"))
    db = folder / "perf.db"
    migrate(db)
    rng = random.Random(1)
    writes = []

    def do(name, payload):
        start = time.perf_counter()
        result = execute(db, name, payload, str(uuid.uuid4()))[0]
        writes.append(time.perf_counter() - start)
        return result

    try:
        products = [do("product.save", {"sku": f"P-{i:04d}", "name": f"Item {i}", "unit": "each",
                                         "reorder_point": 5})["id"] for i in range(300)]
        bins = [do("location.save", {"code": f"R-{i:02d}"})["id"] for i in range(30)]
        customer = do("customer.save", {"name": "Perf customer"})["id"]
        for p in products:
            for b in rng.sample(bins, 3):
                do("stock.opening", {"product_id": p, "location_id": b, "quantity": 500})
        for n in range(args.orders):
            order = do("sales.save", {"customer_id": customer, "lines": [
                {"product_id": p, "quantity": rng.randint(1, 5)} for p in rng.sample(products, 3)]})["id"]
            do("sales.confirm", {"id": order})
            do("sales.allocate", {"id": order})
            if n % 4:
                with read_snapshot(db) as conn:
                    lines = queries.sales_detail(conn, order)["lines"]
                do("sales.ship", {"id": order, "lines": [{"line_id": x["id"], "quantity": x["reserved"]}
                                                         for x in lines if x["reserved"]]})
        writes.sort()
        with read_snapshot(db) as conn:
            movements = conn.execute("SELECT COUNT(*) FROM stock_movements").fetchone()[0]
        print(f"data: 300 products, 30 bins, {args.orders} sales orders, {movements} movements, {len(writes)} writes")
        print(f"write command: median {writes[len(writes) // 2] * 1000:.1f} ms, "
              f"p95 {writes[int(len(writes) * .95)] * 1000:.1f} ms, max {writes[-1] * 1000:.1f} ms")
        for name, fn in (("dashboard", queries.dashboard), ("stock list", queries.stock_summary),
                         ("sales list", queries.sales_list), ("product detail", lambda c: queries.product_detail(c, products[0])),
                         ("history", queries.movements), ("reconciliation", reconcile.run)):
            with read_snapshot(db) as conn:
                start = time.perf_counter()
                result = fn(conn)
                print(f"{name}: {(time.perf_counter() - start) * 1000:.0f} ms")
            if name == "reconciliation":
                assert result["ok"], result
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    main()
