"""Immutable stock-movement ledger queries and CSV exports."""

import csv
import io

from . import db as dbm
from .common import int_field
from .errors import ValidationError

_MOVEMENT_SELECT = (
    "SELECT m.id, m.created_at, m.movement_type, m.qty_delta, m.ref_type, m.ref_id, m.note,"
    " m.product_id, p.sku, p.name AS product_name, p.unit, m.location_id, l.code AS location_code"
    " FROM stock_movements m JOIN products p ON p.id = m.product_id"
    " JOIN locations l ON l.id = m.location_id")


def _as_int(value, field):
    try:
        return int(value)
    except ValueError:
        raise ValidationError("Filter '%s' must be an integer." % field, code="INVALID_FILTER")


def _in_clause(values):
    return ",".join("?" for _ in values)


def _annotate(conn, rows):
    """Attach a human-readable reference label to movement dicts (batched lookups)."""
    rows = [dict(r) for r in rows]
    by_type = {}
    for row in rows:
        if row["ref_id"] is not None:
            by_type.setdefault(row["ref_type"], set()).add(row["ref_id"])
    labels = {}
    if "PURCHASE_RECEIPT" in by_type:
        ids = sorted(by_type["PURCHASE_RECEIPT"])
        for r in conn.execute(
                "SELECT id, printf('RCP-%%04d', id), printf('PO-%%04d', po_id) FROM purchase_receipts"
                " WHERE id IN (%s)" % _in_clause(ids), ids):
            labels[("PURCHASE_RECEIPT", r[0])] = "%s · %s" % (r[1], r[2])
    if "SHIPMENT" in by_type:
        ids = sorted(by_type["SHIPMENT"])
        for r in conn.execute(
                "SELECT id, printf('SHP-%%04d', id), printf('SO-%%04d', order_id) FROM shipments"
                " WHERE id IN (%s)" % _in_clause(ids), ids):
            labels[("SHIPMENT", r[0])] = "%s · %s" % (r[1], r[2])
    if "STOCK_TRANSFER" in by_type:
        ids = sorted(by_type["STOCK_TRANSFER"])
        for r in conn.execute(
                "SELECT id, printf('TRF-%%04d', id) FROM stock_transfers WHERE id IN (%s)" % _in_clause(ids), ids):
            labels[("STOCK_TRANSFER", r[0])] = r[1]
    if "RETURN" in by_type:
        ids = sorted(by_type["RETURN"])
        for r in conn.execute(
                "SELECT r.id, printf('RET-%%04d', r.id), printf('SHP-%%04d', r.shipment_id) FROM returns r"
                " WHERE r.id IN (%s)" % _in_clause(ids), ids):
            labels[("RETURN", r[0])] = "%s · %s" % (r[1], r[2])
    if "STOCK_ADJUSTMENT" in by_type:
        ids = sorted(by_type["STOCK_ADJUSTMENT"])
        for r in conn.execute(
                "SELECT id, printf('ADJ-%%04d', id) FROM stock_adjustments WHERE id IN (%s)" % _in_clause(ids), ids):
            labels[("STOCK_ADJUSTMENT", r[0])] = r[1]
    for row in rows:
        if row["ref_type"] == "OPENING":
            row["reference"] = "Opening balance"
        else:
            row["reference"] = labels.get((row["ref_type"], row["ref_id"]), row["ref_type"])
    return rows


def list_movements(db_path, product_id=None, location_id=None, movement_type=None,
                   limit=300, offset=0):
    limit = max(1, min(int(limit), 100000))
    offset = max(0, int(offset))
    where, params = [], []
    if product_id not in (None, ""):
        where.append("m.product_id = ?")
        params.append(int_field(_as_int(product_id, "product_id"), "product_id", minimum=1))
    if location_id not in (None, ""):
        where.append("m.location_id = ?")
        params.append(int_field(_as_int(location_id, "location_id"), "location_id", minimum=1))
    if movement_type:
        mt = str(movement_type).strip().upper()
        if mt not in ("OPENING", "RECEIPT", "SHIPMENT", "TRANSFER_OUT", "TRANSFER_IN", "RETURN", "ADJUSTMENT"):
            raise ValidationError("Unknown movement_type filter.", code="INVALID_FILTER")
        where.append("m.movement_type = ?")
        params.append(mt)
    sql = _MOVEMENT_SELECT + ((" WHERE " + " AND ".join(where)) if where else "") + \
        " ORDER BY m.id DESC LIMIT ? OFFSET ?"
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(sql, params + [limit, offset]).fetchall()
        return _annotate(conn, rows)


def _stock_rows(db_path):
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT p.sku, p.name AS product_name, p.unit, l.code AS location_code,"
            " s.on_hand, s.reserved, s.on_hand - s.reserved AS available, p.reorder_point,"
            " CASE WHEN p.reorder_point > 0 AND s.on_hand <= p.reorder_point THEN 1 ELSE 0 END AS below_reorder"
            " FROM stock s JOIN products p ON p.id = s.product_id JOIN locations l ON l.id = s.location_id"
            " ORDER BY p.sku COLLATE NOCASE, l.code COLLATE NOCASE").fetchall()
    return [dict(r) for r in rows]


def _csv_safe(value):
    """Stop spreadsheet programs evaluating user-entered text as a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _csv_text(header, rows):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([_csv_safe(v) for v in row])
    return buf.getvalue()


def export_stock_csv(db_path):
    rows = _stock_rows(db_path)
    return _csv_text(
        ["SKU", "Product", "Unit", "Location", "On Hand", "Reserved", "Available", "Reorder Point", "Below Reorder Point"],
        [[r["sku"], r["product_name"], r["unit"], r["location_code"], r["on_hand"], r["reserved"],
          r["available"], r["reorder_point"], "yes" if r["below_reorder"] else "no"] for r in rows])


def export_movements_csv(db_path):
    where_sql = ""
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(_MOVEMENT_SELECT + " ORDER BY m.id ASC").fetchall()
        annotated = _annotate(conn, rows)
    return _csv_text(
        ["Movement ID", "Timestamp (UTC)", "Type", "SKU", "Product", "Location", "Qty Delta", "Reference", "Note"],
        [[m["id"], m["created_at"], m["movement_type"], m["sku"], m["product_name"], m["location_code"],
          m["qty_delta"], m["reference"], m["note"]] for m in annotated])
