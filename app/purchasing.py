"""Purchase order lifecycle: draft editing, posting, partial receipts, cancellation."""

import sqlite3

from . import db as dbm
from .common import (add_event, add_movement, date_field, doc_number, ensure_stock,
                     handle_integrity_error, idem_lookup, idem_store, idempotency_key,
                     int_field, order_events, qty_field, replayed, request_payload,
                     require_active, require_object, require_row, text_field, today_iso)
from .errors import ConflictError, NotFoundError, ValidationError

RECEIVABLE = ("OPEN", "PARTIALLY_RECEIVED")


def _receipts_for_po(conn, po_id):
    receipts = []
    for r in conn.execute(
            "SELECT id, printf('RCP-%04d', id) AS receipt_no, note, created_at"
            " FROM purchase_receipts WHERE po_id = ? ORDER BY id", (po_id,)).fetchall():
        item = dict(r)
        item["lines"] = [dict(x) for x in conn.execute(
            "SELECT rl.id, rl.po_line_id, pol.line_no, p.sku, p.name AS product_name,"
            " rl.location_id, l.code AS location_code, rl.qty"
            " FROM purchase_receipt_lines rl"
            " JOIN purchase_order_lines pol ON pol.id = rl.po_line_id"
            " JOIN products p ON p.id = pol.product_id"
            " JOIN locations l ON l.id = rl.location_id"
            " WHERE rl.receipt_id = ? ORDER BY rl.id", (r["id"],)).fetchall()]
        receipts.append(item)
    return receipts


def _po_detail(conn, po_id):
    row = conn.execute(
        "SELECT po.*, s.code AS supplier_code, s.name AS supplier_name,"
        " printf('PO-%04d', po.id) AS po_number"
        " FROM purchase_orders po JOIN suppliers s ON s.id = po.supplier_id WHERE po.id = ?",
        (po_id,)).fetchone()
    if row is None:
        raise NotFoundError("Purchase order %s was not found." % po_id, code="NOT_FOUND")
    detail = dict(row)
    lines = [dict(r) for r in conn.execute(
        "SELECT pol.*, p.sku, p.name AS product_name, p.unit,"
        " pol.qty_ordered - pol.qty_received AS qty_outstanding"
        " FROM purchase_order_lines pol JOIN products p ON p.id = pol.product_id"
        " WHERE pol.po_id = ? ORDER BY pol.line_no", (po_id,)).fetchall()]
    detail["lines"] = lines
    detail["totals"] = {
        "ordered": sum(l["qty_ordered"] for l in lines),
        "received": sum(l["qty_received"] for l in lines),
        "outstanding": sum(l["qty_outstanding"] for l in lines),
        "line_count": len(lines),
    }
    detail["receipts"] = _receipts_for_po(conn, po_id)
    detail["events"] = order_events(conn, "PURCHASE_ORDER", po_id)
    detail["overdue"] = bool(detail["status"] in RECEIVABLE and detail["totals"]["outstanding"] > 0
                             and detail["expected_date"] and detail["expected_date"] < today_iso())
    return detail


def _receipt_detail(conn, receipt_id):
    r = conn.execute(
        "SELECT r.*, printf('RCP-%04d', r.id) AS receipt_no, printf('PO-%04d', po.id) AS po_number"
        " FROM purchase_receipts r JOIN purchase_orders po ON po.id = r.po_id WHERE r.id = ?",
        (receipt_id,)).fetchone()
    item = dict(r)
    item["lines"] = [dict(x) for x in conn.execute(
        "SELECT rl.id, rl.po_line_id, pol.line_no, p.sku, p.name AS product_name,"
        " rl.location_id, l.code AS location_code, rl.qty"
        " FROM purchase_receipt_lines rl"
        " JOIN purchase_order_lines pol ON pol.id = rl.po_line_id"
        " JOIN products p ON p.id = pol.product_id"
        " JOIN locations l ON l.id = rl.location_id"
        " WHERE rl.receipt_id = ? ORDER BY rl.id", (receipt_id,)).fetchall()]
    return item


