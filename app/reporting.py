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


def reconcile(db_path):
    """Compare projection tables with authoritative ledgers without repairing anything."""
    issues = []
    checks = []
    with dbm.read_tx(db_path) as conn:
        rows = conn.execute(
            "SELECT s.product_id, p.sku, p.name AS product_name, s.location_id, l.code AS location_code,"
            " s.on_hand, s.reserved,"
            " COALESCE((SELECT SUM(m.qty_delta) FROM stock_movements m"
            "   WHERE m.product_id = s.product_id AND m.location_id = s.location_id), 0) AS ledger_on_hand,"
            " COALESCE((SELECT SUM(a.qty) FROM allocations a"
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
                               "message": "Stock reserved %d differs from active allocations %d."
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

        # Document-to-ledger evidence: posted documents must agree with the movements they cite.
        for r in conn.execute(
                "SELECT r.id, printf('RCP-%04d', r.id) AS receipt_no,"
                " COALESCE((SELECT SUM(rl.qty) FROM purchase_receipt_lines rl"
                "   WHERE rl.receipt_id = r.id), 0) AS document_qty,"
                " COALESCE((SELECT SUM(m.qty_delta) FROM stock_movements m"
                "   WHERE m.movement_type = 'RECEIPT' AND m.ref_type = 'PURCHASE_RECEIPT'"
                "     AND m.ref_id = r.id), 0) AS ledger_qty"
                " FROM purchase_receipts r ORDER BY r.id").fetchall():
            if r["document_qty"] != r["ledger_qty"]:
                issues.append({"code": "RECEIPT_LEDGER_MISMATCH",
                               "message": "Receipt %s: document quantities %d != RECEIPT movements %d."
                                          % (r["receipt_no"], r["document_qty"], r["ledger_qty"])})
        for r in conn.execute(
                "SELECT sh.id, printf('SHP-%04d', sh.id) AS shipment_no,"
                " COALESCE((SELECT SUM(sl.qty) FROM shipment_lines sl"
                "   WHERE sl.shipment_id = sh.id), 0) AS document_qty,"
                " COALESCE((SELECT SUM(-m.qty_delta) FROM stock_movements m"
                "   WHERE m.movement_type = 'SHIPMENT' AND m.ref_type = 'SHIPMENT'"
                "     AND m.ref_id = sh.id), 0) AS ledger_qty"
                " FROM shipments sh ORDER BY sh.id").fetchall():
            if r["document_qty"] != r["ledger_qty"]:
                issues.append({"code": "SHIPMENT_LEDGER_MISMATCH",
                               "message": "Shipment %s: document quantities %d != SHIPMENT movements %d."
                                          % (r["shipment_no"], r["document_qty"], r["ledger_qty"])})
        for r in conn.execute(
                "SELECT r.id, printf('RET-%04d', r.id) AS return_no,"
                " COALESCE((SELECT SUM(rl.qty) FROM return_lines rl"
                "   WHERE rl.return_id = r.id), 0) AS document_qty,"
                " COALESCE((SELECT SUM(m.qty_delta) FROM stock_movements m"
                "   WHERE m.movement_type = 'RETURN' AND m.ref_type = 'RETURN'"
                "     AND m.ref_id = r.id), 0) AS ledger_qty"
                " FROM returns r ORDER BY r.id").fetchall():
            if r["document_qty"] != r["ledger_qty"]:
                issues.append({"code": "RETURN_LEDGER_MISMATCH",
                               "message": "Return %s: document quantities %d != RETURN movements %d."
                                          % (r["return_no"], r["document_qty"], r["ledger_qty"])})
        for r in conn.execute(
                "SELECT t.id, printf('TRF-%04d', t.id) AS transfer_no, t.qty,"
                " COALESCE((SELECT SUM(-m.qty_delta) FROM stock_movements m"
                "   WHERE m.movement_type = 'TRANSFER_OUT' AND m.ref_type = 'STOCK_TRANSFER'"
                "     AND m.ref_id = t.id), 0) AS out_qty,"
                " COALESCE((SELECT SUM(m.qty_delta) FROM stock_movements m"
                "   WHERE m.movement_type = 'TRANSFER_IN' AND m.ref_type = 'STOCK_TRANSFER'"
                "     AND m.ref_id = t.id), 0) AS in_qty"
                " FROM stock_transfers t ORDER BY t.id").fetchall():
            if r["out_qty"] != r["qty"] or r["in_qty"] != r["qty"]:
                issues.append({"code": "TRANSFER_LEDGER_MISMATCH",
                               "message": "Transfer %s: qty %d != TRANSFER_OUT %d / TRANSFER_IN %d."
                                          % (r["transfer_no"], r["qty"], r["out_qty"], r["in_qty"])})
        for r in conn.execute(
                "SELECT a.id, printf('ADJ-%04d', a.id) AS adjustment_no, a.qty_delta,"
                " COALESCE((SELECT SUM(m.qty_delta) FROM stock_movements m"
                "   WHERE m.movement_type = 'ADJUSTMENT' AND m.ref_type = 'STOCK_ADJUSTMENT'"
                "     AND m.ref_id = a.id), 0) AS ledger_delta"
                " FROM stock_adjustments a ORDER BY a.id").fetchall():
            if r["qty_delta"] != r["ledger_delta"]:
                issues.append({"code": "ADJUSTMENT_LEDGER_MISMATCH",
                               "message": "Adjustment %s: qty_delta %d != ADJUSTMENT movements %d."
                                          % (r["adjustment_no"], r["qty_delta"], r["ledger_delta"])})
        for r in conn.execute(
                "SELECT m.id, m.movement_type, m.ref_type, m.ref_id FROM stock_movements m"
                " WHERE (m.ref_type = 'PURCHASE_RECEIPT' AND NOT EXISTS"
                "          (SELECT 1 FROM purchase_receipts x WHERE x.id = m.ref_id))"
                "    OR (m.ref_type = 'SHIPMENT' AND NOT EXISTS"
                "          (SELECT 1 FROM shipments x WHERE x.id = m.ref_id))"
                "    OR (m.ref_type = 'RETURN' AND NOT EXISTS"
                "          (SELECT 1 FROM returns x WHERE x.id = m.ref_id))"
                "    OR (m.ref_type = 'STOCK_TRANSFER' AND NOT EXISTS"
                "          (SELECT 1 FROM stock_transfers x WHERE x.id = m.ref_id))"
                "    OR (m.ref_type = 'STOCK_ADJUSTMENT' AND NOT EXISTS"
                "          (SELECT 1 FROM stock_adjustments x WHERE x.id = m.ref_id))"
                " ORDER BY m.id LIMIT 50").fetchall():
            issues.append({"code": "ORPHAN_MOVEMENT_REFERENCE",
                           "message": "Movement %s (%s) references missing %s %s."
                                      % (r["id"], r["movement_type"], r["ref_type"], r["ref_id"])})

        # Reservation projection must agree with the append-only allocation event ledger.
        alloc_rows = conn.execute(
            "SELECT a.order_line_id, printf('SO-%04d', so.id) AS order_number, sol.line_no, p.sku,"
            " l.code AS location_code, a.qty,"
            " COALESCE((SELECT SUM(ae.qty_delta) FROM allocation_events ae"
            "   WHERE ae.order_line_id = a.order_line_id AND ae.location_id = a.location_id), 0)"
            "   AS ledger_qty"
            " FROM allocations a JOIN sales_order_lines sol ON sol.id = a.order_line_id"
            " JOIN sales_orders so ON so.id = sol.order_id JOIN products p ON p.id = sol.product_id"
            " JOIN locations l ON l.id = a.location_id"
            " ORDER BY so.id, sol.line_no, l.code COLLATE NOCASE").fetchall()
        for r in alloc_rows:
            if r["qty"] != r["ledger_qty"]:
                issues.append({"code": "ALLOCATION_LEDGER_MISMATCH",
                               "message": "%s line %d (%s) @ %s: allocation balance %d != allocation events %d."
                                          % (r["order_number"], r["line_no"], r["sku"],
                                             r["location_code"], r["qty"], r["ledger_qty"])})
        for r in conn.execute(
                "SELECT ae.order_line_id, ae.location_id, SUM(ae.qty_delta) AS delta"
                " FROM allocation_events ae LEFT JOIN allocations a"
                "   ON a.order_line_id = ae.order_line_id AND a.location_id = ae.location_id"
                " WHERE a.id IS NULL GROUP BY ae.order_line_id, ae.location_id"
                " HAVING SUM(ae.qty_delta) <> 0").fetchall():
            issues.append({"code": "ORPHAN_ALLOCATION_EVENTS",
                           "message": "Allocation events for line %s at location %s sum to %s without an allocation row."
                                      % (r["order_line_id"], r["location_id"], r["delta"])})

        over_returns = conn.execute(
            "SELECT sl.id, SUM(rl.qty) AS returned, sl.qty FROM return_lines rl"
            " JOIN shipment_lines sl ON sl.id = rl.shipment_line_id"
            " GROUP BY sl.id HAVING SUM(rl.qty) > sl.qty").fetchall()
        for r in over_returns:
            issues.append({"code": "OVER_RETURNED",
                           "message": "Shipment line %s: returned %s exceeds shipped %s."
                                      % (r["id"], r["returned"], r["qty"])})
        totals_row = conn.execute(
            "SELECT COALESCE(SUM(on_hand), 0) AS on_hand, COALESCE(SUM(reserved), 0) AS reserved"
            " FROM stock").fetchone()
        ledger_on_hand = conn.execute("SELECT COALESCE(SUM(qty_delta), 0) AS v FROM stock_movements").fetchone()["v"]
        ledger_reserved = conn.execute("SELECT COALESCE(SUM(qty), 0) AS v FROM allocations").fetchone()["v"]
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
