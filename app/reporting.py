"""Read-only reconciliation, manager dashboard summary and deliberate demo reset."""

import os
import sqlite3

from . import db as dbm
from .common import utcnow
from .errors import ValidationError
from .fixture import FIXTURE_VERSION, seed_fixture, wipe_all

RESET_PHRASE = "RESET DEMO"


def dashboard_summary(db_path):
    from . import catalog, ledger, purchasing, sales
    products = catalog.list_products(db_path)
    locations = catalog.list_locations(db_path)
    low_stock = [p for p in products if p["low_stock"]]
    pos = purchasing.list_purchase_orders(db_path)
    receiving = [p for p in pos if p["status"] in ("OPEN", "PARTIALLY_RECEIVED") and p["outstanding"] > 0]
    orders = sales.list_sales_orders(db_path)
    open_orders = [o for o in orders if o["status"] == "OPEN"]
    backordered = [o for o in open_orders if o["backordered"] > 0]
    shipping = [o for o in open_orders if o["reserved"] > 0]
    overdue_orders = [o for o in open_orders if o["overdue"]]
    overdue_pos = [p for p in receiving if p["overdue"]]
    recon = reconcile(db_path)
    with dbm.read_conn(db_path) as conn:
        stock_totals = conn.execute(
            "SELECT COALESCE(SUM(on_hand), 0) AS on_hand, COALESCE(SUM(reserved), 0) AS reserved FROM stock"
        ).fetchone()
    on_hand, reserved = stock_totals["on_hand"], stock_totals["reserved"]
    return {
        "generated_at": utcnow(),
        "inventory": {
            "products": len(products), "locations": len(locations),
            "on_hand": on_hand, "reserved": reserved, "available": on_hand - reserved,
        },
        "low_stock": low_stock,
        "low_stock_count": len(low_stock),
        "backordered_orders": [
            {"id": o["id"], "order_number": o["order_number"], "customer_name": o["customer_name"],
             "status": o["status"], "ordered": o["ordered"], "reserved": o["reserved"],
             "remaining": o["remaining"], "backordered": o["backordered"], "due_date": o["due_date"],
             "overdue": o["overdue"]} for o in backordered],
        "backordered_units": sum(o["backordered"] for o in backordered),
        "shipping_queue": [
            {"id": o["id"], "order_number": o["order_number"], "customer_name": o["customer_name"],
             "reserved": o["reserved"], "remaining": o["remaining"], "due_date": o["due_date"],
             "overdue": o["overdue"]} for o in shipping],
        "receiving_queue": [
            {"id": p["id"], "po_number": p["po_number"], "supplier_name": p["supplier_name"],
             "expected_date": p["expected_date"], "ordered": p["ordered"], "received": p["received"],
             "outstanding": p["outstanding"], "overdue": p["overdue"], "status": p["status"]}
            for p in receiving],
        "overdue_orders": [
            {"id": o["id"], "order_number": o["order_number"], "customer_name": o["customer_name"],
             "due_date": o["due_date"], "remaining": o["remaining"], "backordered": o["backordered"]}
            for o in overdue_orders],
        "overdue_pos": [
            {"id": p["id"], "po_number": p["po_number"], "supplier_name": p["supplier_name"],
             "expected_date": p["expected_date"], "outstanding": p["outstanding"]}
            for p in overdue_pos],
        "reconciliation": {"ok": recon["ok"], "issue_count": recon["issue_count"],
                           "checked_at": recon["checked_at"]},
        "recent_movements": ledger.list_movements(db_path, limit=10),
        "counts": {
            "open_purchase_orders": len(receiving),
            "draft_purchase_orders": len([p for p in pos if p["status"] == "DRAFT"]),
            "open_sales_orders": len(open_orders),
            "draft_sales_orders": len([o for o in orders if o["status"] == "DRAFT"]),
            "backordered_orders": len(backordered),
        },
    }