def list_purchase_orders(db_path, status=None, search=None, queue=None):
    statuses = None
    if status:
        statuses = [s.strip().upper() for s in str(status).split(",") if s.strip()]
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT po.*, s.code AS supplier_code, s.name AS supplier_name,"
            " printf('PO-%04d', po.id) AS po_number,"
            " (SELECT COALESCE(SUM(qty_ordered), 0) FROM purchase_order_lines l WHERE l.po_id = po.id) AS ordered,"
            " (SELECT COALESCE(SUM(qty_received), 0) FROM purchase_order_lines l WHERE l.po_id = po.id) AS received,"
            " (SELECT COUNT(*) FROM purchase_order_lines l WHERE l.po_id = po.id) AS line_count"
            " FROM purchase_orders po JOIN suppliers s ON s.id = po.supplier_id"
            " ORDER BY po.id DESC").fetchall()
    today = today_iso()
    items = []
    for r in rows:
        item = dict(r)
        item["outstanding"] = item["ordered"] - item["received"]
        item["overdue"] = bool(item["status"] in RECEIVABLE and item["outstanding"] > 0
                               and item["expected_date"] and item["expected_date"] < today)
        if statuses and item["status"] not in statuses:
            continue
        if queue == "receiving" and not (item["status"] in RECEIVABLE and item["outstanding"] > 0):
            continue
        if search:
            needle = str(search).strip().lower()
            hay = " ".join(str(item.get(k) or "") for k in
                           ("po_number", "supplier_code", "supplier_name", "notes")).lower()
            if needle and needle not in hay:
                continue
        items.append(item)
    return items


def get_purchase_order(db_path, po_id):
    with dbm.read_conn(db_path) as conn:
        return _po_detail(conn, po_id)


def _validate_draft_input(conn, data):
    require_object(data)
    supplier_id = int_field(data.get("supplier_id"), "supplier_id", minimum=1)
    supplier = require_row(conn, "suppliers", supplier_id, "Supplier")
    require_active(supplier, "Supplier")
    expected_date = date_field(data, "expected_date")
    notes = text_field(data, "notes", max_len=1000, default="")
    raw_lines = data.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise ValidationError("A purchase order needs at least one line.", code="LINES_REQUIRED")
    if len(raw_lines) > 200:
        raise ValidationError("A purchase order may have at most 200 lines.", code="TOO_MANY_LINES")
    lines = []
    for index, raw in enumerate(raw_lines, start=1):
        if not isinstance(raw, dict):
            raise ValidationError("Line %d must be an object." % index, code="INVALID_LINE")
        product_id = int_field(raw.get("product_id"), "product_id", minimum=1)
        product = require_row(conn, "products", product_id, "Product")
        require_active(product, "Product")
        quantity = qty_field(raw, "quantity", minimum=1)
        lines.append((product_id, quantity))
    return supplier_id, expected_date, notes, lines


def _insert_lines(conn, po_id, lines):
    for line_no, (product_id, quantity) in enumerate(lines, start=1):
        conn.execute(
            "INSERT INTO purchase_order_lines(po_id, line_no, product_id, qty_ordered)"
            " VALUES (?, ?, ?, ?)", (po_id, line_no, product_id, quantity))


def _post_po(conn, po_id, now):
    po = require_row(conn, "purchase_orders", po_id, "Purchase order")
    if po["status"] != "DRAFT":
        raise ConflictError("Only draft purchase orders can be posted (current status: %s)."
                            % po["status"], code="ORDER_NOT_EDITABLE")
    count = conn.execute("SELECT COUNT(*) AS c FROM purchase_order_lines WHERE po_id = ?",
                         (po_id,)).fetchone()["c"]
    if count == 0:
        raise ConflictError("Cannot post a purchase order with no lines.", code="LINES_REQUIRED")
    conn.execute("UPDATE purchase_orders SET status = 'OPEN', updated_at = ? WHERE id = ?",
                 (now, po_id))
    add_event(conn, "PURCHASE_ORDER", po_id, "POSTED",
              "Posted with %d line(s); awaiting receipt." % count, now)


