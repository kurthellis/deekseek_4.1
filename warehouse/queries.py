"""Read side: lists, detail views, manager summary, read-only reconciliation and CSV exports.
Nothing in this module writes to the database."""
from __future__ import annotations

import csv
import io
from datetime import date

from .services import NotFound, derive_po_status, derive_so_status


def rows(conn, sql, args=()):
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def one(conn, sql, args=()):
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


STOCK_TOTALS = """SELECT p.id, p.sku, p.name, p.unit, p.reorder_point, p.active,
       COALESCE(SUM(s.on_hand),0) AS on_hand, COALESCE(SUM(s.reserved),0) AS reserved,
       COALESCE(SUM(s.on_hand - s.reserved),0) AS available,
       (SELECT COALESCE(SUM(l.qty_ordered - l.qty_shipped - l.qty_canceled - l.qty_reserved),0)
          FROM so_line l JOIN sales_order o ON o.id=l.so_id WHERE l.product_id=p.id AND o.status NOT IN ('DRAFT','CANCELED')) AS unallocated_demand,
       (SELECT COALESCE(SUM(l.qty_ordered - l.qty_received - l.qty_closed),0)
          FROM po_line l JOIN purchase_order o ON o.id=l.po_id WHERE l.product_id=p.id AND o.status IN ('OPEN','PARTIAL')) AS on_order
  FROM product p LEFT JOIN stock s ON s.product_id=p.id"""


def products(conn, q=""):
    where, args = "", []
    if q:
        where = " WHERE p.sku LIKE ? OR p.name LIKE ?"
        args = [f"%{q}%", f"%{q}%"]
    return rows(conn, STOCK_TOTALS + where + " GROUP BY p.id ORDER BY p.sku", args)


def product_detail(conn, pid):
    p = one(conn, STOCK_TOTALS + " WHERE p.id=? GROUP BY p.id", (pid,))
    if not p:
        raise NotFound("Product not found")
    p["bins"] = rows(conn, """SELECT l.id location_id, l.code, s.on_hand, s.reserved, s.on_hand - s.reserved available
                              FROM stock s JOIN location l ON l.id=s.location_id WHERE s.product_id=? AND (s.on_hand>0 OR s.reserved>0) ORDER BY l.code""", (pid,))
    p["reservations"] = rows(conn, """SELECT o.id so_id, o.number, c.name customer, l.code, r.qty, sl.id so_line_id
                                      FROM reservation r JOIN so_line sl ON sl.id=r.so_line_id JOIN sales_order o ON o.id=sl.so_id
                                      JOIN customer c ON c.id=o.customer_id JOIN location l ON l.id=r.location_id
                                      WHERE sl.product_id=? ORDER BY o.number, l.code""", (pid,))
    p["open_demand"] = rows(conn, """SELECT o.id so_id, o.number, o.status, c.name customer, sl.qty_ordered, sl.qty_reserved, sl.qty_shipped, sl.qty_canceled,
                                     sl.qty_ordered - sl.qty_shipped - sl.qty_canceled - sl.qty_reserved unallocated
                                     FROM so_line sl JOIN sales_order o ON o.id=sl.so_id JOIN customer c ON c.id=o.customer_id
                                     WHERE sl.product_id=? AND o.status NOT IN ('SHIPPED','CLOSED','CANCELED') ORDER BY o.number""", (pid,))
    p["inbound"] = rows(conn, """SELECT o.id po_id, o.number, o.status, o.expected_date, s.name supplier, pl.qty_ordered, pl.qty_received,
                                 pl.qty_ordered - pl.qty_received - pl.qty_closed outstanding
                                 FROM po_line pl JOIN purchase_order o ON o.id=pl.po_id JOIN supplier s ON s.id=o.supplier_id
                                 WHERE pl.product_id=? AND o.status IN ('DRAFT','OPEN','PARTIAL') ORDER BY o.number""", (pid,))
    p["movements"] = movements(conn, product_id=pid, limit=200)
    return p


def locations(conn):
    return rows(conn, """SELECT l.*, COALESCE(SUM(s.on_hand),0) on_hand, COALESCE(SUM(s.reserved),0) reserved,
                         COUNT(CASE WHEN s.on_hand>0 THEN 1 END) skus
                         FROM location l LEFT JOIN stock s ON s.location_id=l.id GROUP BY l.id ORDER BY l.code""")


