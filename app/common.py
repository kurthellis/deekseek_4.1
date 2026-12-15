"""Shared validation, idempotency and small database helpers."""

import hashlib
import json
import re
from datetime import date, datetime

from .db import utcnow
from .errors import ConflictError, NotFoundError, ValidationError

DOC_FORMATS = {
    "SO": "SO-%04d", "PO": "PO-%04d", "RCP": "RCP-%04d", "SHP": "SHP-%04d",
    "RET": "RET-%04d", "TRF": "TRF-%04d", "ADJ": "ADJ-%04d",
}


# Upper bound for any integer input; keeps SQLite 64-bit sums far from overflow.
MAX_INT = 1_000_000_000


def doc_number(kind, ident):
    return DOC_FORMATS[kind] % int(ident)


def today_iso():
    return date.today().isoformat()


def require_object(data, what="request body"):
    if not isinstance(data, dict):
        raise ValidationError("%s must be a JSON object." % what, code="INVALID_BODY")
    return data


def text_field(data, key, *, required=False, max_len=200, default=""):
    value = data.get(key, default)
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError("Field '%s' must be a string." % key, code="INVALID_FIELD",
                              details={"field": key})
    value = value.strip()
    if required and not value:
        raise ValidationError("Field '%s' is required." % key, code="REQUIRED_FIELD",
                              details={"field": key})
    if len(value) > max_len:
        raise ValidationError("Field '%s' is too long (maximum %d characters)." % (key, max_len),
                              code="FIELD_TOO_LONG", details={"field": key, "max": max_len})
    return value


def int_field(value, field, *, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError("Field '%s' must be an integer." % field, code="INVALID_INTEGER",
                              details={"field": field})
    if minimum is not None and value < minimum:
        raise ValidationError("Field '%s' must be at least %d." % (field, minimum),
                              code="OUT_OF_RANGE", details={"field": field, "minimum": minimum})
    if maximum is None:
        maximum = MAX_INT
    if value > maximum:
        raise ValidationError("Field '%s' must be at most %d." % (field, maximum),
                              code="OUT_OF_RANGE", details={"field": field, "maximum": maximum})
    return value


def qty_field(data, key="quantity", *, minimum=1):
    if key not in data:
        raise ValidationError("Field '%s' is required." % key, code="REQUIRED_FIELD",
                              details={"field": key})
    return int_field(data[key], key, minimum=minimum)


def date_field(data, key="due_date"):
    value = data.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValidationError("Field '%s' must be a YYYY-MM-DD date or empty." % key,
                              code="INVALID_DATE", details={"field": key})
    value = value.strip()
    if not value:
        return None
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError(value)
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValidationError("Field '%s' must be a valid YYYY-MM-DD date." % key,
                              code="INVALID_DATE", details={"field": key})
    return value


def require_row(conn, table, ident, label):
    """Fetch a row by primary key from an internal, whitelisted table name."""
    allowed = {"products", "locations", "suppliers", "customers", "sales_orders",
               "sales_order_lines", "purchase_orders", "purchase_order_lines",
               "shipments", "shipment_lines", "returns"}
    if table not in allowed:
        raise RuntimeError("unexpected table reference")
    row = conn.execute("SELECT * FROM %s WHERE id = ?" % table, (ident,)).fetchone()
    if row is None:
        raise NotFoundError("%s %s was not found." % (label, ident), code="NOT_FOUND")
    return row


def require_active(row, label):
    if "active" in row.keys() and not row["active"]:
        raise ConflictError("%s %s is inactive." % (label, row["id"]), code="INACTIVE_RECORD")
    return row


# ------------------------------------------------------------------ idempotency
def idempotency_key(data):
    key = data.get("idempotency_key")
    if not isinstance(key, str) or not key.strip():
        raise ValidationError(
            "An idempotency_key is required so retried requests cannot repeat a posted movement.",
            code="IDEMPOTENCY_KEY_REQUIRED")
    key = key.strip()
    if len(key) > 200 or any(ch.isspace() for ch in key):
        raise ValidationError("idempotency_key must be a single token of at most 200 characters.",
                              code="INVALID_IDEMPOTENCY_KEY")
    return key


def _canonical_hash(scope, payload):
    blob = json.dumps({"scope": scope, "payload": payload}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def request_payload(data, **context):
    """Return the request body without the idempotency key, plus routing context."""
    payload = {k: v for k, v in data.items() if k != "idempotency_key"}
    for k, v in context.items():
        payload["__" + k] = v
    return payload


def idem_lookup(conn, scope, key, payload):
    """Return (request_hash, stored_response_or_None). Detects key reuse with a different body."""
    req_hash = _canonical_hash(scope, payload)
    row = conn.execute(
        "SELECT request_hash, response_json FROM idempotency_keys WHERE scope = ? AND key = ?",
        (scope, key)).fetchone()
    if row is None:
        return req_hash, None
    if row["request_hash"] != req_hash:
        raise ConflictError(
            "Idempotency key '%s' was already used for a different %s request." % (key, scope),
            code="IDEMPOTENCY_CONFLICT", details={"scope": scope, "key": key})
    return req_hash, json.loads(row["response_json"])


def idem_store(conn, scope, key, req_hash, response, status_code=200):
    conn.execute(
        "INSERT INTO idempotency_keys(scope, key, request_hash, response_json, status_code, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (scope, key, req_hash, json.dumps(response, ensure_ascii=False), status_code, utcnow()))


def replayed(response):
    """Copy of a stored response marked as an idempotent replay."""
    copy = dict(response)
    copy["replayed"] = True
    return copy


# ------------------------------------------------------------------ stock helpers
def ensure_stock(conn, product_id, location_id, now):
    conn.execute(
        "INSERT INTO stock(product_id, location_id, on_hand, reserved, updated_at)"
        " VALUES (?, ?, 0, 0, ?) ON CONFLICT(product_id, location_id) DO NOTHING",
        (product_id, location_id, now))


def ensure_stock_for_product(conn, product_id, now):
    conn.execute(
        "INSERT OR IGNORE INTO stock(product_id, location_id, on_hand, reserved, updated_at)"
        " SELECT ?, id, 0, 0, ? FROM locations", (product_id, now))


def ensure_stock_for_location(conn, location_id, now):
    conn.execute(
        "INSERT OR IGNORE INTO stock(product_id, location_id, on_hand, reserved, updated_at)"
        " SELECT id, ?, 0, 0, ? FROM products", (location_id, now))


def stock_row(conn, product_id, location_id):
    row = conn.execute(
        "SELECT on_hand, reserved FROM stock WHERE product_id = ? AND location_id = ?",
        (product_id, location_id)).fetchone()
    if row is None:
        return {"on_hand": 0, "reserved": 0, "available": 0}
    return {"on_hand": row["on_hand"], "reserved": row["reserved"],
            "available": row["on_hand"] - row["reserved"]}


def add_movement(conn, now, product_id, location_id, movement_type, qty_delta,
                 ref_type, ref_id=None, note=""):
    cur = conn.execute(
        "INSERT INTO stock_movements(created_at, product_id, location_id, movement_type,"
        " qty_delta, ref_type, ref_id, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (now, product_id, location_id, movement_type, qty_delta, ref_type, ref_id, note))
    return cur.lastrowid


def add_allocation_event(conn, now, order_line_id, location_id, qty_delta, event_type,
                         ref_type="", ref_id=None):
    cur = conn.execute(
        "INSERT INTO allocation_events(created_at, order_line_id, location_id, qty_delta,"
        " event_type, ref_type, ref_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now, order_line_id, location_id, qty_delta, event_type, ref_type, ref_id))
    return cur.lastrowid


def add_event(conn, doc_type, doc_id, event_type, details="", now=None):
    cur = conn.execute(
        "INSERT INTO order_events(created_at, doc_type, doc_id, event_type, details)"
        " VALUES (?, ?, ?, ?, ?)", (now or utcnow(), doc_type, doc_id, event_type, details))
    return cur.lastrowid


def order_events(conn, doc_type, doc_id):
    rows = conn.execute(
        "SELECT id, event_type, details, created_at FROM order_events"
        " WHERE doc_type = ? AND doc_id = ? ORDER BY id", (doc_type, doc_id)).fetchall()
    return [dict(r) for r in rows]


def handle_integrity_error(exc):
    """Translate low-level constraint failures into a safe, stable API error."""
    msg = str(exc)
    if "UNIQUE constraint failed" in msg:
        return ConflictError("The operation conflicts with an existing record or operation key.",
                             code="DUPLICATE_RECORD", details={"constraint": "unique"})
    if "CHECK constraint failed" in msg:
        return ConflictError("The operation would violate a quantity invariant.",
                             code="INVARIANT_VIOLATION", details={"constraint": "check"})
    return ConflictError("The operation violated a data integrity constraint.",
                         code="CONSTRAINT_VIOLATION", details={"constraint": "database"})
