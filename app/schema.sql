-- WAREHOUSE-001 (DeepSeek) — SQLite schema v1
-- All timestamps are UTC ISO-8601 strings. Quantities are non-negative integers in product units.

CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL);

CREATE TABLE locations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(code)) > 0),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(sku)) > 0),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    unit TEXT NOT NULL DEFAULT 'each' CHECK (length(trim(unit)) > 0),
    reorder_point INTEGER NOT NULL DEFAULT 0 CHECK (reorder_point >= 0),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE suppliers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(code)) > 0),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    email TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(code)) > 0),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    email TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL
);

-- Current stock projection. on_hand is physical; reserved is owned by active allocations.
-- Available = on_hand - reserved. Enforced invariants: 0 <= reserved <= on_hand.
CREATE TABLE stock (
    product_id INTEGER NOT NULL REFERENCES products(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    on_hand INTEGER NOT NULL DEFAULT 0 CHECK (on_hand >= 0),
    reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0 AND reserved <= on_hand),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (product_id, location_id)
) WITHOUT ROWID;
CREATE INDEX idx_stock_location ON stock(location_id);

-- ============================ PURCHASING ============================
CREATE TABLE purchase_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
    status TEXT NOT NULL DEFAULT 'DRAFT'
        CHECK (status IN ('DRAFT', 'OPEN', 'PARTIALLY_RECEIVED', 'RECEIVED', 'CANCELED')),
    expected_date TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    canceled_at TEXT,
    cancel_reason TEXT
);
CREATE INDEX idx_po_status ON purchase_orders(status);
CREATE INDEX idx_po_supplier ON purchase_orders(supplier_id);

CREATE TABLE purchase_order_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    po_id INTEGER NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
    line_no INTEGER NOT NULL CHECK (line_no > 0),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty_ordered INTEGER NOT NULL CHECK (qty_ordered > 0),
    qty_received INTEGER NOT NULL DEFAULT 0 CHECK (qty_received >= 0 AND qty_received <= qty_ordered),
    UNIQUE (po_id, line_no)
);
CREATE INDEX idx_po_lines_po ON purchase_order_lines(po_id);
CREATE INDEX idx_po_lines_product ON purchase_order_lines(product_id);

CREATE TABLE purchase_receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    po_id INTEGER NOT NULL REFERENCES purchase_orders(id),
    idempotency_key TEXT NOT NULL UNIQUE,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_receipts_po ON purchase_receipts(po_id);

CREATE TABLE purchase_receipt_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id INTEGER NOT NULL REFERENCES purchase_receipts(id) ON DELETE CASCADE,
    po_line_id INTEGER NOT NULL REFERENCES purchase_order_lines(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    qty INTEGER NOT NULL CHECK (qty > 0)
);
CREATE INDEX idx_receipt_lines_receipt ON purchase_receipt_lines(receipt_id);
CREATE INDEX idx_receipt_lines_po_line ON purchase_receipt_lines(po_line_id);

-- ============================ SALES ============================
CREATE TABLE sales_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    status TEXT NOT NULL DEFAULT 'DRAFT'
        CHECK (status IN ('DRAFT', 'OPEN', 'FULFILLED', 'CANCELED')),
    due_date TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    canceled_at TEXT,
    cancel_reason TEXT
);
CREATE INDEX idx_so_status ON sales_orders(status);
CREATE INDEX idx_so_customer ON sales_orders(customer_id);

CREATE TABLE sales_order_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES sales_orders(id) ON DELETE CASCADE,
    line_no INTEGER NOT NULL CHECK (line_no > 0),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty_ordered INTEGER NOT NULL CHECK (qty_ordered > 0),
    qty_shipped INTEGER NOT NULL DEFAULT 0 CHECK (qty_shipped >= 0),
    qty_canceled INTEGER NOT NULL DEFAULT 0 CHECK (qty_canceled >= 0),
    CHECK (qty_shipped + qty_canceled <= qty_ordered),
    UNIQUE (order_id, line_no)
);
CREATE INDEX idx_so_lines_order ON sales_order_lines(order_id);
CREATE INDEX idx_so_lines_product ON sales_order_lines(product_id);

-- Active reservation balances per order line and bin. Zero rows are kept as projection
-- tombstones; immutable allocation_events is the audit trail.
CREATE TABLE allocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_line_id INTEGER NOT NULL REFERENCES sales_order_lines(id) ON DELETE CASCADE,
    location_id INTEGER NOT NULL REFERENCES locations(id),
    qty INTEGER NOT NULL DEFAULT 0 CHECK (qty >= 0),
    updated_at TEXT NOT NULL,
    UNIQUE (order_line_id, location_id)
);
CREATE INDEX idx_allocations_location ON allocations(location_id);

