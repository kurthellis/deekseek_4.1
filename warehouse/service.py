"""SQLite transaction boundary and warehouse commands."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path


SCHEMA_VERSION = 1
SCHEMA = Path(__file__).with_name("schema.sql")
MAX_QTY = 1_000_000_000
CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
KEY = re.compile(r"[A-Za-z0-9._:-]{8,128}")


class Rejected(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def encoded(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def quantity(value, label="Quantity", *, minimum=1, maximum=MAX_QTY):
    if type(value) is not int or not minimum <= value <= maximum:
        raise Rejected(f"{label} must be an integer from {minimum:,} to {maximum:,}.")
    return value


def identifier(value, label):
    return quantity(value, label, maximum=2**63 - 1)


def word(value, label, limit=100, optional=False):
    if value is None and optional:
        return ""
    if not isinstance(value, str):
        raise Rejected(f"{label} is required.")
    value = value.strip()
    if (not value and not optional) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise Rejected(f"Enter a valid {label.lower()} of up to {limit} characters.")
    return value


def code(value, label):
    if not isinstance(value, str) or not CODE.fullmatch(value.strip()):
        raise Rejected(f"{label} must be 1–40 letters, digits, dots, underscores or dashes.")
    return value.strip().upper()


def due_date(value):
    if value in ("", None):
        return None
    try:
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise Rejected("Enter a valid due date in YYYY-MM-DD format.") from None


def items(body, field="lines"):
    rows = body.get(field)
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100 or not all(isinstance(r, dict) for r in rows):
        raise Rejected(f"Provide between 1 and 100 entries in {field}.")
    return rows


def find(db, query, args, label):
    row = db.execute(query, args).fetchone()
    if row is None:
        raise Rejected(f"{label} does not exist.", 404)
    return row


def rows(db, query, args=()):
    return [dict(row) for row in db.execute(query, args)]


class Warehouse:
    def __init__(self, path, demo=False):
        self.path = Path(path)
        self.demo = demo

    def connect(self):
        db = sqlite3.connect(self.path, timeout=8, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA synchronous = FULL")
        return db

    def initialize(self, *, reset=False):
        if reset and not self.demo:
            raise ValueError("Only the demo database can be reset.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode = WAL")
            if reset:
                db.execute("PRAGMA foreign_keys = OFF")
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == SCHEMA_VERSION and not reset:
                return
            if version not in (0, SCHEMA_VERSION):
                raise RuntimeError(f"Unsupported warehouse database schema version {version}.")
            if version and reset:
                for view in ("order_totals", "line_totals"):
                    db.execute(f"DROP VIEW {view}")
                for table in ("order_event", "movement", "reservation", "stock", "line", "orders", "operation",
                              "party", "bin", "product"):
                    db.execute(f"DROP TABLE {table}")
            statement = ""
            for line in SCHEMA.read_text(encoding="utf-8").splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if self.demo:
                self._seed(db)
            if reset and db.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("The new demo database failed its foreign key check.")

    def _seed(self, db):
        db.execute("INSERT INTO product VALUES (1, 'W-100', 'Widget', 'ea', 20), (2, 'G-200', 'Gasket', 'ea', 10)")
        db.execute("INSERT INTO bin VALUES (1, 'A-01', 'Aisle A'), (2, 'B-01', 'Aisle B')")
        db.execute("""INSERT INTO party VALUES
                   (1, 'purchase', 'Harbor Parts Supply'),
                   (2, 'sale', 'Northline Repair'), (3, 'sale', 'Lakeside Assembly')""")
        db.execute("INSERT INTO operation (id,retry_key,request_hash,kind,reason,result) VALUES (1,?,?,?,?,?)",
                   ("opening-fixture-v1", "fixture-v1", "opening", "WAREHOUSE-001 fixture", "{}"))
        for product, bin_id, qty in ((1, 1, 60), (1, 2, 40), (2, 1, 20)):
            self._move(db, 1, product, bin_id, hand=qty)

    def command(self, body, retry_key):
        if not isinstance(body, dict):
            raise Rejected("Send a JSON object.")
        if not isinstance(retry_key, str) or not KEY.fullmatch(retry_key):
            raise Rejected("A valid Idempotency-Key is required.")
        action = body.get("action")
        handler = self._handlers.get(action) if isinstance(action, str) else None
        if handler is None:
            raise Rejected("Unknown warehouse action.")
        digest = hashlib.sha256(encoded(body).encode("ascii")).hexdigest()
        try:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute("SELECT * FROM operation WHERE retry_key = ?", (retry_key,)).fetchone()
                if previous:
                    if previous["request_hash"] != digest:
                        raise Rejected("This retry key belongs to a different request.", 409)
                    return json.loads(previous["result"]), True
                reason = word(body.get("reason"), "Reason", 240, optional=action not in {
                    "adjust", "cancel", "transfer", "return"
                })
                # The writer lock makes this ID exclusive until the operation and result commit.
                db.execute("PRAGMA defer_foreign_keys = ON")
                op = db.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM operation").fetchone()[0]
                result = {"operation_id": op, **handler(self, db, op, body)}
                db.execute("INSERT INTO operation (id,retry_key,request_hash,kind,reason,result) VALUES (?,?,?,?,?,?)",
                           (op, retry_key, digest, action, reason, encoded(result)))
                return result, False
        except sqlite3.IntegrityError as error:
            if "UNIQUE constraint failed" in str(error):
                raise Rejected("That SKU, bin code or partner already exists.", 409) from None
            raise

    def _master(self, db, op, body):
        name = word(body.get("name"), "Name")
        kind = body.get("kind")
        master_id = body.get("id")
        if master_id is not None:
            master_id = identifier(master_id, "Record ID")
        if kind == "product":
            unit = word(body.get("unit"), "Unit", 24)
            point = quantity(body.get("reorder_point"), "Reorder point", minimum=0)
            if master_id is None:
                master_id = db.execute("INSERT INTO product (sku,name,unit,reorder_point) VALUES (?,?,?,?)",
                                       (code(body.get("sku"), "SKU"), name, unit, point)).lastrowid
            else:
                product = find(db, "SELECT unit FROM product WHERE id=?", (master_id,), "Product")
                if unit != product["unit"] and db.execute("""SELECT EXISTS (
                    SELECT 1 FROM stock WHERE product_id=?
                    UNION ALL
                    SELECT 1 FROM line l JOIN orders o ON o.id=l.order_id WHERE l.product_id=? AND o.submitted=1
                )""", (master_id, master_id)).fetchone()[0]:
                    raise Rejected("The unit of measure is fixed once the product has posted activity.", 409)
                db.execute("UPDATE product SET name=?, unit=?, reorder_point=? WHERE id=?",
                           (name, unit, point, master_id))
        elif kind == "bin":
            if master_id is None:
                master_id = db.execute("INSERT INTO bin (code,name) VALUES (?,?)",
                                       (code(body.get("code"), "Bin code"), name)).lastrowid
            else:
                find(db, "SELECT 1 FROM bin WHERE id=?", (master_id,), "Bin")
                db.execute("UPDATE bin SET name=? WHERE id=?", (name, master_id))
        elif kind in ("purchase", "sale"):
            if master_id is None:
                master_id = db.execute("INSERT INTO party (kind,name) VALUES (?,?)", (kind, name)).lastrowid
            else:
                find(db, "SELECT 1 FROM party WHERE id=? AND kind=?", (master_id, kind), "Partner")
                db.execute("UPDATE party SET name=? WHERE id=?", (name, master_id))
        else:
            raise Rejected("Unknown master data type.")
        return {"id": master_id}

    def _order(self, db, body, kind=None, active=True):
        order_id = identifier(body.get("order_id"), "Order ID")
        order = find(db, "SELECT * FROM order_totals WHERE id=?", (order_id,), "Order")
        if kind and order["kind"] != kind:
            raise Rejected("This action does not apply to that order type.")
        if active and (not order["submitted"] or not order["remaining"]):
            raise Rejected("This operation requires an open order with remaining units.", 409)
        return order

    def _line(self, db, order, item):
        return find(db, "SELECT * FROM line_totals WHERE id=? AND order_id=?",
                    (identifier(item.get("line_id"), "Order line ID"), order["id"]), "Order line")

    def _event(self, db, op, order_id, detail):
        status = db.execute("SELECT status FROM order_totals WHERE id=?", (order_id,)).fetchone()["status"]
        db.execute("INSERT INTO order_event (operation_id,order_id,status,detail) VALUES (?,?,?,?)",
                   (op, order_id, status, encoded(detail)))
        return {"order_id": order_id, "status": status}

    def _revision(self, order, body):
        revision = identifier(body.get("revision"), "Draft revision")
        if revision != order["revision"]:
            raise Rejected("This draft changed. Refresh it before trying again.", 409)

    def _draft(self, db, op, body):
        kind = body.get("kind")
        if kind not in ("purchase", "sale"):
            raise Rejected("Select a purchase or sales order.")
        party = identifier(body.get("party_id"), "Partner")
        find(db, "SELECT 1 FROM party WHERE id=? AND kind=?", (party, kind), "Suitable partner")
        reference = word(body.get("reference"), "Reference", optional=True)
        due = due_date(body.get("due"))
        planned = {}
        for item in items(body):
            product = identifier(item.get("product_id"), "Product")
            find(db, "SELECT 1 FROM product WHERE id=?", (product,), "Product")
            if product in planned:
                raise Rejected("Include each SKU only once per order.")
            planned[product] = quantity(item.get("qty"))
        if body.get("order_id") is None:
            order_id = db.execute("INSERT INTO orders (kind,party_id,reference,due) VALUES (?,?,?,?)",
                                  (kind, party, reference, due)).lastrowid
        else:
            order = self._order(db, body, kind, active=False)
            if order["status"] != "Draft":
                raise Rejected("Only active drafts can be edited.", 409)
            self._revision(order, body)
            order_id = order["id"]
            db.execute("UPDATE orders SET party_id=?,reference=?,due=?,revision=revision+1 WHERE id=?",
                       (party, reference, due, order_id))
            db.execute("DELETE FROM line WHERE order_id=?", (order_id,))
        db.executemany("INSERT INTO line (order_id,product_id,requested) VALUES (?,?,?)",
                       [(order_id, product, qty) for product, qty in planned.items()])
        return self._event(db, op, order_id, {
            "partner_id": party, "reference": reference, "due": due, "requested_by_product": planned
        })

    def _submit(self, db, op, body):
        order = self._order(db, body, active=False)
        if order["status"] != "Draft":
            raise Rejected("Only an active draft can be opened.", 409)
        self._revision(order, body)
        db.execute("UPDATE orders SET submitted=1 WHERE id=?", (order["id"],))
        return self._event(db, op, order["id"], {})

    def _move(self, db, op, product, bin_id, *, hand=0, reserved=0, line=None, fulfilled=0, shipment=None):
        db.execute("INSERT OR IGNORE INTO stock (product_id,bin_id) VALUES (?,?)", (product, bin_id))
        balance = db.execute("SELECT on_hand,reserved FROM stock WHERE product_id=? AND bin_id=?",
                             (product, bin_id)).fetchone()
        if not 0 <= balance["reserved"] + reserved <= balance["on_hand"] + hand:
            raise Rejected("There is insufficient available stock at that bin.", 409)
        db.execute("UPDATE stock SET on_hand=on_hand+?,reserved=reserved+? WHERE product_id=? AND bin_id=?",
                   (hand, reserved, product, bin_id))
        return db.execute("""INSERT INTO movement
            (operation_id,product_id,bin_id,line_id,on_hand_delta,reserved_delta,fulfilled_delta,shipment_id)
            VALUES (?,?,?,?,?,?,?,?)""", (op, product, bin_id, line, hand, reserved, fulfilled, shipment)).lastrowid

    def _location(self, db, value):
        bin_id = identifier(value, "Storage bin")
        find(db, "SELECT 1 FROM bin WHERE id=?", (bin_id,), "Bin")
        return bin_id

    def _receive(self, db, op, body):
        order = self._order(db, body, "purchase")
        seen = set()
        for item in items(body):
            line = self._line(db, order, item)
            bin_id = self._location(db, item.get("bin_id"))
            qty = quantity(item.get("qty"))
            key = (line["id"], bin_id)
            if key in seen:
                raise Rejected("Combine quantities for the same purchase line and bin.")
            seen.add(key)
            if qty > line["remaining"]:
                raise Rejected("Receipt exceeds the outstanding purchase quantity.", 409)
            self._move(db, op, line["product_id"], bin_id, hand=qty, line=line["id"], fulfilled=qty)
            db.execute("UPDATE line SET fulfilled=fulfilled+? WHERE id=?", (qty, line["id"]))
        return self._event(db, op, order["id"], {})

    def _allocate(self, db, op, body):
        order = self._order(db, body, "sale")
        allocated = 0
        for line in db.execute("SELECT * FROM line_totals WHERE order_id=? ORDER BY id", (order["id"],)).fetchall():
            needed = line["remaining"] - line["reserved"]
            if needed <= 0:
                continue
            stock = db.execute("""SELECT s.*, s.on_hand-s.reserved AS available
                FROM stock s JOIN bin b ON b.id=s.bin_id
                WHERE s.product_id=? AND s.on_hand>s.reserved ORDER BY b.code""", (line["product_id"],)).fetchall()
            for bin_stock in stock:
                qty = min(needed, bin_stock["available"])
                if not qty:
                    break
                bin_id = bin_stock["bin_id"]
                self._move(db, op, line["product_id"], bin_id, reserved=qty, line=line["id"])
                db.execute("""INSERT INTO reservation (line_id,product_id,bin_id,qty) VALUES (?,?,?,?)
                    ON CONFLICT (line_id,bin_id) DO UPDATE SET qty=reservation.qty+excluded.qty""",
                           (line["id"], line["product_id"], bin_id, qty))
                needed -= qty
                allocated += qty
        if not allocated:
            raise Rejected("No new units can be reserved for this order.", 409)
        return {**self._event(db, op, order["id"], {"allocated": allocated}), "allocated": allocated}

    def _release(self, db, op, reservation, qty, *, shipping=False):
        line = reservation["line_id"]
        bin_id = reservation["bin_id"]
        args = (line, bin_id)
        if qty == reservation["qty"]:
            db.execute("DELETE FROM reservation WHERE line_id=? AND bin_id=?", args)
        else:
            db.execute("UPDATE reservation SET qty=qty-? WHERE line_id=? AND bin_id=?", (qty, *args))
        return self._move(db, op, reservation["product_id"], bin_id, hand=-qty if shipping else 0,
                          reserved=-qty, line=line, fulfilled=qty if shipping else 0)

    def _ship(self, db, op, body):
        order = self._order(db, body, "sale")
        shipments = []
        seen = set()
        for item in items(body):
            line = self._line(db, order, item)
            bin_id = item.get("bin_id")
            if bin_id is not None:
                bin_id = self._location(db, bin_id)
            key = (line["id"], bin_id)
            if key in seen:
                raise Rejected("Combine quantities for the same shipping line and bin.")
            seen.add(key)
            qty = quantity(item.get("qty"))
            reservations = db.execute("""SELECT r.* FROM reservation r JOIN bin b ON b.id=r.bin_id
                WHERE r.line_id=? AND (? IS NULL OR r.bin_id=?) ORDER BY b.code""",
                                      (line["id"], bin_id, bin_id)).fetchall()
            if qty > sum(r["qty"] for r in reservations):
                raise Rejected("Shipment exceeds the units reserved for that line or bin.", 409)
            needed = qty
            for reservation in reservations:
                if not needed:
                    break
                picked = min(needed, reservation["qty"])
                shipments.append(self._release(db, op, reservation, picked, shipping=True))
                needed -= picked
            db.execute("UPDATE line SET fulfilled=fulfilled+? WHERE id=?", (qty, line["id"]))
        return {**self._event(db, op, order["id"], {}), "shipments": shipments}

    def _cancel(self, db, op, body):
        order = self._order(db, body, active=False)
        if not order["remaining"]:
            raise Rejected("There are no unfulfilled units to cancel.", 409)
        changes = {}
        lines = db.execute("SELECT * FROM line_totals WHERE order_id=? AND remaining>0", (order["id"],)).fetchall()
        for line in lines:
            for reservation in db.execute("SELECT * FROM reservation WHERE line_id=?", (line["id"],)).fetchall():
                self._release(db, op, reservation, reservation["qty"])
            db.execute("UPDATE line SET canceled=canceled+? WHERE id=?", (line["remaining"], line["id"]))
            changes[line["id"]] = line["remaining"]
        return self._event(db, op, order["id"], {"canceled_by_line": changes})

    def _return(self, db, op, body):
        order = self._order(db, body, "sale", active=False)
        returned = []
        seen = set()
        for item in items(body):
            shipment = identifier(item.get("shipment_id"), "Shipment movement ID")
            bin_id = self._location(db, item.get("bin_id"))
            qty = quantity(item.get("qty"))
            if (shipment, bin_id) in seen:
                raise Rejected("Combine returns for the same shipment movement and destination bin.")
            seen.add((shipment, bin_id))
            original = find(db, """SELECT m.*, -m.on_hand_delta - COALESCE((
                SELECT SUM(r.on_hand_delta) FROM movement r WHERE r.shipment_id=m.id), 0) AS returnable
                FROM movement m JOIN operation o ON o.id=m.operation_id JOIN line l ON l.id=m.line_id
                WHERE m.id=? AND o.kind='ship' AND l.order_id=?""", (shipment, order["id"]), "Shipment movement")
            if qty > original["returnable"]:
                raise Rejected("Return exceeds the remaining returnable shipment quantity.", 409)
            returned.append(self._move(db, op, original["product_id"], bin_id, hand=qty, line=original["line_id"],
                                       shipment=shipment))
        return {**self._event(db, op, order["id"], {"returned_movements": returned}), "returns": returned}

    def _stock_change(self, db, op, body):
        product = identifier(body.get("product_id"), "Product")
        find(db, "SELECT 1 FROM product WHERE id=?", (product,), "Product")
        source = self._location(db, body.get("bin_id"))
        if body["action"] == "transfer":
            destination = self._location(db, body.get("to_bin_id"))
            if source == destination:
                raise Rejected("Choose two different bins for a transfer.")
            qty = quantity(body.get("qty"))
            self._move(db, op, product, source, hand=-qty)
            self._move(db, op, product, destination, hand=qty)
        else:
            delta = quantity(body.get("qty"), "Adjustment", minimum=-MAX_QTY)
            if delta == 0:
                raise Rejected("An adjustment must change the quantity.")
            self._move(db, op, product, source, hand=delta)
        return {}

    _handlers = {
        "master": _master, "draft": _draft, "submit": _submit, "allocate": _allocate,
        "receive": _receive, "ship": _ship, "cancel": _cancel, "return": _return,
        "adjust": _stock_change, "transfer": _stock_change,
    }
