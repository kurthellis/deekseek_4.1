-- Schema version 1.
-- Source of truth for quantities: stock_movements (physical) and reservation_events (commitments).
-- stock and reservations are projections maintained ONLY by the triggers below; their CHECK
-- constraints make an invalid ledger entry abort the whole transaction.

CREATE TABLE products (
  id INTEGER PRIMARY KEY,
  sku TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(sku)) > 0),
  name TEXT NOT NULL CHECK (length(trim(name)) > 0),
  unit TEXT NOT NULL CHECK (length(trim(unit)) > 0),
  reorder_point INTEGER NOT NULL DEFAULT 0 CHECK (typeof(reorder_point) = 'integer' AND reorder_point >= 0)
);
CREATE TABLE locations (
  id INTEGER PRIMARY KEY,
  code TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(code)) > 0),
  description TEXT NOT NULL DEFAULT ''
);
CREATE TABLE suppliers (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(name)) > 0),
  contact TEXT NOT NULL DEFAULT ''
);
CREATE TABLE customers (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(name)) > 0),
  contact TEXT NOT NULL DEFAULT ''
);

-- One row per successfully committed write. The key makes retries safe; every ledger row
-- points back to the operation that posted it.
CREATE TABLE operations (
  id INTEGER PRIMARY KEY,
  idem_key TEXT NOT NULL UNIQUE,
  command TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  request_json TEXT NOT NULL,
  result_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE purchase_orders (
  id INTEGER PRIMARY KEY,
  supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
  state TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft','confirmed')),
  expected_date TEXT,
  note TEXT NOT NULL DEFAULT '',
  version INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE purchase_order_lines (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES purchase_orders(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  ordered INTEGER NOT NULL CHECK (typeof(ordered) = 'integer' AND ordered > 0),
  received INTEGER NOT NULL DEFAULT 0 CHECK (received >= 0),
  cancelled INTEGER NOT NULL DEFAULT 0 CHECK (cancelled >= 0),
  CHECK (received + cancelled <= ordered),
  UNIQUE (id, product_id)
);
CREATE TABLE sales_orders (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(id),
  state TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft','confirmed')),
  due_date TEXT,
  note TEXT NOT NULL DEFAULT '',
  allocation_attempted INTEGER NOT NULL DEFAULT 0,
  version INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE sales_order_lines (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES sales_orders(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  ordered INTEGER NOT NULL CHECK (typeof(ordered) = 'integer' AND ordered > 0),
  reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
  shipped INTEGER NOT NULL DEFAULT 0 CHECK (shipped >= 0),
  cancelled INTEGER NOT NULL DEFAULT 0 CHECK (cancelled >= 0),
  CHECK (reserved + shipped + cancelled <= ordered),
  UNIQUE (id, product_id)
);

CREATE TABLE shipments (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES sales_orders(id),
  operation_id INTEGER NOT NULL REFERENCES operations(id),
  created_at TEXT NOT NULL
);
CREATE TABLE shipment_lines (
  id INTEGER PRIMARY KEY,
  shipment_id INTEGER NOT NULL REFERENCES shipments(id),
  order_line_id INTEGER NOT NULL REFERENCES sales_order_lines(id),
  location_id INTEGER NOT NULL REFERENCES locations(id),
  quantity INTEGER NOT NULL CHECK (quantity > 0),
  returned INTEGER NOT NULL DEFAULT 0 CHECK (returned >= 0 AND returned <= quantity)
);
CREATE TABLE returns (
  id INTEGER PRIMARY KEY,
  shipment_line_id INTEGER NOT NULL REFERENCES shipment_lines(id),
  quantity INTEGER NOT NULL CHECK (typeof(quantity) = 'integer' AND quantity > 0),
  disposition TEXT NOT NULL CHECK (disposition IN ('restock','scrap')),
  location_id INTEGER REFERENCES locations(id),
  reason TEXT NOT NULL,
  operation_id INTEGER NOT NULL REFERENCES operations(id),
  created_at TEXT NOT NULL,
  CHECK ((disposition = 'restock') = (location_id IS NOT NULL))
);

CREATE TABLE stock (
  product_id INTEGER NOT NULL REFERENCES products(id),
  location_id INTEGER NOT NULL REFERENCES locations(id),
  on_hand INTEGER NOT NULL DEFAULT 0,
  reserved INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (product_id, location_id),
  CHECK (on_hand >= 0 AND reserved >= 0 AND reserved <= on_hand)
);
CREATE TABLE reservations (
  order_line_id INTEGER NOT NULL,
  product_id INTEGER NOT NULL,
  location_id INTEGER NOT NULL REFERENCES locations(id),
  quantity INTEGER NOT NULL CHECK (quantity >= 0),
  PRIMARY KEY (order_line_id, location_id),
  FOREIGN KEY (order_line_id, product_id) REFERENCES sales_order_lines(id, product_id)
);

CREATE TABLE stock_movements (
  id INTEGER PRIMARY KEY,
  operation_id INTEGER NOT NULL REFERENCES operations(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  location_id INTEGER NOT NULL REFERENCES locations(id),
  quantity INTEGER NOT NULL CHECK (typeof(quantity) = 'integer' AND quantity <> 0),
  kind TEXT NOT NULL CHECK (kind IN ('opening','receipt','shipment','transfer_out','transfer_in','return','adjustment')),
  reason TEXT NOT NULL DEFAULT '',
  po_line_id INTEGER REFERENCES purchase_order_lines(id),
  so_line_id INTEGER REFERENCES sales_order_lines(id),
  created_at TEXT NOT NULL
);
CREATE TABLE reservation_events (
  id INTEGER PRIMARY KEY,
  operation_id INTEGER NOT NULL REFERENCES operations(id),
  order_line_id INTEGER NOT NULL REFERENCES sales_order_lines(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  location_id INTEGER NOT NULL REFERENCES locations(id),
  quantity INTEGER NOT NULL CHECK (typeof(quantity) = 'integer' AND quantity <> 0),
  kind TEXT NOT NULL CHECK (kind IN ('reserve','release','ship')),
  created_at TEXT NOT NULL
);
CREATE TABLE order_events (
  id INTEGER PRIMARY KEY,
  operation_id INTEGER NOT NULL REFERENCES operations(id),
  order_type TEXT NOT NULL CHECK (order_type IN ('sales','purchase')),
  order_id INTEGER NOT NULL,
  action TEXT NOT NULL,
  status_after TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE INDEX ix_pol_order ON purchase_order_lines(order_id);
CREATE INDEX ix_pol_product ON purchase_order_lines(product_id);
CREATE INDEX ix_mov_po_line ON stock_movements(po_line_id) WHERE po_line_id IS NOT NULL;
CREATE INDEX ix_mov_so_line ON stock_movements(so_line_id) WHERE so_line_id IS NOT NULL;
CREATE INDEX ix_mov_location ON stock_movements(location_id);
CREATE INDEX ix_sol_order ON sales_order_lines(order_id);
CREATE INDEX ix_sol_product ON sales_order_lines(product_id);
CREATE INDEX ix_mov_stock ON stock_movements(product_id, location_id);
CREATE INDEX ix_mov_op ON stock_movements(operation_id);
CREATE INDEX ix_res_events ON reservation_events(order_line_id, location_id);
CREATE INDEX ix_res_events_stock ON reservation_events(product_id, location_id);
CREATE INDEX ix_res_stock ON reservations(product_id, location_id);
CREATE INDEX ix_shipments_order ON shipments(order_id);
CREATE INDEX ix_shipment_lines ON shipment_lines(shipment_id);
CREATE INDEX ix_shipment_lines_order ON shipment_lines(order_line_id);
CREATE INDEX ix_returns_line ON returns(shipment_line_id);
CREATE INDEX ix_order_events ON order_events(order_type, order_id);

CREATE TRIGGER trg_movement_apply AFTER INSERT ON stock_movements BEGIN
  INSERT OR IGNORE INTO stock(product_id, location_id) VALUES (NEW.product_id, NEW.location_id);
  UPDATE stock SET on_hand = on_hand + NEW.quantity
   WHERE product_id = NEW.product_id AND location_id = NEW.location_id;
END;
CREATE TRIGGER trg_reservation_apply AFTER INSERT ON reservation_events BEGIN
  INSERT OR IGNORE INTO stock(product_id, location_id) VALUES (NEW.product_id, NEW.location_id);
  UPDATE stock SET reserved = reserved + NEW.quantity
   WHERE product_id = NEW.product_id AND location_id = NEW.location_id;
  INSERT OR IGNORE INTO reservations(order_line_id, product_id, location_id, quantity)
   VALUES (NEW.order_line_id, NEW.product_id, NEW.location_id, 0);
  UPDATE reservations SET quantity = quantity + NEW.quantity
   WHERE order_line_id = NEW.order_line_id AND location_id = NEW.location_id;
  UPDATE sales_order_lines SET reserved = reserved + NEW.quantity WHERE id = NEW.order_line_id;
END;

-- Posted history is append-only.
CREATE TRIGGER trg_mov_no_update BEFORE UPDATE ON stock_movements BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_mov_no_delete BEFORE DELETE ON stock_movements BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_res_no_update BEFORE UPDATE ON reservation_events BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_res_no_delete BEFORE DELETE ON reservation_events BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_evt_no_update BEFORE UPDATE ON order_events BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_evt_no_delete BEFORE DELETE ON order_events BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_ret_no_update BEFORE UPDATE ON returns BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_ret_no_delete BEFORE DELETE ON returns BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_shp_no_update BEFORE UPDATE ON shipments BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_shp_no_delete BEFORE DELETE ON shipments BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_shl_no_delete BEFORE DELETE ON shipment_lines BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
CREATE TRIGGER trg_shl_frozen BEFORE UPDATE OF shipment_id, order_line_id, location_id, quantity ON shipment_lines
  BEGIN SELECT RAISE(ABORT, 'posted history is immutable'); END;