_ALLOCATION_LOG_SQL = """
SELECT order_line_id, location_id, SUM(held) AS held, SUM(logged) AS logged FROM (
  SELECT order_line_id, location_id, qty AS held, 0 AS logged FROM allocations
  UNION ALL SELECT order_line_id, location_id, 0, qty_delta FROM allocation_events
) GROUP BY order_line_id, location_id HAVING SUM(held) <> SUM(logged)
"""

# Every posted document must be matched, quantity for quantity, by stock movements.
_DOCUMENT_SQL = """
SELECT ref_type, ref_id, product_id, location_id, SUM(documented) AS documented, SUM(moved) AS moved FROM (
  SELECT 'PURCHASE_RECEIPT' AS ref_type, rl.receipt_id AS ref_id, pol.product_id AS product_id,
         rl.location_id AS location_id, rl.qty AS documented, 0 AS moved
    FROM purchase_receipt_lines rl JOIN purchase_order_lines pol ON pol.id = rl.po_line_id
  UNION ALL SELECT 'SHIPMENT', sl.shipment_id, sol.product_id, sl.location_id, -sl.qty, 0
    FROM shipment_lines sl JOIN sales_order_lines sol ON sol.id = sl.order_line_id
  UNION ALL SELECT 'RETURN', r.id, sol.product_id, r.location_id, rl.qty, 0
    FROM return_lines rl JOIN returns r ON r.id = rl.return_id
    JOIN shipment_lines sl ON sl.id = rl.shipment_line_id
    JOIN sales_order_lines sol ON sol.id = sl.order_line_id
  UNION ALL SELECT 'STOCK_TRANSFER', id, product_id, from_location_id, -qty, 0 FROM stock_transfers
  UNION ALL SELECT 'STOCK_TRANSFER', id, product_id, to_location_id, qty, 0 FROM stock_transfers
  UNION ALL SELECT 'STOCK_ADJUSTMENT', id, product_id, location_id, qty_delta, 0 FROM stock_adjustments
  UNION ALL SELECT ref_type, ref_id, product_id, location_id, 0, qty_delta
    FROM stock_movements WHERE ref_type <> 'OPENING'
) GROUP BY ref_type, ref_id, product_id, location_id HAVING SUM(documented) <> SUM(moved)
"""


