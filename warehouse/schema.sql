CREATE TABLE product (
    id INTEGER PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    unit TEXT NOT NULL,
    reorder_point INTEGER NOT NULL CHECK (reorder_point >= 0)
) STRICT;

CREATE TABLE bin (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL
) STRICT;

CREATE TABLE party (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('purchase', 'sale')),
    name TEXT NOT NULL COLLATE NOCASE,
    UNIQUE (kind, name),
    UNIQUE (id, kind)
) STRICT;

CREATE TABLE orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('purchase', 'sale')),
    party_id INTEGER NOT NULL,
    reference TEXT NOT NULL,
    due TEXT,
    submitted INTEGER NOT NULL DEFAULT 0 CHECK (submitted IN (0, 1)),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
    created TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (party_id, kind) REFERENCES party (id, kind)
) STRICT;

CREATE TABLE line (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders,
    product_id INTEGER NOT NULL REFERENCES product,
    requested INTEGER NOT NULL CHECK (requested > 0),
    fulfilled INTEGER NOT NULL DEFAULT 0 CHECK (fulfilled >= 0),
    canceled INTEGER NOT NULL DEFAULT 0 CHECK (canceled >= 0),
    CHECK (fulfilled + canceled <= requested),
    UNIQUE (id, product_id),
    UNIQUE (order_id, product_id)
) STRICT;

CREATE TABLE stock (
    product_id INTEGER NOT NULL REFERENCES product,
    bin_id INTEGER NOT NULL REFERENCES bin,
    on_hand INTEGER NOT NULL DEFAULT 0 CHECK (on_hand >= 0),
    reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved BETWEEN 0 AND on_hand),
    PRIMARY KEY (product_id, bin_id)
) STRICT;

CREATE TABLE reservation (
    line_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    bin_id INTEGER NOT NULL,
    qty INTEGER NOT NULL CHECK (qty > 0),
    PRIMARY KEY (line_id, bin_id),
    FOREIGN KEY (line_id, product_id) REFERENCES line (id, product_id),
    FOREIGN KEY (product_id, bin_id) REFERENCES stock (product_id, bin_id)
) STRICT;

CREATE TABLE operation (
    id INTEGER PRIMARY KEY,
    retry_key TEXT NOT NULL UNIQUE,
    request_hash TEXT NOT NULL,
    kind TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    result TEXT NOT NULL
) STRICT;

CREATE TABLE movement (
    id INTEGER PRIMARY KEY,
    operation_id INTEGER NOT NULL REFERENCES operation,
    product_id INTEGER NOT NULL,
    bin_id INTEGER NOT NULL,
    line_id INTEGER,
    on_hand_delta INTEGER NOT NULL DEFAULT 0,
    reserved_delta INTEGER NOT NULL DEFAULT 0,
    fulfilled_delta INTEGER NOT NULL DEFAULT 0 CHECK (fulfilled_delta >= 0),
    shipment_id INTEGER,
    CHECK (on_hand_delta != 0 OR reserved_delta != 0),
    CHECK (line_id IS NOT NULL OR (reserved_delta = 0 AND fulfilled_delta = 0 AND shipment_id IS NULL)),
    CHECK (shipment_id IS NULL OR (on_hand_delta > 0 AND fulfilled_delta = 0 AND reserved_delta = 0)),
    FOREIGN KEY (product_id, bin_id) REFERENCES stock (product_id, bin_id),
    FOREIGN KEY (line_id, product_id) REFERENCES line (id, product_id),
    FOREIGN KEY (shipment_id, line_id, product_id) REFERENCES movement (id, line_id, product_id),
    UNIQUE (id, line_id, product_id)
) STRICT;

CREATE TABLE order_event (
    id INTEGER PRIMARY KEY,
    operation_id INTEGER NOT NULL REFERENCES operation,
    order_id INTEGER NOT NULL REFERENCES orders,
    status TEXT NOT NULL,
    detail TEXT NOT NULL
) STRICT;

CREATE INDEX orders_work ON orders (kind, submitted, due);
CREATE INDEX stock_by_bin ON stock (bin_id, product_id);
CREATE INDEX reservation_by_stock ON reservation (product_id, bin_id);
CREATE INDEX movement_by_stock ON movement (product_id, bin_id);
CREATE INDEX movement_by_line ON movement (line_id, id);
CREATE INDEX movement_by_operation ON movement (operation_id);
CREATE INDEX movement_by_shipment ON movement (shipment_id);
CREATE INDEX event_by_order ON order_event (order_id, id);

CREATE VIEW line_totals AS
SELECT l.*, l.requested - l.fulfilled - l.canceled AS remaining,
       COALESCE((SELECT SUM(r.qty) FROM reservation r WHERE r.line_id = l.id), 0) AS reserved
FROM line l;

CREATE VIEW order_totals AS
SELECT o.*, p.name AS party,
       SUM(l.requested) AS requested, SUM(l.fulfilled) AS fulfilled,
       SUM(l.canceled) AS canceled, SUM(l.remaining) AS remaining, SUM(l.reserved) AS reserved,
       CASE WHEN o.submitted = 0 AND SUM(l.remaining) = 0 THEN 'Canceled'
            WHEN o.submitted = 0 THEN 'Draft'
            WHEN SUM(l.remaining) = 0 AND SUM(l.canceled) > 0 THEN
                CASE WHEN SUM(l.fulfilled) > 0 THEN 'Closed with cancellation' ELSE 'Canceled' END
            WHEN SUM(l.remaining) = 0 THEN CASE o.kind WHEN 'purchase' THEN 'Received' ELSE 'Shipped' END
            WHEN o.kind = 'purchase' AND SUM(l.fulfilled) > 0 THEN 'Partially received'
            WHEN o.kind = 'purchase' THEN 'Awaiting receipt'
            WHEN SUM(l.fulfilled) > 0 THEN 'Partially shipped'
            WHEN SUM(l.reserved) = SUM(l.remaining) THEN 'Ready to ship'
            WHEN SUM(l.reserved) > 0 THEN 'Partially allocated'
            ELSE 'Awaiting allocation'
       END AS status
FROM orders o JOIN party p ON p.id = o.party_id JOIN line_totals l ON l.order_id = o.id
GROUP BY o.id;

CREATE TRIGGER operation_no_update BEFORE UPDATE ON operation
BEGIN SELECT RAISE(ABORT, 'Operations are immutable'); END;
CREATE TRIGGER operation_no_delete BEFORE DELETE ON operation
BEGIN SELECT RAISE(ABORT, 'Operations are immutable'); END;
CREATE TRIGGER movement_no_update BEFORE UPDATE ON movement
BEGIN SELECT RAISE(ABORT, 'Movements are immutable'); END;
CREATE TRIGGER movement_no_delete BEFORE DELETE ON movement
BEGIN SELECT RAISE(ABORT, 'Movements are immutable'); END;
CREATE TRIGGER order_event_no_update BEFORE UPDATE ON order_event
BEGIN SELECT RAISE(ABORT, 'Order history is immutable'); END;
CREATE TRIGGER order_event_no_delete BEFORE DELETE ON order_event
BEGIN SELECT RAISE(ABORT, 'Order history is immutable'); END;
CREATE TRIGGER submitted_header_frozen BEFORE UPDATE ON orders WHEN OLD.submitted = 1
BEGIN SELECT RAISE(ABORT, 'Submitted order headers are immutable'); END;
CREATE TRIGGER submitted_line_frozen BEFORE UPDATE OF order_id, product_id, requested ON line
WHEN (SELECT submitted FROM orders WHERE id = OLD.order_id) = 1
BEGIN SELECT RAISE(ABORT, 'Submitted order line identity and demand are immutable'); END;
CREATE TRIGGER submitted_line_no_insert BEFORE INSERT ON line
WHEN (SELECT submitted FROM orders WHERE id = NEW.order_id) = 1
BEGIN SELECT RAISE(ABORT, 'Submitted order lines cannot be added'); END;
CREATE TRIGGER submitted_line_no_delete BEFORE DELETE ON line
WHEN (SELECT submitted FROM orders WHERE id = OLD.order_id) = 1
BEGIN SELECT RAISE(ABORT, 'Submitted order lines cannot be deleted'); END;

PRAGMA user_version = 1;
