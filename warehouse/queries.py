"""Read models for the UI and exports. All take a query-only connection."""
import csv
import datetime
import io

from .common import NotFound
from .status import purchase_status, sales_status


def _all(conn, sql, args=()):
    return [dict(r) for r in conn.execute(sql, args)]


def _one(conn, sql, args, label):
    r = conn.execute(sql, args).fetchone()
    if r is None:
        raise NotFound(f"{label} does not exist.")
    return dict(r)


def _today():
    return datetime.date.today().isoformat()


def masterdata(conn):
    return {name: _all(conn, f"SELECT * FROM {name} ORDER BY {order}")
            for name, order in (("products", "sku"), ("locations", "code"), ("suppliers", "name"), ("customers", "name"))}


def stock_summary(conn):
    """One row per product: totals, open demand and incoming supply."""
    rows = _all(conn, """
      SELECT p.id product_id, p.sku, p.name, p.unit, p.reorder_point,
        COALESCE((SELECT SUM(on_hand) FROM stock WHERE product_id=p.id),0) on_hand,
        COALESCE((SELECT SUM(reserved) FROM stock WHERE product_id=p.id),0) reserved,
        COALESCE((SELECT SUM(l.ordered-l.shipped-l.cancelled-l.reserved) FROM sales_order_lines l
           JOIN sales_orders o ON o.id=l.order_id WHERE l.product_id=p.id AND o.state='confirmed'),0) unallocated,
        COALESCE((SELECT SUM(l.ordered-l.received-l.cancelled) FROM purchase_order_lines l
           JOIN purchase_orders o ON o.id=l.order_id WHERE l.product_id=p.id AND o.state='confirmed'),0) incoming
      FROM products p ORDER BY p.sku""")
    bins = {}
    for b in _all(conn, """SELECT s.product_id, s.location_id, l.code, s.on_hand, s.reserved FROM stock s
                           JOIN locations l ON l.id=s.location_id WHERE s.on_hand>0 ORDER BY l.code"""):
        bins.setdefault(b["product_id"], []).append(b)
    for r in rows:
        r["available"] = r["on_hand"] - r["reserved"]
        r["low"] = r["available"] < r["reorder_point"]
        r["bins"] = bins.get(r["product_id"], [])
    return rows


def sales_list(conn):
    rows = _all(conn, """
      SELECT o.id, o.state, o.allocation_attempted, o.due_date, o.note, o.created_at, c.name customer,
        SUM(l.ordered) ordered, SUM(l.reserved) reserved, SUM(l.shipped) shipped, SUM(l.cancelled) cancelled,
        GROUP_CONCAT(p.sku, ', ') skus
      FROM sales_orders o JOIN customers c ON c.id=o.customer_id
      JOIN sales_order_lines l ON l.order_id=o.id JOIN products p ON p.id=l.product_id
      GROUP BY o.id ORDER BY o.id DESC""")
    today = _today()
    for r in rows:
        r["status"] = sales_status(r["state"], r["allocation_attempted"], r)
        r["remaining"] = r["ordered"] - r["shipped"] - r["cancelled"]
        r["unallocated"] = r["remaining"] - r["reserved"]
        r["late"] = bool(r["due_date"] and r["due_date"] < today and r["remaining"] > 0)
    return rows


def purchase_list(conn):
    rows = _all(conn, """
      SELECT o.id, o.state, o.expected_date, o.note, o.created_at, s.name supplier,
        SUM(l.ordered) ordered, SUM(l.received) received, SUM(l.cancelled) cancelled,
        GROUP_CONCAT(p.sku, ', ') skus
      FROM purchase_orders o JOIN suppliers s ON s.id=o.supplier_id
      JOIN purchase_order_lines l ON l.order_id=o.id JOIN products p ON p.id=l.product_id
      GROUP BY o.id ORDER BY o.id DESC""")
    today = _today()
    for r in rows:
        r["status"] = purchase_status(r["state"], r["ordered"], r["received"], r["cancelled"])
        r["outstanding"] = r["ordered"] - r["received"] - r["cancelled"]
        r["late"] = bool(r["expected_date"] and r["expected_date"] < today and r["outstanding"] > 0)
    return rows


def _history(conn, order_type, order_id):
    return _all(conn, "SELECT * FROM order_events WHERE order_type=? AND order_id=? ORDER BY id",
                (order_type, order_id))


def sales_detail(conn, order_id):
    order = _one(conn, "SELECT o.*, c.name customer FROM sales_orders o JOIN customers c ON c.id=o.customer_id"
                       " WHERE o.id=?", (order_id,), "Sales order")
    lines = _all(conn, """
      SELECT l.*, p.sku, p.name, p.unit,
        COALESCE((SELECT SUM(on_hand-reserved) FROM stock WHERE product_id=l.product_id),0) available
      FROM sales_order_lines l JOIN products p ON p.id=l.product_id WHERE l.order_id=? ORDER BY l.id""", (order_id,))
    for line in lines:
        line["remaining"] = line["ordered"] - line["shipped"] - line["cancelled"]
        line["unallocated"] = line["remaining"] - line["reserved"]
        line["bins"] = _all(conn, "SELECT l.code, r.quantity FROM reservations r JOIN locations l ON l.id=r.location_id"
                                  " WHERE r.order_line_id=? AND r.quantity>0 ORDER BY l.code", (line["id"],))
    totals = {k: sum(x[k] for x in lines) for k in ("ordered", "reserved", "shipped", "cancelled")}
    order["status"] = sales_status(order["state"], order["allocation_attempted"], totals)
    shipment_lines = _all(conn, """
      SELECT x.*, h.created_at, p.sku, l.code bin FROM shipment_lines x JOIN shipments h ON h.id=x.shipment_id
      JOIN sales_order_lines o ON o.id=x.order_line_id JOIN products p ON p.id=o.product_id
      JOIN locations l ON l.id=x.location_id WHERE h.order_id=? ORDER BY x.id""", (order_id,))
    returns = _all(conn, """
      SELECT r.*, x.shipment_id, p.sku, l.code bin FROM returns r JOIN shipment_lines x ON x.id=r.shipment_line_id
      JOIN shipments h ON h.id=x.shipment_id JOIN sales_order_lines o ON o.id=x.order_line_id
      JOIN products p ON p.id=o.product_id LEFT JOIN locations l ON l.id=r.location_id
      WHERE h.order_id=? ORDER BY r.id""", (order_id,))
    return {"order": order, "lines": lines, "shipment_lines": shipment_lines, "returns": returns,
            "history": _history(conn, "sales", order_id)}


def purchase_detail(conn, order_id):
    order = _one(conn, "SELECT o.*, s.name supplier FROM purchase_orders o JOIN suppliers s ON s.id=o.supplier_id"
                       " WHERE o.id=?", (order_id,), "Purchase order")
    lines = _all(conn, "SELECT l.*, p.sku, p.name, p.unit FROM purchase_order_lines l JOIN products p"
                       " ON p.id=l.product_id WHERE l.order_id=? ORDER BY l.id", (order_id,))
    for line in lines:
        line["outstanding"] = line["ordered"] - line["received"] - line["cancelled"]
    order["status"] = purchase_status(order["state"], *(sum(x[k] for x in lines)
                                                        for k in ("ordered", "received", "cancelled")))
    receipts = _all(conn, "SELECT m.*, p.sku, l.code bin FROM stock_movements m JOIN purchase_order_lines x"
                          " ON x.id=m.po_line_id JOIN products p ON p.id=m.product_id JOIN locations l"
                          " ON l.id=m.location_id WHERE x.order_id=? ORDER BY m.id", (order_id,))
    return {"order": order, "lines": lines, "receipts": receipts, "history": _history(conn, "purchase", order_id)}


def movements(conn, product_id=None, location_id=None, kind=None, search=None, limit=500):
    where, args = [], []
    if product_id:
        where.append("m.product_id=?"), args.append(product_id)
    if location_id:
        where.append("m.location_id=?"), args.append(location_id)
    if kind:
        where.append("m.kind=?"), args.append(kind)
    if search:
        where.append("(instr(lower(p.sku), lower(?)) OR instr(lower(l.code), lower(?)) OR instr(lower(m.reason), lower(?)))")
        args += [search] * 3
    sql = """SELECT m.id, m.created_at, m.kind, p.sku, l.code bin, m.quantity, m.reason, m.operation_id,
               m.product_id, x.order_id purchase_order, y.order_id sales_order, m.po_line_id, m.so_line_id
             FROM stock_movements m JOIN products p ON p.id=m.product_id JOIN locations l ON l.id=m.location_id
             LEFT JOIN purchase_order_lines x ON x.id=m.po_line_id
             LEFT JOIN sales_order_lines y ON y.id=m.so_line_id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY m.id DESC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    return _all(conn, sql, args)


def product_detail(conn, product_id):
    product = next((p for p in stock_summary(conn) if p["product_id"] == product_id), None)
    if product is None:
        raise NotFound("Product does not exist.")
    reservations = _all(conn, """
      SELECT x.order_id, c.name customer, l.code bin, r.quantity FROM reservations r
      JOIN sales_order_lines x ON x.id=r.order_line_id JOIN sales_orders o ON o.id=x.order_id
      JOIN customers c ON c.id=o.customer_id JOIN locations l ON l.id=r.location_id
      WHERE r.product_id=? AND r.quantity>0 ORDER BY x.order_id, l.code""", (product_id,))
    return {"product": product, "reservations": reservations,
            "movements": movements(conn, product_id=product_id)}


def dashboard(conn):
    stock, sales, purchases = stock_summary(conn), sales_list(conn), purchase_list(conn)
    live = [s for s in sales if s["state"] == "confirmed" and s["remaining"] > 0]
    return {
        "low_stock": [p for p in stock if p["low"]],
        "backordered": [s for s in live if s["status"] == "backordered"],
        "late_sales": [s for s in sales if s["late"]],
        "late_purchases": [p for p in purchases if p["late"]],
        "to_allocate": [s for s in live if s["unallocated"] > 0],
        "to_ship": [s for s in live if s["reserved"] > 0],
        "to_receive": [p for p in purchases if p["state"] == "confirmed" and p["outstanding"] > 0],
        "totals": {"on_hand": sum(p["on_hand"] for p in stock), "reserved": sum(p["reserved"] for p in stock),
                   "available": sum(p["available"] for p in stock), "unallocated": sum(p["unallocated"] for p in stock)},
    }


def _safe_cell(value):
    # Stop spreadsheet formula injection from user-entered text; numbers stay numbers.
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def export_csv(conn, report):
    if report == "stock":
        header = ["sku", "name", "unit", "bin", "on_hand", "reserved", "available"]
        empty = [{"code": "", "on_hand": 0, "reserved": 0}]
        rows = [[p["sku"], p["name"], p["unit"], b["code"], b["on_hand"], b["reserved"], b["on_hand"] - b["reserved"]]
                for p in stock_summary(conn) for b in p["bins"] or empty]
    elif report == "movements":
        header = ["id", "created_at", "kind", "sku", "bin", "quantity", "reason", "operation_id",
                  "purchase_order", "sales_order"]
        rows = [[m[h] for h in header] for m in reversed(movements(conn, limit=None))]
    elif report == "open-demand":
        header = ["id", "customer", "status", "due_date", "skus", "ordered", "reserved", "shipped",
                  "cancelled", "unallocated"]
        rows = [[s[h] for h in header] for s in sales_list(conn) if s["remaining"] > 0]
    else:
        raise NotFound("Unknown report.")
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows([_safe_cell(v) for v in r] for r in rows)
    return out.getvalue()
