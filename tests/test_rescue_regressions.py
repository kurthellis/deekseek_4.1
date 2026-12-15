"""Regression tests for WAREHOUSE-003 rescue corrections.

Each test targets a defect independently found in the inherited implementation:
date normalization, posted-document immutability, reconciliation blind spots,
HTTP query validation and keep-alive body draining.
"""

import http.client
import sqlite3
import unittest

from base import DomainCase
from test_http import HttpBase
from app import adjustments, db as dbm, operations, purchasing, reporting, returns, sales
from app.errors import ValidationError


class DateNormalizationTests(DomainCase):
    def test_non_padded_date_is_normalized_and_invalid_calendar_dates_rejected(self):
        order = self.so([("W-100", 1)], due_date="2026-1-5")
        self.assertEqual(order["due_date"], "2026-01-05")
        with self.assertRaises(ValidationError) as ctx:
            self.so([("W-100", 1)], due_date="2026-02-30")
        self.assertEqual(ctx.exception.code, "INVALID_DATE")


class PostedDocumentImmutabilityTests(DomainCase):
    def test_posted_documents_reject_direct_update_and_delete(self):
        po = self.po([("W-100", 10)])
        receipt = purchasing.receive_purchase_order(self.db, po["id"], {
            "idempotency_key": "imm-rcpt",
            "lines": [{"po_line_id": po["lines"][0]["id"], "quantity": 4,
                       "location_id": self.loc("B-01")}]})["receipt"]

        order = self.so([("W-100", 5)])
        sales.allocate_sales_order(self.db, order["id"], {"idempotency_key": "imm-alloc"})
        shipment = sales.ship_sales_order(self.db, order["id"], {"idempotency_key": "imm-ship"})["shipment"]

        ret = returns.create_return(self.db, {
            "idempotency_key": "imm-ret", "shipment_id": shipment["id"],
            "location_id": self.loc("A-01"),
            "lines": [{"shipment_line_id": shipment["lines"][0]["id"], "quantity": 1}]})["return"]

        trf = operations.transfer_stock(self.db, {
            "idempotency_key": "imm-trf", "product_id": self.sku("G-200"),
            "from_location_id": self.loc("A-01"), "to_location_id": self.loc("C-01"),
            "quantity": 1})["transfer"]

        adj = adjustments.adjust_stock(self.db, {
            "idempotency_key": "imm-adj", "product_id": self.sku("G-200"),
            "location_id": self.loc("A-01"), "qty_delta": 1, "reason": "immutability check"})["adjustment"]

        targets = [
            ("purchase_receipts", "note='tampered'", receipt["id"]),
            ("purchase_receipt_lines", "qty=qty+1", receipt["lines"][0]["id"]),
            ("shipments", "note='tampered'", shipment["id"]),
            ("shipment_lines", "qty=qty+1", shipment["lines"][0]["id"]),
            ("returns", "note='tampered'", ret["id"]),
            ("stock_transfers", "reason='tampered'", trf["id"]),
            ("stock_adjustments", "reason='tampered'", adj["id"]),
        ]
        for table, assignment, ident in targets:
            with self.subTest(table=table, op="update"):
                with dbm.connect(self.db) as conn:
                    with self.assertRaises(sqlite3.IntegrityError):
                        conn.execute("UPDATE %s SET %s WHERE id = ?" % (table, assignment), (ident,))
            with self.subTest(table=table, op="delete"):
                with dbm.connect(self.db) as conn:
                    with self.assertRaises(sqlite3.IntegrityError):
                        conn.execute("DELETE FROM %s WHERE id = ?" % table, (ident,))