def create_purchase_order(db_path, data):
    require_object(data)
    post_now = data.get("post_now", False)
    if not isinstance(post_now, bool):
        raise ValidationError("post_now must be true or false.", code="INVALID_FIELD")
    # Optional key: when supplied, a retried create returns the original order.
    key = idempotency_key(data) if data.get("idempotency_key") is not None else None
    payload = request_payload(data)
    now = dbm.utcnow()
    try:
        with dbm.write_tx(db_path) as conn:
            if key:
                req_hash, stored = idem_lookup(conn, "po_create", key, payload)
                if stored is not None:
                    return replayed(stored)
            supplier_id, expected_date, notes, lines = _validate_draft_input(conn, data)
            cur = conn.execute(
                "INSERT INTO purchase_orders(supplier_id, status, expected_date, notes, created_at, updated_at)"
                " VALUES (?, 'DRAFT', ?, ?, ?, ?)", (supplier_id, expected_date, notes, now, now))
            po_id = cur.lastrowid
            _insert_lines(conn, po_id, lines)
            add_event(conn, "PURCHASE_ORDER", po_id, "CREATED",
                      "Draft created with %d line(s)." % len(lines), now)
            if post_now:
                _post_po(conn, po_id, now)
            response = _po_detail(conn, po_id)
            if key:
                idem_store(conn, "po_create", key, req_hash, response)
            return response
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def update_purchase_order(db_path, po_id, data):
    now = dbm.utcnow()
    try:
        with dbm.write_tx(db_path) as conn:
            po = require_row(conn, "purchase_orders", po_id, "Purchase order")
            if po["status"] != "DRAFT":
                raise ConflictError(
                    "Only draft purchase orders can be edited; %s is %s. Posted history is immutable."
                    % (doc_number("PO", po_id), po["status"]), code="ORDER_NOT_EDITABLE")
            supplier_id, expected_date, notes, lines = _validate_draft_input(conn, data)
            conn.execute(
                "UPDATE purchase_orders SET supplier_id = ?, expected_date = ?, notes = ?, updated_at = ?"
                " WHERE id = ?", (supplier_id, expected_date, notes, now, po_id))
            conn.execute("DELETE FROM purchase_order_lines WHERE po_id = ?", (po_id,))
            _insert_lines(conn, po_id, lines)
            add_event(conn, "PURCHASE_ORDER", po_id, "EDITED",
                      "Draft updated (%d line(s))." % len(lines), now)
            return _po_detail(conn, po_id)
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def post_purchase_order(db_path, po_id):
    try:
        with dbm.write_tx(db_path) as conn:
            _post_po(conn, po_id, dbm.utcnow())
            return _po_detail(conn, po_id)
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def receive_purchase_order(db_path, po_id, data):
    require_object(data)
    key = idempotency_key(data)
    payload = request_payload(data, po_id=po_id)
    try:
        with dbm.write_tx(db_path) as conn:
            req_hash, stored = idem_lookup(conn, "po_receive", key, payload)
            if stored is not None:
                return replayed(stored)
            now = dbm.utcnow()
            po = require_row(conn, "purchase_orders", po_id, "Purchase order")
            po_number = doc_number("PO", po_id)
            if po["status"] not in RECEIVABLE:
                raise ConflictError(
                    "Purchase order %s is %s and cannot receive stock." % (po_number, po["status"]),
                    code="PO_NOT_RECEIVABLE")
            raw_lines = data.get("lines")
            if not isinstance(raw_lines, list) or not raw_lines:
                raise ValidationError("A receipt needs at least one line.", code="LINES_REQUIRED")
            if len(raw_lines) > 200:
                raise ValidationError("A receipt may have at most 200 lines.", code="TOO_MANY_LINES")
            note = text_field(data, "note", max_len=500, default="")
            items = []
            pol_cache, loc_cache = {}, {}
            requested = {}
            for index, raw in enumerate(raw_lines, start=1):
                if not isinstance(raw, dict):
                    raise ValidationError("Receipt line %d must be an object." % index, code="INVALID_LINE")
                po_line_id = int_field(raw.get("po_line_id"), "po_line_id", minimum=1)
                qty = qty_field(raw, "quantity", minimum=1)
                location_id = int_field(raw.get("location_id"), "location_id", minimum=1)
                if po_line_id not in pol_cache:
                    pl = conn.execute(
                        "SELECT pol.*, p.sku, p.name AS product_name, p.unit, p.reorder_point"
                        " FROM purchase_order_lines pol JOIN products p ON p.id = pol.product_id"
                        " WHERE pol.id = ? AND pol.po_id = ?", (po_line_id, po_id)).fetchone()
                    if pl is None:
                        raise ValidationError("Purchase order line %s does not belong to %s."
                                              % (po_line_id, po_number), code="INVALID_LINE")
                    pol_cache[po_line_id] = pl
                if location_id not in loc_cache:
                    loc = require_row(conn, "locations", location_id, "Location")
                    require_active(loc, "Location")
                    loc_cache[location_id] = loc
                requested[po_line_id] = requested.get(po_line_id, 0) + qty
                items.append((po_line_id, qty, location_id))
            for po_line_id, total in requested.items():
                pl = pol_cache[po_line_id]
                outstanding = pl["qty_ordered"] - pl["qty_received"]
                if total > outstanding:
                    raise ConflictError(
                        "Cannot receive %d of %s (%s line %d): only %d outstanding. "
                        "Excessive receipts are rejected."
                        % (total, pl["sku"], po_number, pl["line_no"], outstanding),
                        code="EXCESSIVE_RECEIPT",
                        details={"po_line_id": po_line_id, "requested": total, "outstanding": outstanding})
            cur = conn.execute(
                "INSERT INTO purchase_receipts(po_id, idempotency_key, note, created_at) VALUES (?, ?, ?, ?)",
                (po_id, key, note, now))
            receipt_id = cur.lastrowid
            receipt_no = doc_number("RCP", receipt_id)
            for po_line_id, qty, location_id in items:
                pl = pol_cache[po_line_id]
                loc = loc_cache[location_id]
                conn.execute(
                    "INSERT INTO purchase_receipt_lines(receipt_id, po_line_id, location_id, qty)"
                    " VALUES (?, ?, ?, ?)", (receipt_id, po_line_id, location_id, qty))
                conn.execute("UPDATE purchase_order_lines SET qty_received = qty_received + ? WHERE id = ?",
                             (qty, po_line_id))
                ensure_stock(conn, pl["product_id"], location_id, now)
                conn.execute(
                    "UPDATE stock SET on_hand = on_hand + ?, updated_at = ?"
                    " WHERE product_id = ? AND location_id = ?",
                    (qty, now, pl["product_id"], location_id))
                add_movement(conn, now, pl["product_id"], location_id, "RECEIPT", qty,
                             "PURCHASE_RECEIPT", receipt_id,
                             "Receipt %s for %s line %d%s" % (receipt_no, po_number, pl["line_no"],
                                                             (" — " + note) if note else ""))
            remaining = conn.execute(
                "SELECT COUNT(*) AS c FROM purchase_order_lines WHERE po_id = ? AND qty_received < qty_ordered",
                (po_id,)).fetchone()["c"]
            new_status = "RECEIVED" if remaining == 0 else "PARTIALLY_RECEIVED"
            conn.execute("UPDATE purchase_orders SET status = ?, updated_at = ? WHERE id = ?",
                         (new_status, now, po_id))
            parts = ["%d × %s → %s" % (qty, pol_cache[pid]["sku"], loc_cache[lid]["code"])
                     for pid, qty, lid in items]
            add_event(conn, "PURCHASE_ORDER", po_id, "RECEIVED",
                      "Receipt %s: %s" % (receipt_no, "; ".join(parts)), now)
            response = {
                "receipt": _receipt_detail(conn, receipt_id),
                "order": _po_detail(conn, po_id),
                "replayed": False,
            }
            idem_store(conn, "po_receive", key, req_hash, response)
            return response
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def cancel_purchase_order(db_path, po_id, data):
    require_object(data)
    key = idempotency_key(data)
    payload = request_payload(data, po_id=po_id)
    try:
        with dbm.write_tx(db_path) as conn:
            req_hash, stored = idem_lookup(conn, "po_cancel", key, payload)
            if stored is not None:
                return replayed(stored)
            now = dbm.utcnow()
            po = require_row(conn, "purchase_orders", po_id, "Purchase order")
            po_number = doc_number("PO", po_id)
            if po["status"] in ("RECEIVED", "CANCELED"):
                raise ConflictError("Purchase order %s is %s and cannot be canceled." % (po_number, po["status"]),
                                    code="PO_NOT_CANCELABLE")
            reason = text_field(data, "reason", max_len=500, default="")
            conn.execute(
                "UPDATE purchase_orders SET status = 'CANCELED', canceled_at = ?, cancel_reason = ?,"
                " updated_at = ? WHERE id = ?", (now, reason, now, po_id))
            received = conn.execute(
                "SELECT COALESCE(SUM(qty_received), 0) AS r FROM purchase_order_lines WHERE po_id = ?",
                (po_id,)).fetchone()["r"]
            add_event(conn, "PURCHASE_ORDER", po_id, "CANCELED",
                      ("Outstanding balance canceled; %d unit(s) already received remain in stock. " % received)
                      + (reason or ""), now)
            response = {"order": _po_detail(conn, po_id), "replayed": False}
            idem_store(conn, "po_cancel", key, req_hash, response)
            return response
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc
