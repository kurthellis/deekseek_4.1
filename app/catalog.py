"""Master data: products, bin locations, suppliers and customers."""

import sqlite3

from . import db as dbm
from .common import (ensure_stock_for_location, ensure_stock_for_product, handle_integrity_error,
                     int_field, require_object, require_row, text_field)


def _product_row(row):
    data = dict(row)
    data["available"] = data["on_hand"] - data["reserved"]
    data["low_stock"] = bool(data["reorder_point"] > 0 and data["on_hand"] <= data["reorder_point"])
    data["stockout"] = bool(data["on_hand"] == 0)
    return data


def list_products(db_path, search=None, low_only=False):
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT p.id, p.sku, p.name, p.unit, p.reorder_point, p.active, p.created_at, p.updated_at,"
            " (SELECT COALESCE(SUM(s.on_hand), 0) FROM stock s WHERE s.product_id = p.id) AS on_hand,"
            " (SELECT COALESCE(SUM(s.reserved), 0) FROM stock s WHERE s.product_id = p.id) AS reserved"
            " FROM products p ORDER BY p.sku COLLATE NOCASE, p.id").fetchall()
    items = [_product_row(r) for r in rows]
    if search:
        needle = str(search).strip().lower()
        if needle:
            items = [p for p in items if needle in p["sku"].lower() or needle in p["name"].lower()]
    if low_only:
        items = [p for p in items if p["low_stock"]]
    return items


def _product_detail(conn, product_id):
    row = require_row(conn, "products", product_id, "Product")
    component = conn.execute(
        "SELECT COALESCE(SUM(on_hand), 0) AS on_hand, COALESCE(SUM(reserved), 0) AS reserved"
        " FROM stock WHERE product_id = ?", (product_id,)).fetchone()
    detail = dict(row)
    detail["on_hand"] = component["on_hand"]
    detail["reserved"] = component["reserved"]
    detail["available"] = component["on_hand"] - component["reserved"]
    detail["low_stock"] = bool(detail["reorder_point"] > 0 and detail["on_hand"] <= detail["reorder_point"])
    detail["stockout"] = bool(detail["on_hand"] == 0)
    detail["stock_by_location"] = [dict(r) for r in conn.execute(
        "SELECT l.id AS location_id, l.code AS location_code, l.name AS location_name,"
        " COALESCE(s.on_hand, 0) AS on_hand, COALESCE(s.reserved, 0) AS reserved,"
        " COALESCE(s.on_hand, 0) - COALESCE(s.reserved, 0) AS available"
        " FROM locations l LEFT JOIN stock s ON s.location_id = l.id AND s.product_id = ?"
        " WHERE l.active = 1 ORDER BY l.code COLLATE NOCASE, l.id", (product_id,)).fetchall()]
    detail["active_allocations"] = [dict(r) for r in conn.execute(
        "SELECT a.qty, a.location_id, l.code AS location_code, sol.id AS order_line_id,"
        " so.id AS order_id, printf('SO-%04d', so.id) AS order_number, so.status AS order_status,"
        " c.name AS customer_name"
        " FROM allocations a JOIN sales_order_lines sol ON sol.id = a.order_line_id"
        " JOIN sales_orders so ON so.id = sol.order_id JOIN customers c ON c.id = so.customer_id"
        " JOIN locations l ON l.id = a.location_id"
        " WHERE sol.product_id = ? AND a.qty > 0 ORDER BY so.id, l.code", (product_id,)).fetchall()]
    return detail


def get_product(db_path, product_id):
    with dbm.read_conn(db_path) as conn:
        return _product_detail(conn, product_id)


def _product_fields(data, existing=None):
    require_object(data)
    def pick(key, default):
        if key in data:
            return data[key]
        return existing[key] if existing is not None else default
    sku = text_field({"sku": pick("sku", None)}, "sku", required=True, max_len=64)
    name = text_field({"name": pick("name", None)}, "name", required=True, max_len=120)
    unit = text_field({"unit": pick("unit", "each")}, "unit", required=True, max_len=24)
    rp = pick("reorder_point", 0)
    reorder = int_field(0 if rp is None else rp, "reorder_point", minimum=0, maximum=1000000000)
    active_raw = pick("active", 1)
    if isinstance(active_raw, bool):
        active = 1 if active_raw else 0
    else:
        active = int_field(active_raw, "active", minimum=0, maximum=1)
    return sku, name, unit, reorder, active


