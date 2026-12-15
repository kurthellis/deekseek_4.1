"""End-to-end over real HTTP: a live server thread, real sockets, the same API the UI uses.
Covers the README scenario through the API, idempotent retries, a two-request race, CSV export,
reset protection and restart persistence."""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from warehouse.server import serve


class Http(unittest.TestCase):
    def start(self):
        self.app, self.httpd = serve(self.db, "demo", "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown(); self.httpd.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "h.db")
        self.start()

    def tearDown(self):
        self.stop(); self.tmp.cleanup()

    def req(self, method, path, body=None, key=None):
        r = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Content-Type": "application/json", **({"Idempotency-Key": key} if key else {})})
        try:
            with urllib.request.urlopen(r, timeout=20) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if resp.headers.get_content_type() == "application/json" else raw.decode("utf-8-sig"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def ids(self):
        prods = {p["sku"]: p for p in self.req("GET", "/api/products")[1]}
        locs = {l["code"]: l["id"] for l in self.req("GET", "/api/locations")[1]}
        cust = self.req("GET", "/api/customers")[1]
        sup = self.req("GET", "/api/suppliers")[1]
        return prods, locs, cust, sup

    def test_scenario_retry_race_export_restart(self):
        s, ident = self.req("GET", "/api/identity")
        self.assertEqual((s, ident["app"]), (200, "warehouse-001-opus"))
        self.assertEqual(self.req("GET", "/")[0], 200)
        prods, locs, cust, sup = self.ids()
        W, G = prods["W-100"]["id"], prods["G-200"]["id"]
        mk = lambda c, q, p=W: self.req("POST", "/api/sales-orders", {"customer_id": c, "confirm": True, "lines": [{"product_id": p, "qty": q}]})[1]["id"]
        so1, so2 = mk(cust[0]["id"], 75), mk(cust[1]["id"], 40)
        self.req("POST", f"/api/sales-orders/{so1}/allocate", {}, "a1")
        self.req("POST", f"/api/sales-orders/{so2}/allocate", {}, "a2")
        w = lambda: {k: self.req("GET", f"/api/products/{W}")[1][k] for k in ("on_hand", "reserved", "available")}
        self.assertEqual(w(), {"on_hand": 100, "reserved": 100, "available": 0})
        po = self.req("POST", "/api/purchase-orders", {"supplier_id": sup[0]["id"], "issue": True, "lines": [{"product_id": W, "qty": 30}]})[1]["id"]
        pl = self.req("GET", f"/api/purchase-orders/{po}")[1]["lines"][0]["id"]
        body = {"lines": [{"po_line_id": pl, "qty": 10, "location_id": locs["B-01"]}]}
        s1, r1 = self.req("POST", f"/api/purchase-orders/{po}/receive", body, "rcv-http")
        s2, r2 = self.req("POST", f"/api/purchase-orders/{po}/receive", body, "rcv-http")  # client retry
        self.assertEqual((s1, s2, r2["replayed"], r1["op_id"]), (200, 200, True, r2["op_id"]))
        s3, e3 = self.req("POST", f"/api/purchase-orders/{po}/receive", {"lines": [{"po_line_id": pl, "qty": 21, "location_id": locs["B-01"]}]}, "rcv-x")
        self.assertEqual((s3, e3["code"]), (409, "over_receipt"))
        l2 = self.req("GET", f"/api/sales-orders/{so2}")[1]["lines"][0]["id"]
        self.req("POST", f"/api/sales-orders/{so2}/allocate", {"lines": [{"so_line_id": l2, "max_qty": 10}]}, "a3")
        self.assertEqual(w(), {"on_hand": 110, "reserved": 110, "available": 0})
        l1 = self.req("GET", f"/api/sales-orders/{so1}")[1]["lines"][0]["id"]
        self.req("POST", f"/api/sales-orders/{so1}/ship", {"lines": [{"so_line_id": l1, "qty": 20}]}, "s1")
        self.req("POST", f"/api/sales-orders/{so1}/cancel", {}, "c1")
        self.assertEqual(w(), {"on_hand": 90, "reserved": 35, "available": 55})
        o1 = self.req("GET", f"/api/sales-orders/{so1}")[1]
        sl = o1["shipments"][0]["shipment_line_id"]
        self.req("POST", "/api/returns", {"reason": "wrong size", "lines": [{"shipment_line_id": sl, "qty": 5}]}, "r1")
        self.assertEqual(self.req("POST", "/api/returns", {"reason": "again", "lines": [{"shipment_line_id": sl, "qty": 16}]}, "r2")[0], 409)
        self.assertEqual(w(), {"on_hand": 95, "reserved": 35, "available": 60})
        self.assertEqual(self.req("GET", f"/api/sales-orders/{so1}")[1]["status"], "CLOSED")

        # Race: two independent HTTP requests for G-200's 20 units, 15 each.
        a, b = mk(cust[0]["id"], 15, G), mk(cust[1]["id"], 15, G)
        barrier, out = threading.Barrier(2), []
        def go(so):
            barrier.wait(); out.append(self.req("POST", f"/api/sales-orders/{so}/allocate", {}, f"race-{so}")[1])
        ts = [threading.Thread(target=go, args=(x,)) for x in (a, b)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(sorted(r["allocated_qty"] for r in out), [5, 15])
        g = self.req("GET", f"/api/products/{G}")[1]
        self.assertEqual((g["on_hand"], g["reserved"]), (20, 20))

        status, csv_text = self.req("GET", "/api/export/movements.csv?kind=RETURN")
        self.assertEqual(status, 200)
        self.assertIn("RETURN,W-100", csv_text)
        self.assertTrue(self.req("GET", "/api/reconciliation")[1]["ok"])
        self.assertEqual(self.req("POST", "/api/admin/reset", {"confirm": "yes"})[0], 400)  # deliberate confirmation required

        # Restart: new server process-equivalent over the same file
        before = (self.req("GET", "/api/reconciliation")[1]["totals"], self.req("GET", f"/api/sales-orders/{so1}")[1]["history"])
        self.stop(); self.start()
        after = (self.req("GET", "/api/reconciliation")[1]["totals"], self.req("GET", f"/api/sales-orders/{so1}")[1]["history"])
        self.assertEqual(before, after)
        self.assertEqual(w(), {"on_hand": 95, "reserved": 35, "available": 60})
        self.assertTrue(self.req("GET", "/api/reconciliation")[1]["ok"])

    def test_reset_requires_phrase_and_restores_fixture(self):
        prods, locs, cust, sup = self.ids()
        self.req("POST", "/api/adjustments", {"product_id": prods["W-100"]["id"], "location_id": locs["A-01"], "delta": -5, "reason": "damage"}, "adj")
        self.assertEqual(self.req("POST", "/api/admin/reset", {"confirm": "RESET DEMO"})[0], 200)
        prods, *_ = self.ids()
        self.assertEqual(prods["W-100"]["on_hand"], 100)
        self.assertTrue(self.req("GET", "/api/reconciliation")[1]["ok"])


if __name__ == "__main__":
    unittest.main()
