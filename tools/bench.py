"""Small local benchmark: per-operation write latency (each op = one durable SQLite transaction, synchronous=FULL)
and read latency for the summary and reconciliation views. Uses a throwaway database.  python tools/bench.py"""
import os, statistics, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from warehouse import db, queries, seed
from warehouse.services import Warehouse

with tempfile.TemporaryDirectory() as d:
    wh = Warehouse(os.path.join(d, "b.db")); seed.seed(wh)
    c = wh.connect(); W = c.execute("SELECT id FROM product WHERE sku='W-100'").fetchone()[0]
    A, B = [r[0] for r in c.execute("SELECT id FROM location WHERE code IN ('A-01','B-01') ORDER BY code")]
    cust = c.execute("SELECT id FROM customer").fetchone()[0]; c.close()
    lat = []
    for i in range(100):
        t = time.perf_counter()
        so = wh.create_so({"customer_id": cust, "confirm": True, "lines": [{"product_id": W, "qty": 1}]})["id"]
        wh.allocate_so(so)
        c = wh.connect(); l = c.execute("SELECT id FROM so_line WHERE so_id=?", (so,)).fetchone()[0]; c.close()
        wh.ship_so(so, {"lines": [{"so_line_id": l, "qty": 1}]})
        wh.adjust({"product_id": W, "location_id": A, "delta": 1, "reason": "bench refill"})
        lat.append((time.perf_counter() - t) / 4 * 1000)
    c = wh.connect()
    t = time.perf_counter(); [queries.summary(c) for _ in range(20)]; s_ms = (time.perf_counter() - t) / 20 * 1000
    t = time.perf_counter(); r = [queries.reconciliation(c) for _ in range(20)]; r_ms = (time.perf_counter() - t) / 20 * 1000
    ops = c.execute("SELECT COUNT(*) FROM op").fetchone()[0]; mv = c.execute("SELECT COUNT(*) FROM movement").fetchone()[0]; c.close()
    print(f"write op latency ms: median {statistics.median(lat):.1f}, p95 {sorted(lat)[94]:.1f} (400 ops)")
    print(f"summary view {s_ms:.1f} ms, reconciliation {r_ms:.1f} ms at {ops} ops / {mv} movements; reconciled={r[-1]['ok']}")