CREATE TABLE allocation_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_line_id INTEGER NOT NULL REFERENCES sales_order_lines(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    qty_delta INTEGER NOT NULL CHECK (qty_delta <> 0),
    event_type TEXT NOT NULL CHECK (event_type IN ('ALLOCATE', 'RELEASE', 'SHIP')),
    ref_type TEXT NOT NULL DEFAULT '',
    ref_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_alloc_events_line ON allocation_events(order_line_id);
CREATE INDEX idx_alloc_events_loc ON allocation_events(location_id);

CREATE TABLE shipments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES sales_orders(id),
    idempotency_key TEXT NOT NULL UNIQUE,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_shipments_order ON shipments(order_id);

CREATE TABLE shipment_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,
    order_line_id INTEGER NOT NULL REFERENCES sales_order_lines(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    qty INTEGER NOT NULL CHECK (qty > 0)
);
CREATE INDEX idx_ship_lines_shipment ON shipment_lines(shipment_id);
CREATE INDEX idx_ship_lines_order_line ON shipment_lines(order_line_id);

CREATE TABLE returns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL REFERENCES shipments(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    idempotency_key TEXT NOT NULL UNIQUE,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_returns_shipment ON returns(shipment_id);

CREATE TABLE return_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    return_id INTEGER NOT NULL REFERENCES returns(id) ON DELETE CASCADE,
    shipment_line_id INTEGER NOT NULL REFERENCES shipment_lines(id),
    qty INTEGER NOT NULL CHECK (qty > 0),
    disposition TEXT NOT NULL DEFAULT 'RESTOCK' CHECK (disposition IN ('RESTOCK'))
);
CREATE INDEX idx_return_lines_return ON return_lines(return_id);
CREATE INDEX idx_return_lines_ship_line ON return_lines(shipment_line_id);

-- ============================ FLOOR OPERATIONS ============================
CREATE TABLE stock_transfers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    from_location_id INTEGER NOT NULL REFERENCES locations(id),
    to_location_id INTEGER NOT NULL REFERENCES locations(id),
    qty INTEGER NOT NULL CHECK (qty > 0),
    reason TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    CHECK (from_location_id <> to_location_id)
);
CREATE INDEX idx_transfers_product ON stock_transfers(product_id);

CREATE TABLE stock_adjustments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    qty_delta INTEGER NOT NULL CHECK (qty_delta <> 0),
    reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_adjustments_product ON stock_adjustments(product_id);

-- Immutable physical stock ledger: the authoritative source of on-hand quantities.
CREATE TABLE stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    product_id INTEGER NOT NULL REFERENCES products(id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    movement_type TEXT NOT NULL CHECK (movement_type IN
        ('OPENING', 'RECEIPT', 'SHIPMENT', 'TRANSFER_OUT', 'TRANSFER_IN', 'RETURN', 'ADJUSTMENT')),
    qty_delta INTEGER NOT NULL CHECK (qty_delta <> 0),
    ref_type TEXT NOT NULL,
    ref_id INTEGER,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_movements_product ON stock_movements(product_id, created_at);
CREATE INDEX idx_movements_location ON stock_movements(location_id, created_at);
CREATE INDEX idx_movements_type ON stock_movements(movement_type);
CREATE INDEX idx_movements_ref ON stock_movements(ref_type, ref_id);

-- ============================ AUDIT / SUPPORT ============================
CREATE TABLE order_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_type TEXT NOT NULL CHECK (doc_type IN ('SALES_ORDER', 'PURCHASE_ORDER')),
    doc_id INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_order_events_doc ON order_events(doc_type, doc_id);

CREATE TABLE idempotency_keys (
    scope TEXT NOT NULL,
    key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    status_code INTEGER NOT NULL DEFAULT 200,
    created_at TEXT NOT NULL,
    PRIMARY KEY (scope, key)
);

CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- ============================ IMMUTABILITY / POSTED-HISTORY GUARDS ============================
-- The settings flag 'allow_demo_reset' = '1' is set only inside services.reset_demo's
-- transaction (which first backs up the whole database). It lets that single explicit
-- destructive reset clear history; all normal application paths leave it unset.
CREATE TRIGGER trg_movements_no_update BEFORE UPDATE ON stock_movements
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'stock_movements is append-only'); END;
CREATE TRIGGER trg_movements_no_delete BEFORE DELETE ON stock_movements
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'stock_movements is append-only'); END;

CREATE TRIGGER trg_alloc_events_no_update BEFORE UPDATE ON allocation_events
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'allocation_events is append-only'); END;
CREATE TRIGGER trg_alloc_events_no_delete BEFORE DELETE ON allocation_events
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'allocation_events is append-only'); END;

CREATE TRIGGER trg_order_events_no_update BEFORE UPDATE ON order_events
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'order_events is append-only'); END;
CREATE TRIGGER trg_order_events_no_delete BEFORE DELETE ON order_events
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'order_events is append-only'); END;

CREATE TRIGGER trg_return_lines_no_update BEFORE UPDATE ON return_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'return_lines is append-only'); END;
CREATE TRIGGER trg_return_lines_no_delete BEFORE DELETE ON return_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'return_lines is append-only'); END;

CREATE TRIGGER trg_so_no_delete_posted BEFORE DELETE ON sales_orders
WHEN OLD.status <> 'DRAFT'
 AND COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'posted sales orders cannot be deleted'); END;

CREATE TRIGGER trg_po_no_delete_posted BEFORE DELETE ON purchase_orders
WHEN OLD.status <> 'DRAFT'
 AND COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'posted purchase orders cannot be deleted'); END;

CREATE TRIGGER trg_so_lines_guard_draft_update BEFORE UPDATE ON sales_order_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
 AND (SELECT status FROM sales_orders WHERE id = OLD.order_id) <> 'DRAFT'
 AND (NEW.qty_ordered <> OLD.qty_ordered OR NEW.product_id <> OLD.product_id
      OR NEW.order_id <> OLD.order_id OR NEW.line_no <> OLD.line_no)
BEGIN SELECT RAISE(ABORT, 'posted sales order lines cannot be edited'); END;

CREATE TRIGGER trg_so_lines_guard_draft_delete BEFORE DELETE ON sales_order_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
 AND (SELECT status FROM sales_orders WHERE id = OLD.order_id) NOT IN ('DRAFT')
 AND (SELECT status FROM sales_orders WHERE id = OLD.order_id) IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'posted sales order lines cannot be deleted'); END;

CREATE TRIGGER trg_po_lines_guard_draft_update BEFORE UPDATE ON purchase_order_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
 AND (SELECT status FROM purchase_orders WHERE id = OLD.po_id) <> 'DRAFT'
 AND (NEW.qty_ordered <> OLD.qty_ordered OR NEW.product_id <> OLD.product_id
      OR NEW.po_id <> OLD.po_id OR NEW.line_no <> OLD.line_no)
BEGIN SELECT RAISE(ABORT, 'posted purchase order lines cannot be edited'); END;

CREATE TRIGGER trg_po_lines_guard_draft_delete BEFORE DELETE ON purchase_order_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
 AND (SELECT status FROM purchase_orders WHERE id = OLD.po_id) NOT IN ('DRAFT')
 AND (SELECT status FROM purchase_orders WHERE id = OLD.po_id) IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'posted purchase order lines cannot be deleted'); END;

-- Posted floor documents (receipts, shipments, returns, transfers, adjustments) are the
-- documentary evidence behind movements and allocation events; they are append-only too.
CREATE TRIGGER trg_receipts_no_update BEFORE UPDATE ON purchase_receipts
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'purchase_receipts is append-only'); END;
CREATE TRIGGER trg_receipts_no_delete BEFORE DELETE ON purchase_receipts
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'purchase_receipts is append-only'); END;

CREATE TRIGGER trg_receipt_lines_no_update BEFORE UPDATE ON purchase_receipt_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'purchase_receipt_lines is append-only'); END;
CREATE TRIGGER trg_receipt_lines_no_delete BEFORE DELETE ON purchase_receipt_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'purchase_receipt_lines is append-only'); END;

CREATE TRIGGER trg_shipments_no_update BEFORE UPDATE ON shipments
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'shipments is append-only'); END;
CREATE TRIGGER trg_shipments_no_delete BEFORE DELETE ON shipments
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'shipments is append-only'); END;

CREATE TRIGGER trg_shipment_lines_no_update BEFORE UPDATE ON shipment_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'shipment_lines is append-only'); END;
CREATE TRIGGER trg_shipment_lines_no_delete BEFORE DELETE ON shipment_lines
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'shipment_lines is append-only'); END;

CREATE TRIGGER trg_returns_no_update BEFORE UPDATE ON returns
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'returns is append-only'); END;
CREATE TRIGGER trg_returns_no_delete BEFORE DELETE ON returns
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'returns is append-only'); END;

CREATE TRIGGER trg_transfers_no_update BEFORE UPDATE ON stock_transfers
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'stock_transfers is append-only'); END;
CREATE TRIGGER trg_transfers_no_delete BEFORE DELETE ON stock_transfers
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'stock_transfers is append-only'); END;

CREATE TRIGGER trg_adjustments_no_update BEFORE UPDATE ON stock_adjustments
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'stock_adjustments is append-only'); END;
CREATE TRIGGER trg_adjustments_no_delete BEFORE DELETE ON stock_adjustments
WHEN COALESCE((SELECT value FROM settings WHERE key = 'allow_demo_reset'), '0') <> '1'
BEGIN SELECT RAISE(ABORT, 'stock_adjustments is append-only'); END;