def location_detail(conn, lid):
    loc = one(conn, "SELECT * FROM location WHERE id=?", (lid,))
    if not loc:
        raise NotFound("Location not found")
    loc["stock"] = rows(conn, """SELECT p.id product_id, p.sku, p.name, s.on_hand, s.reserved, s.on_hand - s.reserved available
                                 FROM stock s JOIN product p ON p.id=s.product_id WHERE s.location_id=? AND (s.on_hand>0 OR s.reserved>0) ORDER BY p.sku""", (lid,))
    loc["movements"] = movements(conn, location_id=lid, limit=200)
    return loc


def stock_by_location(conn, q=""):
    args, where = [], ""
    if q:
        where = "AND (p.sku LIKE ? OR p.name LIKE ? OR l.code LIKE ?)"
        args = [f"%{q}%"] * 3
    return rows(conn, f"""SELECT p.id product_id, p.sku, p.name, p.unit, l.id location_id, l.code location, s.on_hand, s.reserved,
                          s.on_hand - s.reserved available FROM stock s JOIN product p ON p.id=s.product_id JOIN location l ON l.id=s.location_id
                          WHERE (s.on_hand > 0 OR s.reserved > 0) {where} ORDER BY p.sku, l.code""", args)


def movements(conn, product_id=None, location_id=None, kind=None, so_id=None, po_id=None, op_id=None, q=None, limit=500):
    cond, args = [], []
    if product_id:
        cond.append("m.product_id=?"); args.append(product_id)
    if location_id:
        cond.append("m.location_id=?"); args.append(location_id)
    if kind:
        cond.append("m.kind=?"); args.append(kind)
    if so_id:
        cond.append("sl.so_id=?"); args.append(so_id)
    if po_id:
        cond.append("pl.po_id=?"); args.append(po_id)
    if op_id:
        cond.append("m.op_id=?"); args.append(op_id)
    if q:
        cond.append("(p.sku LIKE ? OR l.code LIKE ? OR m.reason LIKE ? OR so.number LIKE ? OR po.number LIKE ?)"); args += [f"%{q}%"] * 5
    where = ("WHERE " + " AND ".join(cond)) if cond else ""
    return rows(conn, f"""SELECT m.id, m.op_id, m.kind, m.qty, m.reason, m.created_at, p.id product_id, p.sku, l.id location_id, l.code location,
                          so.id so_id, so.number so_number, po.id po_id, po.number po_number, m.shipment_line_id, m.return_line_id, op.kind op_kind,
                          op.idem_key
                          FROM movement m JOIN product p ON p.id=m.product_id JOIN location l ON l.id=m.location_id JOIN op ON op.id=m.op_id
                          LEFT JOIN so_line sl ON sl.id=m.so_line_id LEFT JOIN sales_order so ON so.id=sl.so_id
                          LEFT JOIN po_line pl ON pl.id=m.po_line_id LEFT JOIN purchase_order po ON po.id=pl.po_id
                          {where} ORDER BY m.id DESC LIMIT ?""", args + [int(limit)])


def ops(conn, limit=200, kind=None):
    if kind:
        return rows(conn, "SELECT id, kind, summary, ref_type, ref_id, idem_key, created_at FROM op WHERE kind=? ORDER BY id DESC LIMIT ?", (kind, limit))
    return rows(conn, "SELECT id, kind, summary, ref_type, ref_id, idem_key, created_at FROM op ORDER BY id DESC LIMIT ?", (limit,))


def op_detail(conn, op_id):
    o = one(conn, "SELECT id, kind, summary, ref_type, ref_id, idem_key, created_at, result FROM op WHERE id=?", (op_id,))
    if not o:
        raise NotFound("Operation not found")
    o["movements"] = movements(conn, op_id=op_id)
    o["reservation_events"] = rows(conn, """SELECT e.kind, e.qty, l.code location, so.number so_number, so.id so_id, p.sku
                                            FROM reservation_event e JOIN location l ON l.id=e.location_id JOIN so_line sl ON sl.id=e.so_line_id
                                            JOIN sales_order so ON so.id=sl.so_id JOIN product p ON p.id=sl.product_id WHERE e.op_id=? ORDER BY e.id""", (op_id,))
    o["status_changes"] = rows(conn, "SELECT entity, entity_id, from_status, to_status FROM status_history WHERE op_id=?", (op_id,))
    return o


def parties(conn, table):
    assert table in ("supplier", "customer")
    return rows(conn, f"SELECT * FROM {table} ORDER BY name")


# ------------------------------------------------------------------------------------------- orders