def reconcile(db_path):
    """Compare projection tables with authoritative ledgers without repairing anything."""
    issues = []
    checks = []
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT s.product_id, p.sku, p.name AS product_name, s.location_id, l.code AS location_code,"
            " s.on_hand, s.reserved,"
            " COALESCE((SELECT SUM(m.qty_delta) FROM stock_movements m"
            "   WHERE m.product_id = s.product_id AND m.location_id = s.location_id), 0) AS ledger_on_hand,"
            " COALESCE((SELECT SUM(a.qty_delta) FROM allocation_events a"
            "   JOIN sales_order_lines sol ON sol.id = a.order_line_id"
            "   WHERE sol.product_id = s.product_id AND a.location_id = s.location_id), 0) AS ledger_reserved"
            " FROM stock s JOIN products p ON p.id = s.product_id JOIN locations l ON l.id = s.location_id"
            " ORDER BY p.sku COLLATE NOCASE, l.code COLLATE NOCASE").fetchall()
        for r in rows:
            item = dict(r)
            item["on_hand_diff"] = item["on_hand"] - item["ledger_on_hand"]
            item["reserved_diff"] = item["reserved"] - item["ledger_reserved"]
            item["available"] = item["on_hand"] - item["reserved"]
            item["ok"] = bool(item["on_hand_diff"] == 0 and item["reserved_diff"] == 0
                             and 0 <= item["reserved"] <= item["on_hand"])
            checks.append(item)
            if item["on_hand_diff"] != 0:
                issues.append({"code": "ON_HAND_MISMATCH", "sku": item["sku"],
                               "location": item["location_code"],
                               "message": "Stock on-hand %d differs from movement ledger %d."
                                          % (item["on_hand"], item["ledger_on_hand"]),
                               "expected": item["ledger_on_hand"], "observed": item["on_hand"]})
            if item["reserved_diff"] != 0:
                issues.append({"code": "RESERVED_MISMATCH", "sku": item["sku"],
                               "location": item["location_code"],
                               "message": "Stock reserved %d differs from the allocation event log %d."
                                          % (item["reserved"], item["ledger_reserved"]),
                               "expected": item["ledger_reserved"], "observed": item["reserved"]})
            if item["on_hand"] < 0 or item["reserved"] < 0 or item["reserved"] > item["on_hand"]:
                issues.append({"code": "STOCK_INVARIANT_BREACH", "sku": item["sku"],
                               "location": item["location_code"],
                               "message": "Stock row violates 0 <= reserved <= on_hand."})
        orphan = conn.execute(
            "SELECT m.product_id, m.location_id, SUM(m.qty_delta) AS delta FROM stock_movements m"
            " LEFT JOIN stock s ON s.product_id = m.product_id AND s.location_id = m.location_id"
            " WHERE s.product_id IS NULL GROUP BY m.product_id, m.location_id").fetchall()
        for r in orphan:
            issues.append({"code": "MISSING_STOCK_ROW",
                           "message": "Movements exist for product %s at location %s without a stock row (delta %s)."
                                      % (r["product_id"], r["location_id"], r["delta"])})
        line_rows = conn.execute(
            "SELECT sol.id, printf('SO-%04d', so.id) AS order_number, sol.line_no, p.sku,"
            " sol.qty_ordered, sol.qty_shipped, sol.qty_canceled,"
            " (SELECT COALESCE(SUM(a.qty), 0) FROM allocations a WHERE a.order_line_id = sol.id) AS reserved,"
            " (SELECT COALESCE(SUM(sl.qty), 0) FROM shipment_lines sl WHERE sl.order_line_id = sol.id)"
            " AS shipped_ledger"
            " FROM sales_order_lines sol JOIN sales_orders so ON so.id = sol.order_id"
            " JOIN products p ON p.id = sol.product_id ORDER BY so.id, sol.line_no").fetchall()
        for r in line_rows:
            remaining = r["qty_ordered"] - r["qty_shipped"] - r["qty_canceled"]
            label = "%s line %d (%s)" % (r["order_number"], r["line_no"], r["sku"])
            if r["qty_shipped"] != r["shipped_ledger"]:
                issues.append({"code": "ORDER_SHIPPED_MISMATCH",
                               "message": "%s: qty_shipped %d != shipment lines %d."
                                          % (label, r["qty_shipped"], r["shipped_ledger"])})
            if r["reserved"] > remaining:
                issues.append({"code": "OVER_ALLOCATED_LINE",
                               "message": "%s: reserved %d exceeds remaining demand %d."
                                          % (label, r["reserved"], remaining)})
            if remaining < 0:
                issues.append({"code": "LINE_OVER_SHIPPED",
                               "message": "%s: shipped + canceled exceeds ordered." % label})
        po_rows = conn.execute(
            "SELECT pol.id, printf('PO-%04d', po.id) AS po_number, pol.line_no, p.sku,"
            " pol.qty_ordered, pol.qty_received,"
            " (SELECT COALESCE(SUM(rl.qty), 0) FROM purchase_receipt_lines rl"
            "   WHERE rl.po_line_id = pol.id) AS received_ledger"
            " FROM purchase_order_lines pol JOIN purchase_orders po ON po.id = pol.po_id"
            " JOIN products p ON p.id = pol.product_id ORDER BY po.id, pol.line_no").fetchall()
        for r in po_rows:
            label = "%s line %d (%s)" % (r["po_number"], r["line_no"], r["sku"])
            if r["qty_received"] != r["received_ledger"]:
                issues.append({"code": "PO_RECEIVED_MISMATCH",
                               "message": "%s: qty_received %d != receipt lines %d."
                                          % (label, r["qty_received"], r["received_ledger"])})
            if r["qty_received"] > r["qty_ordered"]:
                issues.append({"code": "PO_OVER_RECEIVED", "message": "%s: received exceeds ordered." % label})
        over_returns = conn.execute(
            "SELECT sl.id, SUM(rl.qty) AS returned, sl.qty FROM return_lines rl"
            " JOIN shipment_lines sl ON sl.id = rl.shipment_line_id"
            " GROUP BY sl.id HAVING SUM(rl.qty) > sl.qty").fetchall()
        for r in over_returns:
            issues.append({"code": "OVER_RETURNED",
                           "message": "Shipment line %s: returned %s exceeds shipped %s."
                                      % (r["id"], r["returned"], r["qty"])})
        for r in conn.execute(_ALLOCATION_LOG_SQL).fetchall():
            issues.append({"code": "ALLOCATION_LOG_MISMATCH",
                           "message": "Order line %s bin %s: reservation %d differs from event log %d."
                                      % (r["order_line_id"], r["location_id"], r["held"], r["logged"])})
        for r in conn.execute(_DOCUMENT_SQL).fetchall():
            issues.append({"code": "DOCUMENT_MOVEMENT_MISMATCH",
                           "message": "%s %s (product %s, bin %s): documents say %+d, stock ledger says %+d."
                                      % (r["ref_type"], r["ref_id"], r["product_id"], r["location_id"],
                                         r["documented"], r["moved"])})
        totals_row = conn.execute(
            "SELECT COALESCE(SUM(on_hand), 0) AS on_hand, COALESCE(SUM(reserved), 0) AS reserved"
            " FROM stock").fetchone()
        ledger_on_hand = conn.execute("SELECT COALESCE(SUM(qty_delta), 0) AS v FROM stock_movements").fetchone()["v"]
        ledger_reserved = conn.execute(
            "SELECT COALESCE(SUM(qty_delta), 0) AS v FROM allocation_events").fetchone()["v"]
        totals = {"on_hand": totals_row["on_hand"], "reserved": totals_row["reserved"],
                  "available": totals_row["on_hand"] - totals_row["reserved"],
                  "ledger_on_hand": ledger_on_hand, "ledger_reserved": ledger_reserved}
    return {
        "ok": len(issues) == 0,
        "checked_at": utcnow(),
        "issue_count": len(issues),
        "issues": issues,
        "stock_checks": checks,
        "totals": totals,
    }


