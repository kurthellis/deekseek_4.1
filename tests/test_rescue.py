"""Regression tests for defects found during the WAREHOUSE-002 rescue."""

import http.client
import json
import sqlite3
import threading
import unittest

from tests.base import DomainCase

from app import catalog, ledger, purchasing, reporting, sales, server
from app.errors import AppError


class RescueDomain(DomainCase):
    def so(self, qty=5, **extra):
        data = {"customer_id": next(iter(self.customers.values()))["id"], "post_now": True,
                "lines": [{"product_id": self.sku("W-100"), "quantity": qty}]}
        data.update(extra)
        return sales.create_sales_order(self.db, data)

    def test_reconcile_detects_consistent_reservation_tampering(self):
        order = self.so(5)
        sales.allocate_sales_order(self.db, order["id"], {"idempotency_key": "a1"})
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE allocations SET qty = qty - 2 WHERE qty >= 2")
        conn.execute("UPDATE stock SET reserved = reserved - 2 WHERE reserved >= 2")
        conn.commit()
        conn.close()
        self.assertFalse(reporting.reconcile(self.db)["ok"])

    def test_oversized_quantity_is_rejected(self):
        for qty in (10 ** 30, 2 ** 62):
            with self.assertRaises(AppError):
                self.so(qty)

    def test_non_canonical_date_is_rejected(self):
        for bad in ("2026-1-5", "20260105"):
            with self.assertRaises(AppError):
                self.so(1, due_date=bad)

    def test_retried_order_creation_does_not_duplicate(self):
        first = self.so(1, idempotency_key="c1")
        again = self.so(1, idempotency_key="c1")
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(len(sales.list_sales_orders(self.db)), 1)

    def test_draft_order_is_not_reported_backordered(self):
        self.so(5, post_now=False)
        self.assertEqual(sales.list_sales_orders(self.db)[0]["backordered"], 0)

    def test_posted_documents_are_immutable_in_database(self):
        order = self.so(2)
        sales.allocate_sales_order(self.db, order["id"], {"idempotency_key": "a"})
        sales.ship_sales_order(self.db, order["id"], {"idempotency_key": "s"})
        conn = sqlite3.connect(self.db)
        try:
            for sql in ("UPDATE shipment_lines SET qty = 1", "DELETE FROM shipments"):
                with self.assertRaises(sqlite3.DatabaseError):
                    conn.execute(sql)
        finally:
            conn.close()

    def test_csv_neutralizes_formulas(self):
        catalog.create_product(self.db, {"sku": "X-1", "name": "=1+1", "unit": "each"})
        text = ledger.export_stock_csv(self.db)
        self.assertIn("'=1+1", text)


class RescueHttp(DomainCase):
    def setUp(self):
        super().setUp()
        self.srv = server.create_server(self.db)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)

    def tearDown(self):
        self.conn.close()
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def req(self, method, path, body=None, headers=None):
        headers = {"Content-Type": "application/json"} if headers is None else headers
        self.conn.request(method, path, body=body, headers=headers)
        res = self.conn.getresponse()
        return res.status, res.read()

    def test_cross_site_writes_are_refused(self):
        body = json.dumps({"confirm": "RESET DEMO"})
        for headers in ({"Content-Type": "text/plain"},
                        {"Content-Type": "application/json", "Origin": "http://evil.example"},
                        {"Content-Type": "application/json", "Host": "evil.example"}):
            status, _ = self.req("POST", "/api/reset-demo", body, headers)
            self.assertIn(status, (403, 415), headers)
            self.conn.close()

    def test_rejected_request_does_not_poison_connection(self):
        status, _ = self.req("POST", "/api/sales-orders/abc/allocate", '{"idempotency_key":"z"}')
        self.assertEqual(status, 404)
        status, _ = self.req("GET", "/api/health")
        self.assertEqual(status, 200)

    def test_bad_query_parameters_are_client_errors(self):
        for path in ("/api/movements?limit=abc", "/api/movements?product_id=x",
                     "/api/transfers?limit=x"):
            status, _ = self.req("GET", path)
            self.assertEqual(status, 400, path)


if __name__ == "__main__":
    unittest.main()
