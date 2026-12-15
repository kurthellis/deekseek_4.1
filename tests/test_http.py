"""End to end against the real server process: API, retries, restart, reset, protections."""
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Http(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = None
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        self.proc = subprocess.Popen([sys.executable, "app.py", "serve", "--port", str(self.port), "--data", self.data],
                                     cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(200):
            try:
                return self.get("/api/identity")
            except OSError:
                time.sleep(0.05)
        self.fail("server did not start")

    def stop(self):
        self.proc.kill()
        self.proc.wait(timeout=20)

    def request(self, path, body=None, headers=None):
        request = urllib.request.Request(self.base + path, data=body, headers=headers or {})
        with OPENER.open(request, timeout=30) as response:
            raw = response.read()
            kind = response.headers["Content-Type"]
            return (json.loads(raw) if "json" in kind else raw.decode()), response.headers

    def get(self, path):
        return self.request(path)[0]

    def post(self, path, payload, key=None, headers=None):
        base = {"Content-Type": "application/json", "X-Warehouse": "1", "Idempotency-Key": key or str(uuid.uuid4())}
        return self.request(path, json.dumps(payload).encode(), {**base, **(headers or {})})

    def status_of(self, fn):
        try:
            fn()
        except urllib.error.HTTPError as error:
            return error.code
        return 200

    def widget(self, ws="demo"):
        return next(p for p in self.get(f"/api/stock?ws={ws}") if p["sku"] == "W-100")

    def test_workflow_retry_restart_reset(self):
        ids = self.get("/api/masterdata")
        product = next(p["id"] for p in ids["products"] if p["sku"] == "W-100")
        lines = [{"product_id": product, "quantity": 30}]
        order = self.post("/api/commands/sales.save", {"customer_id": ids["customers"][0]["id"], "lines": lines})[0]["id"]
        self.post("/api/commands/sales.confirm", {"id": order})
        _, headers = self.post("/api/commands/sales.allocate", {"id": order}, "http-allocate-1")
        self.assertEqual(headers["Idempotency-Replayed"], "false")
        _, headers = self.post("/api/commands/sales.allocate", {"id": order}, "http-allocate-1")
        self.assertEqual(headers["Idempotency-Replayed"], "true")
        line = self.get(f"/api/sales/{order}")["lines"][0]
        self.post("/api/commands/sales.ship", {"id": order, "lines": [{"line_id": line["id"], "quantity": 10}]})
        before = (self.widget(), self.get("/api/movements"), self.get(f"/api/sales/{order}"))

        self.stop()
        self.start()
        self.assertEqual((self.widget(), self.get("/api/movements"), self.get(f"/api/sales/{order}")), before)
        self.assertTrue(self.get("/api/reconcile")["ok"])
        self.assertEqual(self.post("/api/commands/sales.allocate", {"id": order}, "http-allocate-1")[1]
                         ["Idempotency-Replayed"], "true", "keys must survive restart")
        for page in ("/", "/app.js", "/style.css"):
            self.assertTrue(self.get(page))
        self.assertIn("W-100", self.get("/api/export/stock.csv?ws=demo"))
        self.assertIn("unallocated", self.get("/api/export/open-demand.csv"))
        self.assertTrue(self.get("/api/dashboard")["to_ship"])
        self.assertTrue(self.get(f"/api/stock/{product}")["movements"])

        # Live data is a separate database and survives a demo reset.
        self.post("/api/commands/product.save?ws=live", {"sku": "REAL-1", "name": "Real", "unit": "each"})
        self.assertEqual(self.status_of(lambda: self.post("/api/demo/reset", {"confirm": "yes"})), 422)
        self.assertEqual(self.widget()["on_hand"], 90)
        self.post("/api/demo/reset", {"confirm": "RESET DEMO"})
        self.assertEqual(self.widget()["on_hand"], 100)
        self.assertEqual(self.get("/api/sales"), [])
        self.assertEqual([p["sku"] for p in self.get("/api/masterdata?ws=live")["products"]], ["REAL-1"])
        self.assertTrue((Path(self.data) / "demo-before-reset.db").exists())

    def test_protections(self):
        payload = {"name": "x"}
        path = "/api/commands/customer.save"
        self.assertEqual(self.status_of(lambda: self.post(path, payload, headers={"X-Warehouse": "0"})), 403)
        self.assertEqual(self.status_of(lambda: self.post(path, payload, headers={"Content-Type": "text/plain"})), 403)
        self.assertEqual(self.status_of(lambda: self.post(path, payload, key="short")), 422)
        self.assertEqual(self.status_of(lambda: self.post("/api/commands/nope", payload)), 422)
        self.assertEqual(self.status_of(lambda: self.request(path, b"[1]", {
            "Content-Type": "application/json", "X-Warehouse": "1"})), 400)
        self.assertEqual(self.status_of(lambda: self.request("/api/stock", headers={"Host": "evil.example"})), 403)
        for url in ("/api/sales/999", "/api/sales/abc", "/../app.py", "/api/export/secret.csv"):
            self.assertEqual(self.status_of(lambda: self.get(url)), 404, url)
        self.assertEqual(self.status_of(lambda: self.get("/api/stock?ws=../x")), 422)

    def test_second_copy_does_not_take_the_port(self):
        again = subprocess.run([sys.executable, "app.py", "serve", "--port", str(self.port), "--data", self.data],
                               cwd=REPO, capture_output=True, text=True, timeout=60)
        self.assertEqual(again.returncode, 0)
        self.assertIn("already running", again.stdout)