def create_product(db_path, data):
    sku, name, unit, reorder, active = _product_fields(data)
    now = dbm.utcnow()
    try:
        with dbm.write_tx(db_path) as conn:
            cur = conn.execute(
                "INSERT INTO products(sku, name, unit, reorder_point, active, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)", (sku, name, unit, reorder, active, now, now))
            product_id = cur.lastrowid
            ensure_stock_for_product(conn, product_id, now)
            return _product_detail(conn, product_id)
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def update_product(db_path, product_id, data):
    require_object(data)
    try:
        with dbm.write_tx(db_path) as conn:
            existing = require_row(conn, "products", product_id, "Product")
            sku, name, unit, reorder, active = _product_fields(data, existing)
            now = dbm.utcnow()
            conn.execute(
                "UPDATE products SET sku = ?, name = ?, unit = ?, reorder_point = ?, active = ?,"
                " updated_at = ? WHERE id = ?", (sku, name, unit, reorder, active, now, product_id))
            ensure_stock_for_product(conn, product_id, now)
            return _product_detail(conn, product_id)
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


# ------------------------------------------------------------------ locations
def _location_row(row):
    data = dict(row)
    data["available"] = data["on_hand"] - data["reserved"]
    return data


def list_locations(db_path):
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT l.id, l.code, l.name, l.description, l.active, l.created_at,"
            " COALESCE((SELECT SUM(s.on_hand) FROM stock s WHERE s.location_id = l.id), 0) AS on_hand,"
            " COALESCE((SELECT SUM(s.reserved) FROM stock s WHERE s.location_id = l.id), 0) AS reserved,"
            " (SELECT COUNT(*) FROM stock s WHERE s.location_id = l.id AND s.on_hand > 0) AS stocked_skus"
            " FROM locations l ORDER BY l.code COLLATE NOCASE, l.id").fetchall()
    return [_location_row(r) for r in rows]


def _location_detail(conn, location_id):
    row = require_row(conn, "locations", location_id, "Location")
    totals = conn.execute(
        "SELECT COALESCE(SUM(on_hand), 0) AS on_hand, COALESCE(SUM(reserved), 0) AS reserved"
        " FROM stock WHERE location_id = ?", (location_id,)).fetchone()
    detail = dict(row)
    detail["on_hand"] = totals["on_hand"]
    detail["reserved"] = totals["reserved"]
    detail["available"] = totals["on_hand"] - totals["reserved"]
    detail["stock"] = [dict(r) for r in conn.execute(
        "SELECT s.product_id, p.sku, p.name, p.unit, p.reorder_point, s.on_hand, s.reserved,"
        " s.on_hand - s.reserved AS available"
        " FROM stock s JOIN products p ON p.id = s.product_id"
        " WHERE s.location_id = ? ORDER BY p.sku COLLATE NOCASE", (location_id,)).fetchall()]
    return detail


def get_location(db_path, location_id):
    with dbm.read_conn(db_path) as conn:
        return _location_detail(conn, location_id)


def create_location(db_path, data):
    require_object(data)
    code = text_field(data, "code", required=True, max_len=32)
    name = text_field(data, "name", required=True, max_len=120)
    description = text_field(data, "description", max_len=300, default="")
    now = dbm.utcnow()
    try:
        with dbm.write_tx(db_path) as conn:
            cur = conn.execute(
                "INSERT INTO locations(code, name, description, active, created_at)"
                " VALUES (?, ?, ?, 1, ?)", (code, name, description, now))
            location_id = cur.lastrowid
            ensure_stock_for_location(conn, location_id, now)
            return _location_detail(conn, location_id)
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


# ------------------------------------------------------------------ suppliers / customers
def list_suppliers(db_path):
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT s.*, (SELECT COUNT(*) FROM purchase_orders po WHERE po.supplier_id = s.id) AS po_count"
            " FROM suppliers s ORDER BY s.code COLLATE NOCASE").fetchall()
    return [dict(r) for r in rows]


def list_customers(db_path):
    with dbm.read_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM sales_orders so WHERE so.customer_id = c.id) AS order_count"
            " FROM customers c ORDER BY c.code COLLATE NOCASE").fetchall()
    return [dict(r) for r in rows]


def _create_party(db_path, table, data, label):
    require_object(data)
    code = text_field(data, "code", required=True, max_len=32)
    name = text_field(data, "name", required=True, max_len=120)
    email = text_field(data, "email", max_len=200, default="")
    try:
        with dbm.write_tx(db_path) as conn:
            cur = conn.execute(
                "INSERT INTO %s(code, name, email, active, created_at) VALUES (?, ?, ?, 1, ?)" % table,
                (code, name, email, dbm.utcnow()))
            return dict(require_row(conn, table, cur.lastrowid, label))
    except sqlite3.IntegrityError as exc:
        raise handle_integrity_error(exc) from exc


def create_supplier(db_path, data):
    return _create_party(db_path, "suppliers", data, "Supplier")


def create_customer(db_path, data):
    return _create_party(db_path, "customers", data, "Customer")