def reset_demo(db_path, confirm, backups_dir=None):
    """Deliberately destructive demo reset. Requires the exact confirmation phrase.

    The current database is first backed up with SQLite's online backup API, then every
    table is cleared and the deterministic fixture is re-seeded in ONE write transaction.
    """
    if confirm != RESET_PHRASE:
        raise ValidationError(
            "Demo reset is destructive. Type exactly '%s' to confirm; nothing was changed." % RESET_PHRASE,
            code="CONFIRMATION_REQUIRED")
    backups_dir = backups_dir or os.path.join(os.path.dirname(os.path.abspath(db_path)), "backups")
    os.makedirs(backups_dir, exist_ok=True)
    stamp = utcnow().replace(":", "").replace("-", "").replace(".", "")
    backup_name = "warehouse-before-reset-%s.db" % stamp
    backup_path = os.path.join(backups_dir, backup_name)
    src = sqlite3.connect(db_path, timeout=15)
    dst = sqlite3.connect(backup_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    now = utcnow()
    try:
        with dbm.write_tx(db_path) as conn:
            wipe_all(conn)
            summary = seed_fixture(conn, now)
            conn.execute("INSERT INTO settings(key, value) VALUES ('last_reset_backup', ?)", (backup_name,))
    except sqlite3.IntegrityError as exc:
        raise ValidationError("Demo reset failed and was rolled back: %s" % exc, code="RESET_FAILED")
    return {"ok": True, "backup_file": backup_name, "seeded_at": now,
            "fixture_version": FIXTURE_VERSION, "summary": summary}
