"""Deterministic demo fixture: W-100 / G-200 scenario stock plus a few independent demo records."""

from datetime import date, timedelta

from . import db as dbm
from .common import add_event, add_movement

FIXTURE_VERSION = "warehouse-003-deepseek-max-v1"

# Child tables first; audit tables are only deletable while the explicit reset flag is set.
WIPE_ORDER = [
    "return_lines", "returns", "shipment_lines", "shipments", "allocation_events", "allocations",
    "sales_order_lines", "sales_orders", "purchase_receipt_lines", "purchase_receipts",
    "purchase_order_lines", "purchase_orders", "stock_transfers", "stock_adjustments",
    "stock_movements", "order_events", "idempotency_keys", "stock", "products", "locations",
    "suppliers", "customers", "settings",
]

LOCATIONS = [
    ("A-01", "Aisle A — Bin 01", "Primary picking bin"),
    ("B-01", "Aisle B — Bin 01", "Bulk storage bin"),
    ("C-01", "Aisle C — Overflow", "Overflow / staging bin"),
]
# sku, name, unit, reorder_point
PRODUCTS = [
    ("W-100", "Widget", "each", 20),
    ("G-200", "Gasket", "each", 10),
    ("P-300", "Packing Tape", "roll", 8),
    ("H-400", "Hex Bolt M8", "box", 5),
    ("L-500", "Shipping Label", "pack", 15),
]
SUPPLIERS = [
    ("SUP-001", "Northwind Industrial Supply", "orders@northwind.example"),
    ("SUP-002", "Atlas Components", "sales@atlas.example"),
]
CUSTOMERS = [
    ("CUST-001", "Acme Fabrication", "purchasing@acme.example"),
    ("CUST-002", "Blue Harbor Retail", "buying@blueharbor.example"),
]
# sku, location code, opening on-hand. The first three rows are the benchmark fixture quantities.
OPENING_STOCK = [
    ("W-100", "A-01", 60),
    ("W-100", "B-01", 40),
    ("G-200", "A-01", 20),
    # Additional fictional demo stock (does not touch W-100 / G-200 balances).
    ("H-400", "A-01", 24),
    ("H-400", "B-01", 12),
    ("P-300", "A-01", 4),   # below reorder point (8) -> low-stock example
    ("L-500", "B-01", 5),   # below reorder point (15) -> low-stock example
]
OPENING_NOTE = "Opening balance — seeded fixture"


def wipe_all(conn):
    """Clear every application table inside the caller's transaction (explicit demo reset only)."""
    conn.execute(
        "INSERT INTO settings(key, value) VALUES ('allow_demo_reset', '1')"
        " ON CONFLICT(key) DO UPDATE SET value = '1'")
    for table in WIPE_ORDER:
        conn.execute("DELETE FROM %s" % table)
    conn.execute("DELETE FROM sqlite_sequence")
    conn.execute("DELETE FROM settings")


def seed_fixture(conn, now=None):
    """Insert the deterministic fixture into an empty database inside the caller's transaction."""
    now = now or dbm.utcnow()
    loc_ids = {}
    for code, name, desc in LOCATIONS:
        cur = conn.execute(
            "INSERT INTO locations(code, name, description, active, created_at) VALUES (?, ?, ?, 1, ?)",
            (code, name, desc, now))
        loc_ids[code] = cur.lastrowid
    prod_ids = {}
    for sku, name, unit, reorder in PRODUCTS:
        cur = conn.execute(
            "INSERT INTO products(sku, name, unit, reorder_point, active, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 1, ?, ?)", (sku, name, unit, reorder, now, now))
        prod_ids[sku] = cur.lastrowid
    supplier_ids = {}
    for code, name, email in SUPPLIERS:
        cur = conn.execute(
            "INSERT INTO suppliers(code, name, email, active, created_at) VALUES (?, ?, ?, 1, ?)",
            (code, name, email, now))
        supplier_ids[code] = cur.lastrowid
    customer_ids = {}
    for code, name, email in CUSTOMERS:
        cur = conn.execute(
            "INSERT INTO customers(code, name, email, active, created_at) VALUES (?, ?, ?, 1, ?)",
            (code, name, email, now))
        customer_ids[code] = cur.lastrowid
    for pid in prod_ids.values():
        for lid in loc_ids.values():
            conn.execute(
                "INSERT INTO stock(product_id, location_id, on_hand, reserved, updated_at) VALUES (?, ?, 0, 0, ?)",
                (pid, lid, now))
    for sku, loc_code, qty in OPENING_STOCK:
        pid, lid = prod_ids[sku], loc_ids[loc_code]
        conn.execute("UPDATE stock SET on_hand = ?, updated_at = ? WHERE product_id = ? AND location_id = ?",
                     (qty, now, pid, lid))
        add_movement(conn, now, pid, lid, "OPENING", qty, "OPENING", None, OPENING_NOTE)
    # One open purchase order on an extra SKU so the receiving queue is not empty.
    expected = (date.today() + timedelta(days=3)).isoformat()
    cur = conn.execute(
        "INSERT INTO purchase_orders(supplier_id, status, expected_date, notes, created_at, updated_at)"
        " VALUES (?, 'OPEN', ?, ?, ?, ?)",
        (supplier_ids["SUP-001"], expected, "Demo reorder: replenish low-stock packing tape.", now, now))
    po_id = cur.lastrowid
    conn.execute(
        "INSERT INTO purchase_order_lines(po_id, line_no, product_id, qty_ordered) VALUES (?, 1, ?, 40)",
        (po_id, prod_ids["P-300"]))
    add_event(conn, "PURCHASE_ORDER", po_id, "CREATED", "Draft created with 1 line(s).", now)
    add_event(conn, "PURCHASE_ORDER", po_id, "POSTED", "Posted with 1 line(s); awaiting receipt.", now)
    conn.execute("INSERT INTO settings(key, value) VALUES ('fixture_version', ?)", (FIXTURE_VERSION,))
    conn.execute("INSERT INTO settings(key, value) VALUES ('last_seeded_at', ?)", (now,))
    return {"locations": len(loc_ids), "products": len(prod_ids), "suppliers": len(supplier_ids),
            "customers": len(customer_ids), "movements": len(OPENING_STOCK)}


def seed_if_empty(db_path):
    """Seed the fixture only if no products exist. Returns True when the fixture was inserted."""
    try:
        with dbm.write_tx(db_path) as conn:
            count = conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"]
            if count > 0:
                return False
            seed_fixture(conn)
            return True
    except Exception:
        raise
