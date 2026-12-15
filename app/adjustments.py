"""Quantity adjustments with a mandatory reason; never below existing reservations."""

import sqlite3

from . import db as dbm
from .common import (add_movement, doc_number, ensure_stock, handle_integrity_error, idem_lookup,
                     idem_store, idempotency_key, int_field, replayed, request_payload,
                     require_active, require_object, require_row, stock_row, text_field, utcnow)
from .errors import ConflictError, ValidationError


def _adjustment_detail(conn, adjustment_id):
    row = conn.execute(
        "SELECT a.*, printf('ADJ-%04d', a.id) AS adjustment_no, p.sku, p.name AS product_name, p.unit,"
        " l.code AS location_code FROM stock_adjustments a JOIN products p ON p.id = a.product_id"
        " JOIN locations l ON l.id = a.location_id WHERE a.id = ?", (adjustment_id,)).fetchone()
    return dict(row) if row else None


def list_adjustments(db_path, limit=100):
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT a.*, printf('ADJ-%04d', a.id) AS adjustment_no, p.sku, p.name AS product_name, p.unit,"
            " l.code AS location_code FROM stock_adjustments a JOIN products p ON p.id = a.product_id"
            " JOIN locations l ON l.id = a.location_id ORDER BY a.id DESC LIMIT ?",
            (max(1, min(int(limit), 1000)),)).fetchall()
    return [dict(r) for r in rows]


def adjust_stock(db_path, data):
    require_object(data)
    key = idempotency_key(data)
    payload = request_payload(data)
    try:
        with dbm.write_tx(db_path) as conn:
            req_hash, stored = idem_lookup(conn, "adjustment", key, payload)
            if stored is not None:
                return replayed(stored)
            now = utcnow()
            product_id = int_field(data.get("product_id"), "product_id", minimum=1)
            location_id = int_field(data.get("location_id"), "location_id", minimum=1)
            delta = int_field(data.get("qty_delta"), "qty_delta", minimum=-1000000000, maximum=1000000000)
            if delta == 0:
                raise ValidationError("qty_delta must be a non-zero integer.", code="INVALID_ADJUSTMENT")
            reason = text_field(data, "reason", required=True, max_len=500)
            product = require_active(require_row(conn, "products", product_id, "Product"), "Product")
            loc = require_active(require_row(conn, "locations", location_id, "Location"), "Location")
            ensure_stock(conn, product_id, location_id, now)
            cur_state = stock_row(conn, product_id, location_id)
            new_on_hand = cur_state["on_hand"] + delta
            if new_on_hand < 0:
                raise ConflictError(
                    "Adjustment of %+d would make %s at %s negative (on hand %d)."
                    % (delta, product["sku"], loc["code"], cur_state["on_hand"]),
                    code="INSUFFICIENT_ON_HAND", details={"on_hand": cur_state["on_hand"], "delta": delta})
            if new_on_hand < cur_state["reserved"]:
                raise ConflictError(
                    "Adjustment of %+d would leave %d on hand for %s at %s, below %d reserved unit(s)."
                    % (delta, new_on_hand, product["sku"], loc["code"], cur_state["reserved"]),
                    code="ADJUSTMENT_BELOW_RESERVED",
                    details={"on_hand": cur_state["on_hand"], "reserved": cur_state["reserved"],
                             "delta": delta, "new_on_hand": new_on_hand})
            conn.execute("UPDATE stock SET on_hand = ?, updated_at = ? WHERE product_id = ? AND location_id = ?",
                         (new_on_hand, now, product_id, location_id))
            cur = conn.execute(
                "INSERT INTO stock_adjustments(product_id, location_id, qty_delta, reason, idempotency_key, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)", (product_id, location_id, delta, reason, key, now))
            adjustment_id = cur.lastrowid
            adjustment_no = doc_number("ADJ", adjustment_id)
            add_movement(conn, now, product_id, location_id, "ADJUSTMENT", delta, "STOCK_ADJUSTMENT", adjustment_id,
                         "Adjustment %s — %s" % (adjustment_no, reason))
            response = {"adjustment": _adjustment_detail(conn, adjustment_id),
                        "stock": stock_row(conn, product_id, location_id), "replayed": False}
            idem_store(conn, "adjustment", key, req_hash, response)
            return response
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc
