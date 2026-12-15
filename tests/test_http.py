"""HTTP-level tests: identity, static UI, CSV export, error mapping and restart persistence."""

import json
import threading
import unittest
import urllib.error
import urllib.request

from base import DomainCase
from app import catalog, reporting, server


class HttpBase(DomainCase):
    def start_server(self):
        self.httpd = server.create_server(self.db, "127.0.0.1", 0)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.port

    def stop_server(self):
        if getattr(self, "httpd", None):
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join(timeout=5)
            self.httpd = None

    def tearDown(self):
        self.stop_server()
        super().tearDown()

    def request(self, method, path, body=None, raw=False):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = resp.read()
                return resp.status, (payload if raw else json.loads(payload.decode("utf-8"))), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            return exc.code, (payload if raw else json.loads(payload.decode("utf-8"))), dict(exc.headers)


class HttpTests(HttpBase):
    def test_health_static_ui_and_csv_export(self):
        self.start_server()
        status, health, _ = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["app"], "warehouse-002-sonnet-rescue")
        self.assertEqual(health["model"], "DeepSeek 4.1 Flash, repaired by Claude Sonnet 5.5")
        self.assertEqual(health["port"], self.port)
        self.assertEqual(health["status"], "ready")
        status, html, headers = self.request("GET", "/", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("Warehouse-002", html.decode("utf-8"))
        self.assertIn("text/html", headers.get("Content-Type", ""))
        status, csv_body, headers = self.request("GET", "/api/export/stock.csv", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers.get("Content-Type", ""))
        lines = csv_body.decode("utf-8").splitlines()
        self.assertTrue(lines[0].startswith("SKU,Product,Unit,Location,On Hand"))
        self.assertTrue(any(line.startswith("W-100,Widget,each,A-01,60,0,60") for line in lines))
        status, err, _ = self.request("GET", "/api/products/99999")
        self.assertEqual((status, err["error"]["code"]), (404, "NOT_FOUND"))
        status, err, _ = self.request("POST", "/api/adjustments", {
            "product_id": self.sku("G-200"), "location_id": self.loc("A-01"),
            "qty_delta": -99, "reason": "bad", "idempotency_key": "http-bad"})
        self.assertEqual((status, err["error"]["code"]), (409, "INSUFFICIENT_ON_HAND"))
        self.assert_reconciles()

    def test_state_persists_across_server_restart(self):
        self.start_server()
        status, created, _ = self.request("POST", "/api/sales-orders", {
            "customer_id": self.customers["CUST-001"]["id"], "post_now": True,
            "lines": [{"product_id": self.sku("W-100"), "quantity": 12}]})
        self.assertEqual(status, 200, created)
        oid = created["id"]
        line = created["lines"][0]["id"]
        status, alloc, _ = self.request("POST", "/api/sales-orders/%d/allocate" % oid, {"idempotency_key": "p-a"})
        self.assertEqual((status, alloc["allocated_total"]), (200, 12))
        status, ship, _ = self.request("POST", "/api/sales-orders/%d/ship" % oid, {
            "idempotency_key": "p-s", "lines": [{"order_line_id": line, "quantity": 5}]})
        self.assertEqual(status, 200, ship)
        before_detail = self.request("GET", "/api/sales-orders/%d" % oid)[1]
        before_moves = self.request("GET", "/api/movements?limit=1000")[1]
        before_summary = self.request("GET", "/api/summary")[1]
        self.stop_server()
        self.start_server()  # brand new server object and connections against the same SQLite file
        after_detail = self.request("GET", "/api/sales-orders/%d" % oid)[1]
        after_moves = self.request("GET", "/api/movements?limit=1000")[1]
        after_summary = self.request("GET", "/api/summary")[1]
        self.assertEqual(after_detail["totals"], before_detail["totals"])
        self.assertEqual(after_detail["status"], "OPEN")
        self.assertEqual(after_detail["lines"][0]["qty_shipped"], 5)
        self.assertEqual(after_detail["lines"][0]["qty_reserved"], 7)
        self.assertEqual([m["id"] for m in after_moves], [m["id"] for m in before_moves])
        self.assertEqual(after_moves[0]["movement_type"], "SHIPMENT")
        self.assertEqual(after_summary["inventory"]["on_hand"], 160)  # all SKUs: 165 opening - 5 shipped
        self.assertEqual(after_summary["inventory"]["reserved"], 7)
        self.assertTrue(after_summary["reconciliation"]["ok"])
        status, rec, _ = self.request("GET", "/api/reconcile")
        self.assertTrue(rec["ok"])
        status, events, _ = self.request("GET", "/api/sales-orders/%d" % oid)
        self.assertEqual([e["event_type"] for e in events["events"]][:4],
                         ["CREATED", "POSTED", "ALLOCATED", "SHIPPED"])
