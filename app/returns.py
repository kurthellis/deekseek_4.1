"""Returns against original shipment lines, plus shipment read models."""

import sqlite3

from . import db as dbm
from .common import (add_event, add_movement, doc_number, ensure_stock, handle_integrity_error,
                     idem_lookup, idem_store, idempotency_key, int_field, qty_field, replayed,
                     request_payload, require_active, require_object, require_row, text_field)
from .errors import ConflictError, ValidationError
from .sales import _shipment_detail, _so_detail

RESTOCK_POLICY = ("Accepted returns are restocked as available inventory at the selected bin. "
                  "Demand is NOT reopened: the originating order remains fulfilled/canceled for its demand. "
                  "Only one disposition, RESTOCK, is supported; damaged/scrap handling is out of scope.")


def _return_detail(conn, return_id, order_id=None):
    r = conn.execute(
        "SELECT r.*, printf('RET-%04d', r.id) AS return_no, sh.order_id,"
        " printf('SHP-%04d', sh.id) AS shipment_no, printf('SO-%04d', sh.order_id) AS order_number,"
        " c.name AS customer_name, l.code AS location_code"
        " FROM returns r JOIN shipments sh ON sh.id = r.shipment_id"
        " JOIN sales_orders so ON so.id = sh.order_id JOIN customers c ON c.id = so.customer_id"
        " JOIN locations l ON l.id = r.location_id WHERE r.id = ?", (return_id,)).fetchone()
    if r is None:
        from .errors import NotFoundError
        raise NotFoundError("Return %s was not found." % return_id, code="NOT_FOUND")
    item = dict(r)
    item["lines"] = [dict(x) for x in conn.execute(
        "SELECT rl.id, rl.shipment_line_id, sl.order_line_id, sol.line_no, p.sku, p.name AS product_name,"
        " p.unit, rl.qty, rl.disposition"
        " FROM return_lines rl JOIN shipment_lines sl ON sl.id = rl.shipment_line_id"
        " JOIN sales_order_lines sol ON sol.id = sl.order_line_id"
        " JOIN products p ON p.id = sol.product_id WHERE rl.return_id = ? ORDER BY rl.id",
        (return_id,)).fetchall()]
    item["total_qty"] = sum(l["qty"] for l in item["lines"])
    item["policy"] = RESTOCK_POLICY
    return item


def list_returns(db_path):
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT r.id, printf('RET-%04d', r.id) AS return_no, r.note, r.created_at,"
            " r.shipment_id, printf('SHP-%04d', r.shipment_id) AS shipment_no,"
            " sh.order_id, printf('SO-%04d', sh.order_id) AS order_number, c.name AS customer_name,"
            " l.code AS location_code,"
            " (SELECT COALESCE(SUM(qty), 0) FROM return_lines rl WHERE rl.return_id = r.id) AS total_qty"
            " FROM returns r JOIN shipments sh ON sh.id = r.shipment_id"
            " JOIN sales_orders so ON so.id = sh.order_id JOIN customers c ON c.id = so.customer_id"
            " JOIN locations l ON l.id = r.location_id ORDER BY r.id DESC").fetchall()
    return [dict(r) for r in rows]


def list_shipments(db_path, order_id=None, returnable_only=False):
    with dbm.read_conn(db_path) as conn:
        if order_id is not None:
            rows = conn.execute("SELECT id FROM shipments WHERE order_id = ? ORDER BY id DESC",
                                (order_id,)).fetchall()
        else:
            rows = conn.execute("SELECT id FROM shipments ORDER BY id DESC").fetchall()
        items = [_shipment_detail(conn, r["id"]) for r in rows]
    if returnable_only:
        items = [s for s in items if s["totals"]["returnable"] > 0]
    return items


def get_shipment(db_path, shipment_id):
    with dbm.read_conn(db_path) as conn:
        return _shipment_detail(conn, shipment_id)