def purchase_orders(conn, status=None, q=None):
    cond, args = [], []
    if status == "ACTIVE":
        cond.append("o.status IN ('DRAFT','OPEN','PARTIAL')")
    elif status:
        cond.append("o.status=?"); args.append(status)
    if q:
        cond.append("(o.number LIKE ? OR s.name LIKE ? OR EXISTS(SELECT 1 FROM po_line x JOIN product p ON p.id=x.product_id WHERE x.po_id=o.id AND p.sku LIKE ?))")
        args += [f"%{q}%"] * 3
    where = ("WHERE " + " AND ".join(cond)) if cond else ""
    today = date.today().isoformat()
    return rows(conn, f"""SELECT o.id, o.number, o.status, o.expected_date, o.created_at, s.name supplier,
                          SUM(l.qty_ordered) ordered, SUM(l.qty_received) received, SUM(l.qty_ordered - l.qty_received - l.qty_closed) outstanding,
                          CASE WHEN o.status IN ('OPEN','PARTIAL') AND o.expected_date < ? THEN 1 ELSE 0 END late
                          FROM purchase_order o JOIN supplier s ON s.id=o.supplier_id LEFT JOIN po_line l ON l.po_id=o.id
                          {where} GROUP BY o.id ORDER BY o.id DESC""", [today] + args)


def po_detail(conn, po_id):
    po = one(conn, "SELECT o.*, s.name supplier FROM purchase_order o JOIN supplier s ON s.id=o.supplier_id WHERE o.id=?", (po_id,))
    if not po:
        raise NotFound("Purchase order not found")
    po["lines"] = rows(conn, """SELECT l.*, p.sku, p.name, p.unit, l.qty_ordered - l.qty_received - l.qty_closed outstanding
                                FROM po_line l JOIN product p ON p.id=l.product_id WHERE l.po_id=? ORDER BY l.line_no""", (po_id,))
    po["receipts"] = rows(conn, """SELECT r.id receipt_id, r.op_id, r.created_at, rl.qty, p.sku, loc.code location, op.idem_key
                                   FROM receipt r JOIN receipt_line rl ON rl.receipt_id=r.id JOIN po_line l ON l.id=rl.po_line_id
                                   JOIN product p ON p.id=l.product_id JOIN location loc ON loc.id=rl.location_id JOIN op ON op.id=r.op_id
                                   WHERE r.po_id=? ORDER BY r.id, rl.id""", (po_id,))
    po["history"] = rows(conn, "SELECT h.from_status, h.to_status, h.op_id, h.created_at, op.kind FROM status_history h JOIN op ON op.id=h.op_id WHERE entity='PO' AND entity_id=? ORDER BY h.id", (po_id,))
    po["derived_status"] = derive_po_status(conn, po_id)
    return po


def sales_orders(conn, status=None, q=None):
    cond, args = [], []
    if status == "ACTIVE":
        cond.append("o.status NOT IN ('SHIPPED','CLOSED','CANCELED')")
    elif status == "READY":
        cond.append("EXISTS(SELECT 1 FROM so_line x WHERE x.so_id=o.id AND x.qty_reserved>0)")
    elif status:
        cond.append("o.status=?"); args.append(status)
    if q:
        cond.append("(o.number LIKE ? OR c.name LIKE ? OR EXISTS(SELECT 1 FROM so_line x JOIN product p ON p.id=x.product_id WHERE x.so_id=o.id AND p.sku LIKE ?))")
        args += [f"%{q}%"] * 3
    where = ("WHERE " + " AND ".join(cond)) if cond else ""
    today = date.today().isoformat()
    return rows(conn, f"""SELECT o.id, o.number, o.status, o.due_date, o.created_at, c.name customer,
                          SUM(l.qty_ordered) ordered, SUM(l.qty_reserved) reserved, SUM(l.qty_shipped) shipped, SUM(l.qty_canceled) canceled,
                          SUM(l.qty_returned) returned, SUM(l.qty_ordered - l.qty_shipped - l.qty_canceled - l.qty_reserved) unallocated,
                          CASE WHEN o.status NOT IN ('DRAFT','SHIPPED','CLOSED','CANCELED') AND o.due_date < ? THEN 1 ELSE 0 END late
                          FROM sales_order o JOIN customer c ON c.id=o.customer_id LEFT JOIN so_line l ON l.so_id=o.id
                          {where} GROUP BY o.id ORDER BY o.id DESC""", [today] + args)


