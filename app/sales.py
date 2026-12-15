"""Sales order lifecycle: drafts, allocation, shipments, cancellation."""

import sqlite3

from . import db as dbm
from .common import (add_allocation_event, add_event, add_movement, date_field, doc_number,
                     handle_integrity_error, idem_lookup, idem_store, idempotency_key,
                     int_field, order_events, qty_field, replayed, request_payload,
                     require_active, require_object, require_row, text_field, today_iso)
from .errors import ConflictError, NotFoundError, ValidationError


def _shipment_detail(conn, shipment_id):
    row = conn.execute(
        "SELECT sh.*, printf('SHP-%04d', sh.id) AS shipment_no, sh.order_id,"
        " printf('SO-%04d', so.id) AS order_number, so.status AS order_status,"
        " c.code AS customer_code, c.name AS customer_name"
        " FROM shipments sh JOIN sales_orders so ON so.id = sh.order_id"
        " JOIN customers c ON c.id = so.customer_id WHERE sh.id = ?", (shipment_id,)).fetchone()
    if row is None:
        raise NotFoundError("Shipment %s was not found." % shipment_id, code="NOT_FOUND")
    detail = dict(row)
    detail["lines"] = [dict(r) for r in conn.execute(
        "SELECT sl.id, sl.order_line_id, sol.line_no, sol.product_id, p.sku, p.name AS product_name,"
        " p.unit, sl.location_id, l.code AS location_code, sl.qty,"
        " (SELECT COALESCE(SUM(rl.qty), 0) FROM return_lines rl WHERE rl.shipment_line_id = sl.id) AS qty_returned,"
        " sl.qty - (SELECT COALESCE(SUM(rl.qty), 0) FROM return_lines rl WHERE rl.shipment_line_id = sl.id) AS qty_returnable"
        " FROM shipment_lines sl JOIN sales_order_lines sol ON sol.id = sl.order_line_id"
        " JOIN products p ON p.id = sol.product_id JOIN locations l ON l.id = sl.location_id"
        " WHERE sl.shipment_id = ? ORDER BY sl.id", (shipment_id,)).fetchall()]
    returns = []
    for r in conn.execute(
            "SELECT r.id, printf('RET-%04d', r.id) AS return_no, r.note, r.created_at,"
            " r.location_id, l.code AS location_code"
            " FROM returns r JOIN locations l ON l.id = r.location_id"
            " WHERE r.shipment_id = ? ORDER BY r.id", (shipment_id,)).fetchall():
        item = dict(r)
        item["lines"] = [dict(x) for x in conn.execute(
            "SELECT rl.id, rl.shipment_line_id, p.sku, p.name AS product_name, rl.qty, rl.disposition"
            " FROM return_lines rl JOIN shipment_lines sl ON sl.id = rl.shipment_line_id"
            " JOIN sales_order_lines sol ON sol.id = sl.order_line_id"
            " JOIN products p ON p.id = sol.product_id"
            " WHERE rl.return_id = ? ORDER BY rl.id", (r["id"],)).fetchall()]
        returns.append(item)
    detail["returns"] = returns
    detail["totals"] = {
        "shipped": sum(l["qty"] for l in detail["lines"]),
        "returned": sum(l["qty_returned"] for l in detail["lines"]),
        "returnable": sum(l["qty_returnable"] for l in detail["lines"]),
    }
    return detail


def _so_detail(conn, order_id):
    row = conn.execute(
        "SELECT so.*, c.code AS customer_code, c.name AS customer_name,"
        " printf('SO-%04d', so.id) AS order_number"
        " FROM sales_orders so JOIN customers c ON c.id = so.customer_id WHERE so.id = ?",
        (order_id,)).fetchone()
    if row is None:
        raise NotFoundError("Sales order %s was not found." % order_id, code="NOT_FOUND")
    detail = dict(row)
    lines = []
    for r in conn.execute(
            "SELECT sol.*, p.sku, p.name AS product_name, p.unit, p.reorder_point,"
            " (SELECT COALESCE(SUM(a.qty), 0) FROM allocations a WHERE a.order_line_id = sol.id) AS qty_reserved"
            " FROM sales_order_lines sol JOIN products p ON p.id = sol.product_id"
            " WHERE sol.order_id = ? ORDER BY sol.line_no", (order_id,)).fetchall():
        line = dict(r)
        line["qty_remaining"] = line["qty_ordered"] - line["qty_shipped"] - line["qty_canceled"]
        line["qty_backordered"] = (line["qty_remaining"] - line["qty_reserved"]) if detail["status"] == "OPEN" else 0
        lines.append(line)
    detail["lines"] = lines
    detail["totals"] = {
        "ordered": sum(l["qty_ordered"] for l in lines),
        "reserved": sum(l["qty_reserved"] for l in lines),
        "shipped": sum(l["qty_shipped"] for l in lines),
        "canceled": sum(l["qty_canceled"] for l in lines),
        "remaining": sum(l["qty_remaining"] for l in lines),
        "backordered": sum(max(0, l["qty_backordered"]) for l in lines),
        "line_count": len(lines),
    }
    detail["backordered"] = any(l["qty_backordered"] > 0 for l in lines) and detail["status"] == "OPEN"
    detail["overdue"] = bool(detail["status"] == "OPEN" and detail["due_date"]
                             and detail["due_date"] < today_iso() and detail["totals"]["remaining"] > 0)
    detail["allocations"] = [dict(r) for r in conn.execute(
        "SELECT a.id, a.order_line_id, sol.line_no, sol.product_id, p.sku, a.location_id,"
        " l.code AS location_code, a.qty, a.updated_at"
        " FROM allocations a JOIN sales_order_lines sol ON sol.id = a.order_line_id"
        " JOIN products p ON p.id = sol.product_id JOIN locations l ON l.id = a.location_id"
        " WHERE sol.order_id = ? AND a.qty > 0 ORDER BY sol.line_no, l.code COLLATE NOCASE, l.id",
        (order_id,)).fetchall()]
    detail["shipments"] = [_shipment_detail(conn, r["id"]) for r in conn.execute(
        "SELECT id FROM shipments WHERE order_id = ? ORDER BY id", (order_id,)).fetchall()]
    detail["events"] = order_events(conn, "SALES_ORDER", order_id)
    return detail


def list_sales_orders(db_path, status=None, search=None, queue=None):
    statuses = None
    if status:
        statuses = [s.strip().upper() for s in str(status).split(",") if s.strip()]
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT so.*, c.code AS customer_code, c.name AS customer_name,"
            " printf('SO-%04d', so.id) AS order_number,"
            " (SELECT COALESCE(SUM(qty_ordered), 0) FROM sales_order_lines l WHERE l.order_id = so.id) AS ordered,"
            " (SELECT COALESCE(SUM(qty_shipped), 0) FROM sales_order_lines l WHERE l.order_id = so.id) AS shipped,"
            " (SELECT COALESCE(SUM(qty_canceled), 0) FROM sales_order_lines l WHERE l.order_id = so.id) AS canceled,"
            " (SELECT COALESCE(SUM(a.qty), 0) FROM allocations a JOIN sales_order_lines l ON l.id = a.order_line_id WHERE l.order_id = so.id) AS reserved,"
            " (SELECT COUNT(*) FROM sales_order_lines l WHERE l.order_id = so.id) AS line_count"
            " FROM sales_orders so JOIN customers c ON c.id = so.customer_id"
            " ORDER BY so.id DESC").fetchall()
    today = today_iso()
    items = []
    for r in rows:
        item = dict(r)
        item["remaining"] = item["ordered"] - item["shipped"] - item["canceled"]
        item["backordered"] = item["remaining"] - item["reserved"] if item["status"] == "OPEN" else 0
        item["overdue"] = bool(item["status"] == "OPEN" and item["due_date"]
                               and item["due_date"] < today and item["remaining"] > 0)
        if statuses and item["status"] not in statuses:
            continue
        if queue == "shipping" and not (item["status"] == "OPEN" and item["reserved"] > 0):
            continue
        if queue == "backordered" and not (item["status"] == "OPEN" and item["backordered"] > 0):
            continue
        if search:
            needle = str(search).strip().lower()
            hay = " ".join(str(item.get(k) or "") for k in
                           ("order_number", "customer_code", "customer_name", "notes")).lower()
            if needle and needle not in hay:
                continue
        items.append(item)
    return items