class ReconciliationBlindSpotTests(DomainCase):
    def test_reconcile_detects_phantom_receipt_movement(self):
        po = self.po([("W-100", 10)])
        receipt = purchasing.receive_purchase_order(self.db, po["id"], {
            "idempotency_key": "recon-rcpt",
            "lines": [{"po_line_id": po["lines"][0]["id"], "quantity": 10,
                       "location_id": self.loc("A-01")}]})["receipt"]
        self.assertTrue(reporting.reconcile(self.db)["ok"])
        with dbm.connect(self.db) as conn:
            conn.execute(
                "INSERT INTO stock_movements(created_at, product_id, location_id, movement_type,"
                " qty_delta, ref_type, ref_id, note)"
                " VALUES ('2026-01-01T00:00:00.000Z', ?, ?, 'RECEIPT', 5, 'PURCHASE_RECEIPT', ?, 'phantom')",
                (self.sku("W-100"), self.loc("A-01"), receipt["id"]))
            conn.execute(
                "UPDATE stock SET on_hand = on_hand + 5 WHERE product_id = ? AND location_id = ?",
                (self.sku("W-100"), self.loc("A-01")))
        result = reporting.reconcile(self.db)
        self.assertFalse(result["ok"])
        self.assertIn("RECEIPT_LEDGER_MISMATCH", {i["code"] for i in result["issues"]})

    def test_reconcile_detects_allocation_ledger_mismatch(self):
        order = self.so([("W-100", 100)])
        line_id = order["lines"][0]["id"]
        sales.allocate_sales_order(self.db, order["id"], {
            "idempotency_key": "recon-alloc",
            "lines": [{"order_line_id": line_id, "quantity": 20}]})
        self.assertTrue(reporting.reconcile(self.db)["ok"])
        with dbm.connect(self.db) as conn:
            conn.execute("UPDATE allocations SET qty = qty + 1 WHERE order_line_id = ? AND qty > 0",
                         (line_id,))
            conn.execute(
                "UPDATE stock SET reserved = reserved + 1 WHERE product_id = ? AND location_id = ?",
                (self.sku("W-100"), self.loc("A-01")))
        result = reporting.reconcile(self.db)
        self.assertFalse(result["ok"])
        self.assertIn("ALLOCATION_LEDGER_MISMATCH", {i["code"] for i in result["issues"]})


class HttpRobustnessTests(HttpBase):
    def test_invalid_query_parameters_return_400_not_500(self):
        self.start_server()
        paths = [
            "/api/movements?limit=abc",
            "/api/movements?product_id=abc",
            "/api/movements?location_id=abc",
            "/api/movements?offset=xyz",
            "/api/transfers?limit=nope",
            "/api/adjustments?limit=nope",
        ]
        for path in paths:
            with self.subTest(path=path):
                status, body, _ = self.request("GET", path)
                self.assertEqual(status, 400, body)
                self.assertEqual(body["error"]["code"], "INVALID_FILTER")

    def test_unread_body_on_error_does_not_desync_keep_alive_connection(self):
        self.start_server()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            payload = b'{"ignored":"body"}'
            conn.request("POST", "/api/does-not-exist", body=payload,
                         headers={"Content-Type": "application/json",
                                  "Content-Length": str(len(payload))})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 404)
            conn.request("GET", "/api/health")
            resp2 = conn.getresponse()
            body = resp2.read()
            self.assertEqual(resp2.status, 200, body)
        finally:
            conn.close()


class MigrationTests(unittest.TestCase):
    def test_init_db_migrates_v1_database_and_installs_new_triggers(self):
        import os
        import shutil
        import tempfile

        from app import db as dbm
        tmp = tempfile.mkdtemp(prefix="warehouse003_mig_")
        try:
            db_path = os.path.join(tmp, "warehouse.db")
            dbm.init_db(db_path)
            new_triggers = [
                "trg_receipts_no_update", "trg_receipts_no_delete",
                "trg_receipt_lines_no_update", "trg_receipt_lines_no_delete",
                "trg_shipments_no_update", "trg_shipments_no_delete",
                "trg_shipment_lines_no_update", "trg_shipment_lines_no_delete",
                "trg_returns_no_update", "trg_returns_no_delete",
                "trg_transfers_no_update", "trg_transfers_no_delete",
                "trg_adjustments_no_update", "trg_adjustments_no_delete",
            ]
            with dbm.connect(db_path) as conn:
                for name in new_triggers:
                    conn.execute("DROP TRIGGER %s" % name)
                conn.execute("DELETE FROM schema_migrations WHERE version = 2")
            self.assertEqual(dbm.schema_version(db_path), 1)
            dbm.init_db(db_path)
            self.assertEqual(dbm.schema_version(db_path), 2)
            with dbm.connect(db_path) as conn:
                names = {r["name"] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
            for name in new_triggers:
                self.assertIn(name, names)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