def so_detail(conn, so_id):
    so = one(conn, "SELECT o.*, c.name customer FROM sales_order o JOIN customer c ON c.id=o.customer_id WHERE o.id=?", (so_id,))
    if not so:
        raise NotFound("Sales order not found")
    so["lines"] = rows(conn, """SELECT l.*, p.sku, p.name, p.unit, l.qty_ordered - l.qty_shipped - l.qty_canceled open_demand,
                                l.qty_ordered - l.qty_shipped - l.qty_canceled - l.qty_reserved unallocated
                                FROM so_line l JOIN product p ON p.id=l.product_id WHERE l.so_id=? ORDER BY l.line_no""", (so_id,))
    so["reservations"] = rows(conn, """SELECT r.so_line_id, r.location_id, loc.code location, r.qty, p.sku FROM reservation r JOIN so_line l ON l.id=r.so_line_id
                                       JOIN location loc ON loc.id=r.location_id JOIN product p ON p.id=l.product_id WHERE l.so_id=? ORDER BY l.line_no, loc.code""", (so_id,))
    so["shipments"] = rows(conn, """SELECT sh.id shipment_id, sh.op_id, sh.created_at, sl.id shipment_line_id, sl.qty, sl.qty_returned, p.sku, loc.code location, op.idem_key
                                    FROM shipment sh JOIN shipment_line sl ON sl.shipment_id=sh.id JOIN so_line l ON l.id=sl.so_line_id
                                    JOIN product p ON p.id=l.product_id JOIN location loc ON loc.id=sl.location_id JOIN op ON op.id=sh.op_id
                                    WHERE sh.so_id=? ORDER BY sh.id, sl.id""", (so_id,))
    so["returns"] = rows(conn, """SELECT r.id, r.op_id, r.shipment_line_id, r.qty, r.disposition, loc.code location, r.reason, r.created_at, p.sku
                                  FROM return_line r JOIN shipment_line sl ON sl.id=r.shipment_line_id JOIN so_line l ON l.id=sl.so_line_id
                                  JOIN product p ON p.id=l.product_id LEFT JOIN location loc ON loc.id=r.location_id WHERE l.so_id=? ORDER BY r.id""", (so_id,))
    so["history"] = rows(conn, "SELECT h.from_status, h.to_status, h.op_id, h.created_at, op.kind FROM status_history h JOIN op ON op.id=h.op_id WHERE entity='SO' AND entity_id=? ORDER BY h.id", (so_id,))
    so["derived_status"] = derive_so_status(conn, so_id)
    return so


# ------------------------------------------------------------------------------------------- summary

def summary(conn):
    prods = products(conn)
    low = [p for p in prods if p["active"] and (p["available"] <= p["reorder_point"] or p["unallocated_demand"] > 0)]
    sos = sales_orders(conn, "ACTIVE")
    pos = purchase_orders(conn, "ACTIVE")
    rec = reconciliation(conn)
    return {
        "totals": {
            "skus": len(prods),
            "on_hand": sum(p["on_hand"] for p in prods),
            "reserved": sum(p["reserved"] for p in prods),
            "available": sum(p["available"] for p in prods),
            "unallocated_demand": sum(p["unallocated_demand"] for p in prods),
            "on_order": sum(p["on_order"] for p in prods),
        },
        "low_stock": low,
        "backordered": [o for o in sos if o["status"] == "BACKORDERED" or (o["unallocated"] or 0) > 0 and o["status"] != "DRAFT"],
        "late_sales": [o for o in sos if o["late"]],
        "late_purchases": [o for o in pos if o["late"]],
        "receiving_queue": [o for o in pos if o["status"] in ("OPEN", "PARTIAL")],
        "shipping_queue": [o for o in sos if (o["reserved"] or 0) > 0],
        "drafts": {"sales": [o for o in sos if o["status"] == "DRAFT"], "purchases": [o for o in pos if o["status"] == "DRAFT"]},
        "recent_ops": ops(conn, limit=12),
        "reconciliation": {"ok": rec["ok"], "failed_checks": [c["name"] for c in rec["checks"] if not c["ok"]]},
    }


# ------------------------------------------------------------------------------------------- reconciliation

RECON_CHECKS = [
    ("On-hand per SKU/bin equals the sum of posted stock movements",
     """SELECT p.sku, l.code location, COALESCE(s.on_hand,0) recorded, COALESCE(m.total,0) ledger FROM
        (SELECT product_id, location_id FROM stock UNION SELECT product_id, location_id FROM movement) k
        JOIN product p ON p.id=k.product_id JOIN location l ON l.id=k.location_id
        LEFT JOIN stock s ON s.product_id=k.product_id AND s.location_id=k.location_id
        LEFT JOIN (SELECT product_id, location_id, SUM(qty) total FROM movement GROUP BY 1,2) m ON m.product_id=k.product_id AND m.location_id=k.location_id
        WHERE COALESCE(s.on_hand,0) <> COALESCE(m.total,0)"""),
    ("Reserved per SKU/bin equals the sum of reservation ownership rows",
     """SELECT p.sku, l.code location, s.reserved recorded, COALESCE(r.total,0) ledger FROM stock s
        JOIN product p ON p.id=s.product_id JOIN location l ON l.id=s.location_id
        LEFT JOIN (SELECT sl.product_id, r.location_id, SUM(r.qty) total FROM reservation r JOIN so_line sl ON sl.id=r.so_line_id GROUP BY 1,2) r
          ON r.product_id=s.product_id AND r.location_id=s.location_id
        WHERE s.reserved <> COALESCE(r.total,0)"""),
    ("Reservation ownership equals the reservation event ledger",
     """SELECT k.so_line_id, l.code location, COALESCE(r.qty,0) recorded, COALESCE(e.total,0) ledger FROM
        (SELECT so_line_id, location_id FROM reservation UNION SELECT so_line_id, location_id FROM reservation_event) k
        JOIN location l ON l.id=k.location_id
        LEFT JOIN reservation r ON r.so_line_id=k.so_line_id AND r.location_id=k.location_id
        LEFT JOIN (SELECT so_line_id, location_id, SUM(qty) total FROM reservation_event GROUP BY 1,2) e ON e.so_line_id=k.so_line_id AND e.location_id=k.location_id
        WHERE COALESCE(r.qty,0) <> COALESCE(e.total,0)"""),
    ("Order line reserved quantity equals its reservations",
     """SELECT o.number, l.line_no, l.qty_reserved recorded, COALESCE((SELECT SUM(qty) FROM reservation r WHERE r.so_line_id=l.id),0) ledger
        FROM so_line l JOIN sales_order o ON o.id=l.so_id WHERE l.qty_reserved <> COALESCE((SELECT SUM(qty) FROM reservation r WHERE r.so_line_id=l.id),0)"""),
    ("Order line shipped quantity equals shipment documents and shipment movements",
     """SELECT o.number, l.line_no, l.qty_shipped recorded, COALESCE((SELECT SUM(qty) FROM shipment_line x WHERE x.so_line_id=l.id),0) ledger,
        COALESCE((SELECT -SUM(qty) FROM movement m WHERE m.so_line_id=l.id AND m.kind='SHIPMENT'),0) movements
        FROM so_line l JOIN sales_order o ON o.id=l.so_id
        WHERE l.qty_shipped <> COALESCE((SELECT SUM(qty) FROM shipment_line x WHERE x.so_line_id=l.id),0)
           OR l.qty_shipped <> COALESCE((SELECT -SUM(qty) FROM movement m WHERE m.so_line_id=l.id AND m.kind='SHIPMENT'),0)"""),
    ("Returned quantities equal return documents and never exceed shipped",
     """SELECT sl.id shipment_line_id, sl.qty shipped, sl.qty_returned recorded, COALESCE((SELECT SUM(qty) FROM return_line r WHERE r.shipment_line_id=sl.id),0) ledger
        FROM shipment_line sl WHERE sl.qty_returned <> COALESCE((SELECT SUM(qty) FROM return_line r WHERE r.shipment_line_id=sl.id),0) OR sl.qty_returned > sl.qty
        UNION ALL
        SELECT -l.id, l.qty_shipped, l.qty_returned, COALESCE((SELECT SUM(qty_returned) FROM shipment_line x WHERE x.so_line_id=l.id),0)
        FROM so_line l WHERE l.qty_returned <> COALESCE((SELECT SUM(qty_returned) FROM shipment_line x WHERE x.so_line_id=l.id),0)"""),
    ("Restocked returns each have exactly one RETURN movement",
     """SELECT r.id return_line_id, r.qty, COALESCE((SELECT SUM(qty) FROM movement m WHERE m.return_line_id=r.id),0) ledger FROM return_line r
        WHERE (r.disposition='RESTOCK' AND COALESCE((SELECT SUM(qty) FROM movement m WHERE m.return_line_id=r.id),0) <> r.qty)
           OR (r.disposition='SCRAP' AND EXISTS(SELECT 1 FROM movement m WHERE m.return_line_id=r.id))"""),
    ("PO line received quantity equals receipts and receipt movements",
     """SELECT o.number, l.line_no, l.qty_received recorded, COALESCE((SELECT SUM(qty) FROM receipt_line x WHERE x.po_line_id=l.id),0) ledger,
        COALESCE((SELECT SUM(qty) FROM movement m WHERE m.po_line_id=l.id AND m.kind='RECEIPT'),0) movements
        FROM po_line l JOIN purchase_order o ON o.id=l.po_id
        WHERE l.qty_received <> COALESCE((SELECT SUM(qty) FROM receipt_line x WHERE x.po_line_id=l.id),0)
           OR l.qty_received <> COALESCE((SELECT SUM(qty) FROM movement m WHERE m.po_line_id=l.id AND m.kind='RECEIPT'),0)"""),
    ("Every transfer conserves quantity (out = in, same SKU)",
     """SELECT op_id, product_id, SUM(qty) net FROM movement WHERE kind IN ('TRANSFER_OUT','TRANSFER_IN') GROUP BY op_id, product_id HAVING SUM(qty) <> 0"""),
    ("Stock projection respects 0 <= reserved <= on-hand",
     """SELECT product_id, location_id, on_hand, reserved FROM stock WHERE on_hand < 0 OR reserved < 0 OR reserved > on_hand"""),
]


def reconciliation(conn):
    """Read-only: recompute projections from authoritative records and list every difference. Never repairs."""
    checks = []
    for name, sql in RECON_CHECKS:
        bad = rows(conn, sql)
        checks.append({"name": name, "ok": not bad, "discrepancies": bad[:100], "count": len(bad)})
    status_bad = []
    for o in conn.execute("SELECT id, number, status FROM sales_order").fetchall():
        d = derive_so_status(conn, o["id"])
        if d != o["status"]:
            status_bad.append({"order": o["number"], "recorded": o["status"], "derived": d})
    for o in conn.execute("SELECT id, number, status FROM purchase_order").fetchall():
        d = derive_po_status(conn, o["id"])
        if d != o["status"]:
            status_bad.append({"order": o["number"], "recorded": o["status"], "derived": d})
    checks.append({"name": "Stored order status equals status derived from line quantities", "ok": not status_bad,
                   "discrepancies": status_bad, "count": len(status_bad)})
    totals = one(conn, """SELECT (SELECT COALESCE(SUM(on_hand),0) FROM stock) on_hand, (SELECT COALESCE(SUM(qty),0) FROM movement) ledger_on_hand,
                          (SELECT COALESCE(SUM(reserved),0) FROM stock) reserved, (SELECT COALESCE(SUM(qty),0) FROM reservation_event) ledger_reserved,
                          (SELECT COUNT(*) FROM movement) movements, (SELECT COUNT(*) FROM op) ops""")
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "totals": totals}


# ------------------------------------------------------------------------------------------- CSV

def to_csv(data, columns):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(columns)
    for r in data:
        w.writerow([r.get(c, "") for c in columns])
    return buf.getvalue()


EXPORTS = {
    "stock": (lambda c, a: stock_by_location(c, a.get("q", "")), ["sku", "name", "unit", "location", "on_hand", "reserved", "available"]),
    "movements": (lambda c, a: movements(c, product_id=a.get("product_id"), location_id=a.get("location_id"), kind=a.get("kind"), q=a.get("q"), limit=100000),
                  ["id", "created_at", "op_id", "op_kind", "kind", "sku", "location", "qty", "so_number", "po_number", "reason"]),
    "backorders": (lambda c, a: rows(c, """SELECT o.number, c.name customer, o.status, o.due_date, p.sku, l.qty_ordered, l.qty_reserved, l.qty_shipped, l.qty_canceled,
                                          l.qty_ordered - l.qty_shipped - l.qty_canceled - l.qty_reserved unallocated
                                          FROM so_line l JOIN sales_order o ON o.id=l.so_id JOIN customer c ON c.id=o.customer_id JOIN product p ON p.id=l.product_id
                                          WHERE o.status NOT IN ('DRAFT','SHIPPED','CLOSED','CANCELED') AND l.qty_ordered - l.qty_shipped - l.qty_canceled - l.qty_reserved > 0
                                          ORDER BY o.due_date, o.number"""),
                   ["number", "customer", "status", "due_date", "sku", "qty_ordered", "qty_reserved", "qty_shipped", "qty_canceled", "unallocated"]),
}
