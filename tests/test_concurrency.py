"""Concurrent last-unit allocation race and concurrent duplicate idempotency key over HTTP."""

import threading
import unittest

from test_http import HttpBase
from app import catalog, reporting


class ConcurrencyTests(HttpBase):
    def test_http_concurrent_race_for_last_units(self):
        self.start_server()
        # G-200 has exactly 20 available; two orders each want all 20.
        so1 = self.so([("G-200", 20)], customer="CUST-001")
        so2 = self.so([("G-200", 20)], customer="CUST-002")
        results = {}
        barrier = threading.Barrier(2)

        def allocate(oid, key, slot):
            barrier.wait(timeout=10)
            results[slot] = self.request("POST", "/api/sales-orders/%d/allocate" % oid,
                                         {"idempotency_key": key})

        threads = [threading.Thread(target=allocate, args=(so1["id"], "race-1", 1)),
                   threading.Thread(target=allocate, args=(so2["id"], "race-2", 2))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(sorted(results), [1, 2])
        for status, body, _ in results.values():
            self.assertEqual(status, 200, body)
        allocated = sorted(body["allocated_total"] for _, body, _ in results.values())
        self.assertEqual(allocated, [0, 20])
        g = catalog.get_product(self.db, self.sku("G-200"))
        self.assertEqual((g["on_hand"], g["reserved"], g["available"]), (20, 20, 0))
        rec = reporting.reconcile(self.db)
        self.assertTrue(rec["ok"], rec["issues"])

    def test_http_concurrent_duplicate_idempotency_key(self):
        self.start_server()
        order = self.so([("W-100", 10)])
        line = order["lines"][0]["id"]
        status, alloc, _ = self.request("POST", "/api/sales-orders/%d/allocate" % order["id"],
                                        {"idempotency_key": "alloc"})
        self.assertEqual(status, 200)
        body = {"idempotency_key": "concurrent-ship", "lines": [{"order_line_id": line, "quantity": 5}]}
        results = []
        barrier = threading.Barrier(2)

        def ship():
            barrier.wait(timeout=10)
            results.append(self.request("POST", "/api/sales-orders/%d/ship" % order["id"], body))

        threads = [threading.Thread(target=ship), threading.Thread(target=ship)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(len(results), 2)
        for status, payload, _ in results:
            self.assertEqual(status, 200, payload)
        shipment_ids = {payload["shipment"]["id"] for _, payload, _ in results}
        self.assertEqual(len(shipment_ids), 1)
        self.assertEqual(sum(1 for _, payload, _ in results if payload.get("replayed")), 1)
        w = catalog.get_product(self.db, self.sku("W-100"))
        self.assertEqual((w["on_hand"], w["reserved"]), (95, 5))
        self.assert_reconciles()