def create_return(db_path, data):
    require_object(data)
    key = idempotency_key(data)
    payload = request_payload(data)
    try:
        with dbm.write_tx(db_path) as conn:
            req_hash, stored = idem_lookup(conn, "return", key, payload)
            if stored is not None:
                return replayed(stored)
            now = dbm.utcnow()
            shipment_id = int_field(data.get("shipment_id"), "shipment_id", minimum=1)
            location_id = int_field(data.get("location_id"), "location_id", minimum=1)
            shipment = require_row(conn, "shipments", shipment_id, "Shipment")
            shipment_no = doc_number("SHP", shipment_id)
            location = require_row(conn, "locations", location_id, "Location")
            require_active(location, "Location")
            note = text_field(data, "note", max_len=500, default="")
            raw_lines = data.get("lines")
            if not isinstance(raw_lines, list) or not raw_lines:
                raise ValidationError("A return needs at least one line.", code="LINES_REQUIRED")
            if len(raw_lines) > 200:
                raise ValidationError("A return may have at most 200 lines.", code="TOO_MANY_LINES")
            returned_rows = conn.execute(
                "SELECT rl.shipment_line_id, COALESCE(SUM(rl.qty), 0) AS qty FROM return_lines rl"
                " JOIN shipment_lines sl ON sl.id = rl.shipment_line_id"
                " WHERE sl.shipment_id = ? GROUP BY rl.shipment_line_id", (shipment_id,)).fetchall()
            already_returned = {r["shipment_line_id"]: r["qty"] for r in returned_rows}
            sl_cache = {}
            plan = []
            seen = set()
            for index, raw in enumerate(raw_lines, start=1):
                if not isinstance(raw, dict):
                    raise ValidationError("Return line %d must be an object." % index, code="INVALID_LINE")
                sl_id = int_field(raw.get("shipment_line_id"), "shipment_line_id", minimum=1)
                if sl_id in seen:
                    raise ValidationError("Shipment line %s appears more than once." % sl_id,
                                          code="DUPLICATE_LINE")
                seen.add(sl_id)
                if sl_id not in sl_cache:
                    sl = conn.execute(
                        "SELECT sl.*, sol.product_id, sol.line_no, p.sku, p.name AS product_name, p.unit"
                        " FROM shipment_lines sl JOIN sales_order_lines sol ON sol.id = sl.order_line_id"
                        " JOIN products p ON p.id = sol.product_id WHERE sl.id = ? AND sl.shipment_id = ?",
                        (sl_id, shipment_id)).fetchone()
                    if sl is None:
                        raise ValidationError("Shipment line %s does not belong to %s." % (sl_id, shipment_no),
                                              code="INVALID_LINE")
                    sl_cache[sl_id] = sl
                qty = qty_field(raw, "quantity", minimum=1)
                sl = sl_cache[sl_id]
                returnable = sl["qty"] - already_returned.get(sl_id, 0)
                if qty > returnable:
                    raise ConflictError(
                        "Cannot return %d of %s (%s line %d): only %d returnable unit(s) remain. "
                        "Excess and duplicate returns are rejected."
                        % (qty, sl["sku"], shipment_no, sl["line_no"], returnable),
                        code="EXCESSIVE_RETURN",
                        details={"shipment_line_id": sl_id, "returnable": returnable, "requested": qty})
                plan.append((sl, qty))
            cur = conn.execute(
                "INSERT INTO returns(shipment_id, location_id, idempotency_key, note, created_at)"
                " VALUES (?, ?, ?, ?, ?)", (shipment_id, location_id, key, note, now))
            return_id = cur.lastrowid
            return_no = doc_number("RET", return_id)
            order_number = doc_number("SO", shipment["order_id"])
            parts = []
            for sl, qty in plan:
                conn.execute(
                    "INSERT INTO return_lines(return_id, shipment_line_id, qty, disposition)"
                    " VALUES (?, ?, ?, 'RESTOCK')", (return_id, sl["id"], qty))
                ensure_stock(conn, sl["product_id"], location_id, now)
                conn.execute(
                    "UPDATE stock SET on_hand = on_hand + ?, updated_at = ?"
                    " WHERE product_id = ? AND location_id = ?", (qty, now, sl["product_id"], location_id))
                add_movement(conn, now, sl["product_id"], location_id, "RETURN", qty, "RETURN", return_id,
                             "Return %s for %s line %d restocked%s"
                             % (return_no, shipment_no, sl["line_no"], (" — " + note) if note else ""))
                parts.append("%d × %s → %s" % (qty, sl["sku"], location["code"]))
            add_event(conn, "SALES_ORDER", shipment["order_id"], "RETURNED",
                      "Return %s against %s: %s. Restocked as available; demand not reopened."
                      % (return_no, shipment_no, "; ".join(parts)), now)
            response = {"return": _return_detail(conn, return_id), "shipment": _shipment_detail(conn, shipment_id),
                        "order": _so_detail(conn, shipment["order_id"]), "replayed": False}
            idem_store(conn, "return", key, req_hash, response)
            return response
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc
