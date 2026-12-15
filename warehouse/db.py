"""SQLite schema, versioned migrations and connection policy.

Source of truth: the append-only ledgers (`movement`, `reservation_event`, receipt/shipment/return
documents). The `stock`, `reservation` and quantity columns on order lines are projections that the
service layer updates inside the same transaction as the ledger rows; the reconciliation view
recomputes them from the ledgers and reports any difference without repairing it.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

SCHEMA_VERSION = 1

# Tables of posted history: no UPDATE / DELETE once written (enforced by triggers below).
APPEND_ONLY = ("movement", "reservation_event", "receipt", "receipt_line", "shipment",
               "return_line", "status_history")

MIGRATIONS: dict[int, str] = {
    1: """
CREATE TABLE product(
  id INTEGER PRIMARY KEY,
  sku TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK(length(trim(sku)) > 0),
  name TEXT NOT NULL CHECK(length(trim(name)) > 0),
  unit TEXT NOT NULL DEFAULT 'ea' CHECK(length(trim(unit)) > 0),
  reorder_point INTEGER NOT NULL DEFAULT 0 CHECK(typeof(reorder_point)='integer' AND reorder_point >= 0),
  active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
  created_at TEXT NOT NULL
);
CREATE TABLE location(
  id INTEGER PRIMARY KEY,
  code TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK(length(trim(code)) > 0),
  description TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
);
CREATE TABLE supplier(
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK(length(trim(name)) > 0),
  contact TEXT NOT NULL DEFAULT ''
);
CREATE TABLE customer(
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK(length(trim(name)) > 0),
  contact TEXT NOT NULL DEFAULT ''
);

-- One row per posted business operation (the transaction header). idem_key makes retries safe.
CREATE TABLE op(
  id INTEGER PRIMARY KEY,
  idem_key TEXT UNIQUE,
  kind TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  result TEXT,
  ref_type TEXT,
  ref_id INTEGER,
  summary TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX op_ref ON op(ref_type, ref_id);
CREATE INDEX op_created ON op(created_at);

CREATE TABLE purchase_order(
  id INTEGER PRIMARY KEY,
  number TEXT NOT NULL UNIQUE,
  supplier_id INTEGER NOT NULL REFERENCES supplier(id),
  status TEXT NOT NULL CHECK(status IN ('DRAFT','OPEN','PARTIAL','RECEIVED','CLOSED','CANCELED')),
  expected_date TEXT,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX po_status ON purchase_order(status);
CREATE TABLE po_line(
  id INTEGER PRIMARY KEY,
  po_id INTEGER NOT NULL REFERENCES purchase_order(id),
  line_no INTEGER NOT NULL,
  product_id INTEGER NOT NULL REFERENCES product(id),
  qty_ordered INTEGER NOT NULL CHECK(typeof(qty_ordered)='integer' AND qty_ordered > 0),
  qty_received INTEGER NOT NULL DEFAULT 0 CHECK(qty_received >= 0),
  qty_closed INTEGER NOT NULL DEFAULT 0 CHECK(qty_closed >= 0),
  CHECK(qty_received + qty_closed <= qty_ordered),
  UNIQUE(po_id, line_no),
  UNIQUE(po_id, product_id)
);
CREATE INDEX po_line_product ON po_line(product_id);

CREATE TABLE sales_order(
  id INTEGER PRIMARY KEY,
  number TEXT NOT NULL UNIQUE,
  customer_id INTEGER NOT NULL REFERENCES customer(id),
  status TEXT NOT NULL CHECK(status IN ('DRAFT','OPEN','BACKORDERED','ALLOCATED','PARTIALLY_SHIPPED',
                                        'SHIPPED','CLOSED','CANCELED')),
  allocation_attempted INTEGER NOT NULL DEFAULT 0 CHECK(allocation_attempted IN (0,1)),
  due_date TEXT,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX so_status ON sales_order(status);
CREATE TABLE so_line(
  id INTEGER PRIMARY KEY,
  so_id INTEGER NOT NULL REFERENCES sales_order(id),
  line_no INTEGER NOT NULL,
  product_id INTEGER NOT NULL REFERENCES product(id),
  qty_ordered INTEGER NOT NULL CHECK(typeof(qty_ordered)='integer' AND qty_ordered > 0),
  qty_reserved INTEGER NOT NULL DEFAULT 0 CHECK(qty_reserved >= 0),
  qty_shipped INTEGER NOT NULL DEFAULT 0 CHECK(qty_shipped >= 0),
  qty_canceled INTEGER NOT NULL DEFAULT 0 CHECK(qty_canceled >= 0),
  qty_returned INTEGER NOT NULL DEFAULT 0 CHECK(qty_returned >= 0),
  CHECK(qty_reserved + qty_shipped + qty_canceled <= qty_ordered),
  CHECK(qty_returned <= qty_shipped),
  UNIQUE(so_id, line_no),
  UNIQUE(so_id, product_id)
);
CREATE INDEX so_line_product ON so_line(product_id);

-- Projection: physical and reserved stock per SKU and bin.
CREATE TABLE stock(
  product_id INTEGER NOT NULL REFERENCES product(id),
  location_id INTEGER NOT NULL REFERENCES location(id),
  on_hand INTEGER NOT NULL DEFAULT 0 CHECK(typeof(on_hand)='integer' AND on_hand >= 0),
  reserved INTEGER NOT NULL DEFAULT 0 CHECK(typeof(reserved)='integer' AND reserved >= 0),
  CHECK(reserved <= on_hand),
  PRIMARY KEY(product_id, location_id)
) WITHOUT ROWID;
CREATE INDEX stock_location ON stock(location_id);

-- Current reservation ownership: which order line holds how many units in which bin.
CREATE TABLE reservation(
  so_line_id INTEGER NOT NULL REFERENCES so_line(id),
  location_id INTEGER NOT NULL REFERENCES location(id),
  qty INTEGER NOT NULL CHECK(typeof(qty)='integer' AND qty > 0),
  PRIMARY KEY(so_line_id, location_id)
) WITHOUT ROWID;
CREATE INDEX reservation_location ON reservation(location_id);

-- Ledger of reservation changes (RESERVE +, RELEASE -, CONSUME - at shipment).
CREATE TABLE reservation_event(
  id INTEGER PRIMARY KEY,
  op_id INTEGER NOT NULL REFERENCES op(id),
  so_line_id INTEGER NOT NULL REFERENCES so_line(id),
  location_id INTEGER NOT NULL REFERENCES location(id),
  kind TEXT NOT NULL CHECK(kind IN ('RESERVE','RELEASE','CONSUME')),
  qty INTEGER NOT NULL CHECK(typeof(qty)='integer' AND qty <> 0),
  created_at TEXT NOT NULL
);
CREATE INDEX reservation_event_line ON reservation_event(so_line_id, location_id);

CREATE TABLE receipt(
  id INTEGER PRIMARY KEY,
  op_id INTEGER NOT NULL UNIQUE REFERENCES op(id),
  po_id INTEGER NOT NULL REFERENCES purchase_order(id),
  created_at TEXT NOT NULL
);
CREATE TABLE receipt_line(
  id INTEGER PRIMARY KEY,
  receipt_id INTEGER NOT NULL REFERENCES receipt(id),
  po_line_id INTEGER NOT NULL REFERENCES po_line(id),
  location_id INTEGER NOT NULL REFERENCES location(id),
  qty INTEGER NOT NULL CHECK(typeof(qty)='integer' AND qty > 0)
);
CREATE INDEX receipt_line_po_line ON receipt_line(po_line_id);

CREATE TABLE shipment(
  id INTEGER PRIMARY KEY,
  op_id INTEGER NOT NULL UNIQUE REFERENCES op(id),
  so_id INTEGER NOT NULL REFERENCES sales_order(id),
  created_at TEXT NOT NULL
);
CREATE TABLE shipment_line(
  id INTEGER PRIMARY KEY,
  shipment_id INTEGER NOT NULL REFERENCES shipment(id),
  so_line_id INTEGER NOT NULL REFERENCES so_line(id),
  location_id INTEGER NOT NULL REFERENCES location(id),
  qty INTEGER NOT NULL CHECK(typeof(qty)='integer' AND qty > 0),
  qty_returned INTEGER NOT NULL DEFAULT 0 CHECK(qty_returned >= 0),
  CHECK(qty_returned <= qty)
);
CREATE INDEX shipment_line_so_line ON shipment_line(so_line_id);

CREATE TABLE return_line(
  id INTEGER PRIMARY KEY,
  op_id INTEGER NOT NULL REFERENCES op(id),
  shipment_line_id INTEGER NOT NULL REFERENCES shipment_line(id),
  qty INTEGER NOT NULL CHECK(typeof(qty)='integer' AND qty > 0),
  disposition TEXT NOT NULL CHECK(disposition IN ('RESTOCK','SCRAP')),
  location_id INTEGER REFERENCES location(id),
  reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  CHECK((disposition = 'RESTOCK') = (location_id IS NOT NULL))
);
CREATE INDEX return_line_shipment_line ON return_line(shipment_line_id);

-- Physical stock ledger. Every on_hand change has exactly one row here, traced to its op and document line.
CREATE TABLE movement(
  id INTEGER PRIMARY KEY,
  op_id INTEGER NOT NULL REFERENCES op(id),
  kind TEXT NOT NULL CHECK(kind IN ('OPENING','RECEIPT','SHIPMENT','TRANSFER_OUT','TRANSFER_IN','RETURN','ADJUSTMENT')),
  product_id INTEGER NOT NULL REFERENCES product(id),
  location_id INTEGER NOT NULL REFERENCES location(id),
  qty INTEGER NOT NULL CHECK(typeof(qty)='integer' AND qty <> 0),
  po_line_id INTEGER REFERENCES po_line(id),
  so_line_id INTEGER REFERENCES so_line(id),
  receipt_line_id INTEGER REFERENCES receipt_line(id),
  shipment_line_id INTEGER REFERENCES shipment_line(id),
  return_line_id INTEGER REFERENCES return_line(id),
  reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX movement_product_location ON movement(product_id, location_id);
CREATE INDEX movement_location ON movement(location_id);
CREATE INDEX movement_op ON movement(op_id);
CREATE INDEX movement_so_line ON movement(so_line_id);
CREATE INDEX movement_created ON movement(created_at);

CREATE TABLE status_history(
  id INTEGER PRIMARY KEY,
  entity TEXT NOT NULL CHECK(entity IN ('PO','SO')),
  entity_id INTEGER NOT NULL,
  from_status TEXT,
  to_status TEXT NOT NULL,
  op_id INTEGER NOT NULL REFERENCES op(id),
  created_at TEXT NOT NULL
);
CREATE INDEX status_history_entity ON status_history(entity, entity_id);

CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- Posted history guard rails (defence in depth: the service layer never attempts these).
CREATE TRIGGER op_no_delete BEFORE DELETE ON op BEGIN SELECT RAISE(ABORT, 'op history is append-only'); END;
CREATE TRIGGER op_result_once BEFORE UPDATE ON op
  WHEN OLD.result IS NOT NULL OR NEW.idem_key IS NOT OLD.idem_key OR NEW.kind <> OLD.kind OR NEW.request_hash <> OLD.request_hash
  BEGIN SELECT RAISE(ABORT, 'op history is append-only'); END;
CREATE TRIGGER shipment_line_immutable BEFORE UPDATE ON shipment_line
  WHEN NEW.qty <> OLD.qty OR NEW.so_line_id <> OLD.so_line_id OR NEW.location_id <> OLD.location_id OR NEW.shipment_id <> OLD.shipment_id
  BEGIN SELECT RAISE(ABORT, 'shipment lines are immutable (only qty_returned advances)'); END;
CREATE TRIGGER shipment_line_no_delete BEFORE DELETE ON shipment_line BEGIN SELECT RAISE(ABORT, 'shipment lines are immutable'); END;
CREATE TRIGGER po_line_locked_delete BEFORE DELETE ON po_line
  WHEN (SELECT status FROM purchase_order WHERE id = OLD.po_id) <> 'DRAFT'
  BEGIN SELECT RAISE(ABORT, 'lines of an issued purchase order cannot be deleted'); END;
CREATE TRIGGER so_line_locked_delete BEFORE DELETE ON so_line
  WHEN (SELECT status FROM sales_order WHERE id = OLD.so_id) <> 'DRAFT'
  BEGIN SELECT RAISE(ABORT, 'lines of a confirmed sales order cannot be deleted'); END;
""",
}


def _append_only_triggers() -> str:
    out = []
    for t in APPEND_ONLY:
        out.append(f"CREATE TRIGGER {t}_no_update BEFORE UPDATE ON {t} BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END;")
        out.append(f"CREATE TRIGGER {t}_no_delete BEFORE DELETE ON {t} BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END;")
    return "\n".join(out)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def connect(path: str) -> sqlite3.Connection:
    """One connection per request/thread. Autocommit mode: the service layer issues BEGIN IMMEDIATE itself."""
    conn = sqlite3.connect(path, timeout=15, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.execute("PRAGMA synchronous = FULL")
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations atomically; returns the resulting schema version."""
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"database schema v{version} is newer than this application (v{SCHEMA_VERSION})")
        for v in range(version + 1, SCHEMA_VERSION + 1):
            script = MIGRATIONS[v] + ("\n" + _append_only_triggers() if v == 1 else "")
            for stmt in _split(script):
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version = {v}")
        conn.execute("COMMIT")
        return SCHEMA_VERSION
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _split(script: str):
    """Split a migration script into statements (triggers contain inner semicolons)."""
    buf = ""
    for line in script.splitlines():
        if line.strip().startswith("--") and not buf:
            continue
        buf += line + "\n"
        if sqlite3.complete_statement(buf):
            if buf.strip():
                yield buf
            buf = ""
    if buf.strip():
        yield buf


def drop_all(conn: sqlite3.Connection) -> None:
    """Used only by the confirmed demo reset, inside its own transaction."""
    rows = conn.execute("SELECT type, name FROM sqlite_master WHERE type IN ('table','trigger') AND name NOT LIKE 'sqlite_%'").fetchall()
    for r in rows:
        if r["type"] == "trigger":
            conn.execute(f'DROP TRIGGER IF EXISTS "{r["name"]}"')
    # Reverse creation order drops child tables before their parents, so implicit FK deletes never fail.
    for r in reversed(rows):
        if r["type"] == "table":
            conn.execute(f'DROP TABLE IF EXISTS "{r["name"]}"')
    conn.execute("PRAGMA user_version = 0")