def get_sales_order(db_path, order_id):
    with dbm.read_conn(db_path) as conn:
        return _so_detail(conn, order_id)


def _validate_so_input(conn, data):
    require_object(data)
    customer_id = int_field(data.get("customer_id"), "customer_id", minimum=1)
    customer = require_row(conn, "customers", customer_id, "Customer")
    require_active(customer, "Customer")
    due_date = date_field(data, "due_date")
    notes = text_field(data, "notes", max_len=1000, default="")
    raw_lines = data.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise ValidationError("A sales order needs at least one line.", code="LINES_REQUIRED")
    if len(raw_lines) > 200:
        raise ValidationError("A sales order may have at most 200 lines.", code="TOO_MANY_LINES")
    lines = []
    for index, raw in enumerate(raw_lines, start=1):
        if not isinstance(raw, dict):
            raise ValidationError("Line %d must be an object." % index, code="INVALID_LINE")
        product_id = int_field(raw.get("product_id"), "product_id", minimum=1)
        product = require_row(conn, "products", product_id, "Product")
        require_active(product, "Product")
        quantity = qty_field(raw, "quantity", minimum=1)
        lines.append((product_id, quantity))
    return customer_id, due_date, notes, lines


def _insert_so_lines(conn, order_id, lines):
    for line_no, (product_id, quantity) in enumerate(lines, start=1):
        conn.execute(
            "INSERT INTO sales_order_lines(order_id, line_no, product_id, qty_ordered)"
            " VALUES (?, ?, ?, ?)", (order_id, line_no, product_id, quantity))


def _derive_so_status(conn, order_id, now):
    """Recompute order status from line accounting. Canceled dominates once unshipped demand is voided."""
    order = conn.execute("SELECT status, canceled_at FROM sales_orders WHERE id = ?",
                         (order_id,)).fetchone()
    stats = conn.execute(
        "SELECT COUNT(*) AS n,"
        " COALESCE(SUM(CASE WHEN qty_shipped < qty_ordered THEN 1 ELSE 0 END), 0) AS open_lines,"
        " COALESCE(SUM(CASE WHEN qty_canceled > 0 THEN 1 ELSE 0 END), 0) AS canceled_lines,"
        " COALESCE(SUM(CASE WHEN qty_shipped = qty_ordered THEN 1 ELSE 0 END), 0) AS shipped_lines"
        " FROM sales_order_lines WHERE order_id = ?", (order_id,)).fetchone()
    if stats["n"] == 0:
        return order["status"]
    if order["status"] == "CANCELED" or stats["canceled_lines"] > 0:
        new_status = "CANCELED"
    elif stats["open_lines"] == 0:
        new_status = "FULFILLED"
    else:
        new_status = "OPEN"
    if new_status != order["status"]:
        conn.execute("UPDATE sales_orders SET status = ?, updated_at = ? WHERE id = ?",
                     (new_status, now, order_id))
    return new_status


def _post_so(conn, order_id, now):
    order = require_row(conn, "sales_orders", order_id, "Sales order")
    if order["status"] != "DRAFT":
        raise ConflictError("Only draft sales orders can be posted (current status: %s)."
                            % order["status"], code="ORDER_NOT_EDITABLE")
    count = conn.execute("SELECT COUNT(*) AS c FROM sales_order_lines WHERE order_id = ?",
                         (order_id,)).fetchone()["c"]
    if count == 0:
        raise ConflictError("Cannot post a sales order with no lines.", code="LINES_REQUIRED")
    conn.execute("UPDATE sales_orders SET status = 'OPEN', updated_at = ? WHERE id = ?",
                 (now, order_id))
    add_event(conn, "SALES_ORDER", order_id, "POSTED",
              "Posted with %d line(s); ready for allocation." % count, now)


def create_sales_order(db_path, data):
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
                req_hash, stored = idem_lookup(conn, "so_create", key, payload)
                if stored is not None:
                    return replayed(stored)
            customer_id, due_date, notes, lines = _validate_so_input(conn, data)
            cur = conn.execute(
                "INSERT INTO sales_orders(customer_id, status, due_date, notes, created_at, updated_at)"
                " VALUES (?, 'DRAFT', ?, ?, ?, ?)", (customer_id, due_date, notes, now, now))
            order_id = cur.lastrowid
            _insert_so_lines(conn, order_id, lines)
            add_event(conn, "SALES_ORDER", order_id, "CREATED",
                      "Draft created with %d line(s)." % len(lines), now)
            if post_now:
                _post_so(conn, order_id, now)
            response = _so_detail(conn, order_id)
            if key:
                idem_store(conn, "so_create", key, req_hash, response)
            return response
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def update_sales_order(db_path, order_id, data):
    now = dbm.utcnow()
    try:
        with dbm.write_tx(db_path) as conn:
            order = require_row(conn, "sales_orders", order_id, "Sales order")
            if order["status"] != "DRAFT":
                raise ConflictError(
                    "Only draft sales orders can be edited; %s is %s. Posted history is immutable."
                    % (doc_number("SO", order_id), order["status"]), code="ORDER_NOT_EDITABLE")
            customer_id, due_date, notes, lines = _validate_so_input(conn, data)
            conn.execute(
                "UPDATE sales_orders SET customer_id = ?, due_date = ?, notes = ?, updated_at = ?"
                " WHERE id = ?", (customer_id, due_date, notes, now, order_id))
            conn.execute("DELETE FROM sales_order_lines WHERE order_id = ?", (order_id,))
            _insert_so_lines(conn, order_id, lines)
            add_event(conn, "SALES_ORDER", order_id, "EDITED",
                      "Draft updated (%d line(s))." % len(lines), now)
            return _so_detail(conn, order_id)
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def post_sales_order(db_path, order_id):
    try:
        with dbm.write_tx(db_path) as conn:
            _post_so(conn, order_id, dbm.utcnow())
            return _so_detail(conn, order_id)
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def _allocation_requests(order_id, order_number, lines, data):
    by_id = {l["id"]: l for l in lines}
    requests = []
    if "lines" in data and data.get("lines") is not None:
        raw_lines = data.get("lines")
        if not isinstance(raw_lines, list) or not raw_lines:
            raise ValidationError("lines must be a non-empty array when supplied.", code="LINES_REQUIRED")
        seen = set()
        for index, raw in enumerate(raw_lines, start=1):
            if not isinstance(raw, dict):
                raise ValidationError("Allocation line %d must be an object." % index, code="INVALID_LINE")
            line_id = int_field(raw.get("order_line_id"), "order_line_id", minimum=1)
            if line_id not in by_id:
                raise ValidationError("Sales order line %s does not belong to %s." % (line_id, order_number),
                                      code="INVALID_LINE")
            if line_id in seen:
                raise ValidationError("Sales order line %s appears more than once." % line_id, code="DUPLICATE_LINE")
            seen.add(line_id)
            line = by_id[line_id]
            unalloc = line["qty_ordered"] - line["qty_shipped"] - line["qty_canceled"] - line["qty_reserved"]
            if raw.get("quantity") is None:
                target = unalloc
            else:
                target = qty_field(raw, "quantity", minimum=1)
                if target > unalloc:
                    raise ConflictError(
                        "Cannot allocate %d of %s line %d: only %d unallocated demand remains."
                        % (target, order_number, line["line_no"], unalloc),
                        code="EXCEEDS_DEMAND",
                        details={"order_line_id": line_id, "unallocated": unalloc, "requested": target})
            requests.append((line, target))
    else:
        for line in lines:
            unalloc = line["qty_ordered"] - line["qty_shipped"] - line["qty_canceled"] - line["qty_reserved"]
            requests.append((line, unalloc))
    if sum(target for _, target in requests) <= 0:
        raise ConflictError("No unallocated demand remains on %s." % order_number, code="NOTHING_TO_ALLOCATE")
    return requests


def allocate_sales_order(db_path, order_id, data):
    require_object(data)
    key = idempotency_key(data)
    payload = request_payload(data, order_id=order_id)
    try:
        with dbm.write_tx(db_path) as conn:
            req_hash, stored = idem_lookup(conn, "so_allocate", key, payload)
            if stored is not None:
                return replayed(stored)
            now = dbm.utcnow()
            order = require_row(conn, "sales_orders", order_id, "Sales order")
            order_number = doc_number("SO", order_id)
            if order["status"] != "OPEN":
                raise ConflictError(
                    "Sales order %s is %s; only OPEN orders can be allocated." % (order_number, order["status"]),
                    code="ORDER_NOT_ALLOCATABLE")
            lines = [dict(r) for r in conn.execute(
                "SELECT sol.*, p.sku, p.name AS product_name, p.unit,"
                " (SELECT COALESCE(SUM(a.qty), 0) FROM allocations a WHERE a.order_line_id = sol.id) AS qty_reserved"
                " FROM sales_order_lines sol JOIN products p ON p.id = sol.product_id"
                " WHERE sol.order_id = ? ORDER BY sol.line_no", (order_id,)).fetchall()]
            requests = _allocation_requests(order_id, order_number, lines, data)
            allocations_out = []
            for line, target in requests:
                remaining_target = target
                if remaining_target <= 0:
                    continue
                bins = conn.execute(
                    "SELECT s.product_id, s.location_id, l.code AS location_code, s.on_hand, s.reserved"
                    " FROM stock s JOIN locations l ON l.id = s.location_id"
                    " WHERE s.product_id = ? AND l.active = 1 ORDER BY l.code COLLATE NOCASE, l.id",
                    (line["product_id"],)).fetchall()
                for b in bins:
                    if remaining_target <= 0:
                        break
                    available = b["on_hand"] - b["reserved"]
                    take = min(available, remaining_target)
                    if take <= 0:
                        continue
                    conn.execute(
                        "UPDATE stock SET reserved = reserved + ?, updated_at = ?"
                        " WHERE product_id = ? AND location_id = ?",
                        (take, now, b["product_id"], b["location_id"]))
                    conn.execute(
                        "INSERT INTO allocations(order_line_id, location_id, qty, updated_at) VALUES (?, ?, ?, ?)"
                        " ON CONFLICT(order_line_id, location_id) DO UPDATE SET"
                        " qty = qty + excluded.qty, updated_at = excluded.updated_at",
                        (line["id"], b["location_id"], take, now))
                    add_allocation_event(conn, now, line["id"], b["location_id"], take, "ALLOCATE",
                                         "SALES_ORDER", order_id)
                    allocations_out.append({
                        "order_line_id": line["id"], "line_no": line["line_no"], "sku": line["sku"],
                        "location_id": b["location_id"], "location_code": b["location_code"], "qty": take})
                    remaining_target -= take
            allocated_total = sum(a["qty"] for a in allocations_out)
            if allocated_total > 0:
                parts = ["%d × %s @ %s" % (a["qty"], a["sku"], a["location_code"]) for a in allocations_out]
                add_event(conn, "SALES_ORDER", order_id, "ALLOCATED",
                          "Reserved %d unit(s): %s" % (allocated_total, "; ".join(parts)), now)
            detail = _so_detail(conn, order_id)
            response = {
                "order": detail, "allocations": allocations_out,
                "allocated_total": allocated_total,
                "backordered_total": detail["totals"]["backordered"], "replayed": False,
            }
            idem_store(conn, "so_allocate", key, req_hash, response)
            return response
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def _shipment_targets(order_number, lines, data):
    by_id = {l["id"]: l for l in lines}
    targets = []
    if "lines" in data and data.get("lines") is not None:
        raw_lines = data.get("lines")
        if not isinstance(raw_lines, list) or not raw_lines:
            raise ValidationError("lines must be a non-empty array when supplied.", code="LINES_REQUIRED")
        seen = set()
        for index, raw in enumerate(raw_lines, start=1):
            if not isinstance(raw, dict):
                raise ValidationError("Shipment line %d must be an object." % index, code="INVALID_LINE")
            line_id = int_field(raw.get("order_line_id"), "order_line_id", minimum=1)
            if line_id not in by_id:
                raise ValidationError("Sales order line %s does not belong to %s." % (line_id, order_number),
                                      code="INVALID_LINE")
            if line_id in seen:
                raise ValidationError("Sales order line %s appears more than once." % line_id, code="DUPLICATE_LINE")
            seen.add(line_id)
            line = by_id[line_id]
            qty = qty_field(raw, "quantity", minimum=1)
            if qty > line["qty_reserved"]:
                raise ConflictError(
                    "Cannot ship %d of %s line %d: only %d unit(s) are reserved."
                    % (qty, order_number, line["line_no"], line["qty_reserved"]),
                    code="INSUFFICIENT_RESERVED",
                    details={"order_line_id": line_id, "reserved": line["qty_reserved"], "requested": qty})
            targets.append((line, qty))
    else:
        for line in lines:
            if line["qty_reserved"] > 0:
                targets.append((line, line["qty_reserved"]))
        if not targets:
            raise ConflictError("No reserved units are available to ship on %s." % order_number,
                                code="NOTHING_TO_SHIP")
    return targets


def ship_sales_order(db_path, order_id, data):
    require_object(data)
    key = idempotency_key(data)
    payload = request_payload(data, order_id=order_id)
    try:
        with dbm.write_tx(db_path) as conn:
            req_hash, stored = idem_lookup(conn, "so_ship", key, payload)
            if stored is not None:
                return replayed(stored)
            now = dbm.utcnow()
            order = require_row(conn, "sales_orders", order_id, "Sales order")
            order_number = doc_number("SO", order_id)
            if order["status"] != "OPEN":
                raise ConflictError(
                    "Sales order %s is %s; only OPEN orders can ship reserved stock."
                    % (order_number, order["status"]), code="ORDER_NOT_SHIPPABLE")
            lines = [dict(r) for r in conn.execute(
                "SELECT sol.*, p.sku,"
                " (SELECT COALESCE(SUM(a.qty), 0) FROM allocations a WHERE a.order_line_id = sol.id) AS qty_reserved"
                " FROM sales_order_lines sol JOIN products p ON p.id = sol.product_id"
                " WHERE sol.order_id = ? ORDER BY sol.line_no", (order_id,)).fetchall()]
            targets = _shipment_targets(order_number, lines, data)
            note = text_field(data, "note", max_len=500, default="")
            cur = conn.execute(
                "INSERT INTO shipments(order_id, idempotency_key, note, created_at) VALUES (?, ?, ?, ?)",
                (order_id, key, note, now))
            shipment_id = cur.lastrowid
            shipment_no = doc_number("SHP", shipment_id)
            shipped_out = []
            for line, target in targets:
                remaining_target = target
                allocs = conn.execute(
                    "SELECT a.id, a.location_id, a.qty, l.code AS location_code"
                    " FROM allocations a JOIN locations l ON l.id = a.location_id"
                    " WHERE a.order_line_id = ? AND a.qty > 0 ORDER BY l.code COLLATE NOCASE, l.id",
                    (line["id"],)).fetchall()
                for a in allocs:
                    if remaining_target <= 0:
                        break
                    take = min(a["qty"], remaining_target)
                    conn.execute("UPDATE allocations SET qty = qty - ?, updated_at = ? WHERE id = ?",
                                 (take, now, a["id"]))
                    cur2 = conn.execute(
                        "UPDATE stock SET on_hand = on_hand - ?, reserved = reserved - ?, updated_at = ?"
                        " WHERE product_id = ? AND location_id = ?",
                        (take, take, now, line["product_id"], a["location_id"]))
                    if cur2.rowcount != 1:
                        raise ConflictError("Stock record missing for shipping reservation.", code="STOCK_MISSING")
                    conn.execute("UPDATE sales_order_lines SET qty_shipped = qty_shipped + ? WHERE id = ?",
                                 (take, line["id"]))
                    conn.execute(
                        "INSERT INTO shipment_lines(shipment_id, order_line_id, location_id, qty)"
                        " VALUES (?, ?, ?, ?)", (shipment_id, line["id"], a["location_id"], take))
                    add_movement(conn, now, line["product_id"], a["location_id"], "SHIPMENT", -take,
                                 "SHIPMENT", shipment_id,
                                 "Shipment %s for %s line %d%s" % (shipment_no, order_number, line["line_no"],
                                                                   (" — " + note) if note else ""))
                    add_allocation_event(conn, now, line["id"], a["location_id"], -take, "SHIP",
                                         "SHIPMENT", shipment_id)
                    shipped_out.append({"order_line_id": line["id"], "line_no": line["line_no"], "sku": line["sku"],
                                        "location_id": a["location_id"], "location_code": a["location_code"],
                                        "qty": take})
                    remaining_target -= take
                if remaining_target != 0:
                    raise ConflictError(
                        "Reservation records do not cover %d requested unit(s) of %s line %d; shipment rejected."
                        % (target, order_number, line["line_no"]), code="ALLOCATION_MISMATCH")
            parts = ["%d × %s @ %s" % (s["qty"], s["sku"], s["location_code"]) for s in shipped_out]
            add_event(conn, "SALES_ORDER", order_id, "SHIPPED",
                      "Shipment %s: %s" % (shipment_no, "; ".join(parts)), now)
            _derive_so_status(conn, order_id, now)
            response = {"shipment": _shipment_detail(conn, shipment_id),
                        "order": _so_detail(conn, order_id), "replayed": False}
            idem_store(conn, "so_ship", key, req_hash, response)
            return response
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def cancel_sales_order(db_path, order_id, data):
    require_object(data)
    key = idempotency_key(data)
    payload = request_payload(data, order_id=order_id)
    try:
        with dbm.write_tx(db_path) as conn:
            req_hash, stored = idem_lookup(conn, "so_cancel", key, payload)
            if stored is not None:
                return replayed(stored)
            now = dbm.utcnow()
            order = require_row(conn, "sales_orders", order_id, "Sales order")
            order_number = doc_number("SO", order_id)
            if order["status"] == "CANCELED":
                raise ConflictError("Sales order %s is already canceled." % order_number,
                                    code="ORDER_ALREADY_CANCELED")
            if order["status"] == "DRAFT":
                raise ConflictError("Draft order %s has no posted demand to cancel; edit or post it instead."
                                    % order_number, code="ORDER_NOT_CANCELABLE")
            if order["status"] == "FULFILLED":
                raise ConflictError("Sales order %s is fully shipped; there is no unshipped balance to cancel."
                                    % order_number, code="NOTHING_TO_CANCEL")
            reason = text_field(data, "reason", max_len=500, default="")
            lines = conn.execute(
                "SELECT id, qty_ordered, qty_shipped FROM sales_order_lines WHERE order_id = ? ORDER BY line_no",
                (order_id,)).fetchall()
            released_total = 0
            canceled_units = 0
            for line in lines:
                allocs = conn.execute(
                    "SELECT a.id, a.location_id, a.qty FROM allocations a"
                    " WHERE a.order_line_id = ? AND a.qty > 0", (line["id"],)).fetchall()
                for a in allocs:
                    conn.execute("UPDATE allocations SET qty = 0, updated_at = ? WHERE id = ?", (now, a["id"]))
                    conn.execute(
                        "UPDATE stock SET reserved = reserved - ?, updated_at = ?"
                        " WHERE product_id = (SELECT product_id FROM sales_order_lines WHERE id = ?)"
                        "   AND location_id = ?", (a["qty"], now, line["id"], a["location_id"]))
                    add_allocation_event(conn, now, line["id"], a["location_id"], -a["qty"], "RELEASE",
                                         "SALES_ORDER", order_id)
                    released_total += a["qty"]
                balance = line["qty_ordered"] - line["qty_shipped"]
                canceled_units += balance
                conn.execute("UPDATE sales_order_lines SET qty_canceled = ? WHERE id = ?", (balance, line["id"]))
            conn.execute(
                "UPDATE sales_orders SET status = 'CANCELED', canceled_at = ?, cancel_reason = ?,"
                " updated_at = ? WHERE id = ?", (now, reason, now, order_id))
            add_event(conn, "SALES_ORDER", order_id, "CANCELED",
                      "Canceled %d unshipped unit(s); released %d reserved unit(s). Completed shipments are unchanged.%s"
                      % (canceled_units, released_total, (" Reason: " + reason) if reason else ""), now)
            response = {"order": _so_detail(conn, order_id), "canceled_units": canceled_units,
                        "released_reserved": released_total, "replayed": False}
            idem_store(conn, "so_cancel", key, req_hash, response)
            return response
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc
