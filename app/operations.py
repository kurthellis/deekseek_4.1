"""Bin-to-bin stock transfers of available (unreserved) inventory."""

import sqlite3

from . import db as dbm
from .common import (add_movement, doc_number, ensure_stock, handle_integrity_error, idem_lookup,
                     idem_store, idempotency_key, int_field, qty_field, replayed, request_payload,
                     require_active, require_object, require_row, stock_row, text_field, utcnow)
from .errors import ConflictError, ValidationError


def _transfer_detail(conn, transfer_id):
    row = conn.execute(
        "SELECT t.*, printf('TRF-%04d', t.id) AS transfer_no, p.sku, p.name AS product_name, p.unit,"
        " lf.code AS from_location_code, lt.code AS to_location_code"
        " FROM stock_transfers t JOIN products p ON p.id = t.product_id"
        " JOIN locations lf ON lf.id = t.from_location_id JOIN locations lt ON lt.id = t.to_location_id"
        " WHERE t.id = ?", (transfer_id,)).fetchone()
    return dict(row) if row else None


def list_transfers(db_path, limit=100):
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT t.*, printf('TRF-%04d', t.id) AS transfer_no, p.sku, p.name AS product_name, p.unit,"
            " lf.code AS from_location_code, lt.code AS to_location_code"
            " FROM stock_transfers t JOIN products p ON p.id = t.product_id"
            " JOIN locations lf ON lf.id = t.from_location_id JOIN locations lt ON lt.id = t.to_location_id"
            " ORDER BY t.id DESC LIMIT ?", (max(1, min(int(limit), 1000)),)).fetchall()
    return [dict(r) for r in rows]


def transfer_stock(db_path, data):
    require_object(data)
    key = idempotency_key(data)
    payload = request_payload(data)
    try:
        with dbm.write_tx(db_path) as conn:
            req_hash, stored = idem_lookup(conn, "transfer", key, payload)
            if stored is not None:
                return replayed(stored)
            now = utcnow()
            product_id = int_field(data.get("product_id"), "product_id", minimum=1)
            from_id = int_field(data.get("from_location_id"), "from_location_id", minimum=1)
            to_id = int_field(data.get("to_location_id"), "to_location_id", minimum=1)
            qty = qty_field(data, "quantity", minimum=1)
            reason = text_field(data, "reason", max_len=500, default="")
            product = require_active(require_row(conn, "products", product_id, "Product"), "Product")
            src = require_active(require_row(conn, "locations", from_id, "Location"), "Location")
            dst = require_active(require_row(conn, "locations", to_id, "Location"), "Location")
            if from_id == to_id:
                raise ValidationError("Source and destination locations must differ.", code="SAME_LOCATION")
            ensure_stock(conn, product_id, from_id, now)
            state = stock_row(conn, product_id, from_id)
            if qty > state["available"]:
                raise ConflictError(
                    "Cannot transfer %d of %s from %s: only %d unreserved unit(s) are available"
                    " (on hand %d, reserved %d). Reserved stock is not moved."
                    % (qty, product["sku"], src["code"], state["available"], state["on_hand"], state["reserved"]),
                    code="INSUFFICIENT_AVAILABLE",
                    details={"available": state["available"], "on_hand": state["on_hand"],
                             "reserved": state["reserved"], "requested": qty})
            ensure_stock(conn, product_id, to_id, now)
            conn.execute("UPDATE stock SET on_hand = on_hand - ?, updated_at = ?"
                         " WHERE product_id = ? AND location_id = ?", (qty, now, product_id, from_id))
            conn.execute("UPDATE stock SET on_hand = on_hand + ?, updated_at = ?"
                         " WHERE product_id = ? AND location_id = ?", (qty, now, product_id, to_id))
            cur = conn.execute(
                "INSERT INTO stock_transfers(product_id, from_location_id, to_location_id, qty, reason,"
                " idempotency_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (product_id, from_id, to_id, qty, reason, key, now))
            transfer_id = cur.lastrowid
            transfer_no = doc_number("TRF", transfer_id)
            note = "Transfer %s%s" % (transfer_no, (" — " + reason) if reason else "")
            add_movement(conn, now, product_id, from_id, "TRANSFER_OUT", -qty, "STOCK_TRANSFER", transfer_id, note)
            add_movement(conn, now, product_id, to_id, "TRANSFER_IN", qty, "STOCK_TRANSFER", transfer_id, note)
            response = {"transfer": _transfer_detail(conn, transfer_id),
                        "from_stock": stock_row(conn, product_id, from_id),
                        "to_stock": stock_row(conn, product_id, to_id), "replayed": False}
            idem_store(conn, "transfer", key, req_hash, response)
            return response
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc
