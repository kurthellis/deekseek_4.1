"""Authoritative write path. Every state change goes through `Warehouse.execute`, which

* opens a fresh connection and takes SQLite's write lock up front (BEGIN IMMEDIATE), so availability
  checks and the writes that depend on them are serialized across threads *and* processes;
* records one `op` row (transaction header) carrying the caller's idempotency key and a hash of the
  request; a retry with the same key returns the stored result without posting anything again, and a
  reuse of the key for a different request is rejected (409);
* rolls back everything (including the op row) on any error, so invalid operations leave no trace.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Callable

from . import db


class DomainError(Exception):
    status = 400

    def __init__(self, message: str, code: str = "invalid", status: int | None = None):
        super().__init__(message)
        self.code = code
        if status is not None:
            self.status = status


class NotFound(DomainError):
    status = 404

    def __init__(self, message: str):
        super().__init__(message, "not_found", 404)


class Conflict(DomainError):
    status = 409

    def __init__(self, message: str, code: str = "conflict"):
        super().__init__(message, code, 409)


# ----------------------------------------------------------------------------------------------- helpers

def _int(value: Any, field: str, minimum: int = 1) -> int:
    if isinstance(value, bool):
        raise DomainError(f"{field} must be a whole number")
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        value = int(value.strip())
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int):
        raise DomainError(f"{field} must be a whole number of units")
    if value < minimum:
        raise DomainError(f"{field} must be at least {minimum}")
    return value


def _text(value: Any, field: str, required: bool = True, max_len: int = 200) -> str:
    s = "" if value is None else str(value).strip()
    if required and not s:
        raise DomainError(f"{field} is required")
    if len(s) > max_len:
        raise DomainError(f"{field} is too long (max {max_len})")
    return s


def _date(value: Any, field: str) -> str | None:
    s = _text(value, field, required=False, max_len=10)
    if not s:
        return None
    import datetime as _dt
    try:
        _dt.date.fromisoformat(s)
    except ValueError:
        raise DomainError(f"{field} must be a date (YYYY-MM-DD)")
    return s


def _one(conn, sql, args, what):
    row = conn.execute(sql, args).fetchone()
    if row is None:
        raise NotFound(f"{what} not found")
    return row


def _id(value, field):
    return _int(value, field, minimum=1)


def _product(conn, pid):
    return _one(conn, "SELECT * FROM product WHERE id=?", (_id(pid, "product"),), "Product")


def _location(conn, lid):
    return _one(conn, "SELECT * FROM location WHERE id=?", (_id(lid, "location"),), "Location")


def _stock_row(conn, product_id, location_id):
    row = conn.execute("SELECT on_hand, reserved FROM stock WHERE product_id=? AND location_id=?",
                       (product_id, location_id)).fetchone()
    return (row["on_hand"], row["reserved"]) if row else (0, 0)


def _change_stock(conn, product_id, location_id, d_on_hand=0, d_reserved=0):
    conn.execute("INSERT INTO stock(product_id, location_id) VALUES(?,?) ON CONFLICT DO NOTHING",
                 (product_id, location_id))
    conn.execute("UPDATE stock SET on_hand = on_hand + ?, reserved = reserved + ? WHERE product_id=? AND location_id=?",
                 (d_on_hand, d_reserved, product_id, location_id))


def _movement(conn, op_id, kind, product_id, location_id, qty, **refs):
    cols = ["op_id", "kind", "product_id", "location_id", "qty", "created_at"]
    vals = [op_id, kind, product_id, location_id, qty, db.now()]
    for k in ("po_line_id", "so_line_id", "receipt_line_id", "shipment_line_id", "return_line_id", "reason"):
        if refs.get(k) is not None:
            cols.append(k)
            vals.append(refs[k])
    conn.execute(f"INSERT INTO movement({','.join(cols)}) VALUES({','.join('?' * len(vals))})", vals)
    _change_stock(conn, product_id, location_id, d_on_hand=qty)


def _reserve_change(conn, op_id, so_line_id, product_id, location_id, qty, kind):
    """Change reservation ownership by qty (+/-) and keep stock.reserved and so_line.qty_reserved in step."""
    conn.execute("INSERT INTO reservation_event(op_id, so_line_id, location_id, kind, qty, created_at) VALUES(?,?,?,?,?,?)",
                 (op_id, so_line_id, location_id, kind, qty, db.now()))
    cur = conn.execute("SELECT qty FROM reservation WHERE so_line_id=? AND location_id=?", (so_line_id, location_id)).fetchone()
    new = (cur["qty"] if cur else 0) + qty
    if new < 0:
        raise DomainError("reservation would become negative", "invariant")
    if new == 0:
        conn.execute("DELETE FROM reservation WHERE so_line_id=? AND location_id=?", (so_line_id, location_id))
    elif cur:
        conn.execute("UPDATE reservation SET qty=? WHERE so_line_id=? AND location_id=?", (new, so_line_id, location_id))
    else:
        conn.execute("INSERT INTO reservation(so_line_id, location_id, qty) VALUES(?,?,?)", (so_line_id, location_id, new))
    _change_stock(conn, product_id, location_id, d_reserved=qty)
    conn.execute("UPDATE so_line SET qty_reserved = qty_reserved + ? WHERE id=?", (qty, so_line_id))


def derive_so_status(conn, so_id) -> str:
    so = conn.execute("SELECT status, allocation_attempted FROM sales_order WHERE id=?", (so_id,)).fetchone()
    t = conn.execute("""SELECT COALESCE(SUM(qty_ordered),0) o, COALESCE(SUM(qty_reserved),0) r,
                               COALESCE(SUM(qty_shipped),0) s, COALESCE(SUM(qty_canceled),0) c
                        FROM so_line WHERE so_id=?""", (so_id,)).fetchone()
    open_qty = t["o"] - t["s"] - t["c"]
    if t["o"] > 0 and open_qty == 0:
        if t["s"] == 0:
            return "CANCELED"
        return "SHIPPED" if t["c"] == 0 else "CLOSED"
    if so["status"] == "DRAFT":
        return "DRAFT"
    if t["o"] == 0:
        return so["status"]
    unreserved = open_qty - t["r"]
    if unreserved > 0:
        return "BACKORDERED" if so["allocation_attempted"] else ("PARTIALLY_SHIPPED" if t["s"] else "OPEN")
    return "PARTIALLY_SHIPPED" if t["s"] else "ALLOCATED"


def derive_po_status(conn, po_id) -> str:
    po = conn.execute("SELECT status FROM purchase_order WHERE id=?", (po_id,)).fetchone()
    if po["status"] in ("DRAFT", "CANCELED"):
        return po["status"]
    t = conn.execute("""SELECT COALESCE(SUM(qty_ordered),0) o, COALESCE(SUM(qty_received),0) r, COALESCE(SUM(qty_closed),0) c
                        FROM po_line WHERE po_id=?""", (po_id,)).fetchone()
    if t["r"] + t["c"] >= t["o"]:
        return "CLOSED" if t["c"] > 0 else "RECEIVED"
    return "PARTIAL" if t["r"] > 0 else "OPEN"


def _set_status(conn, entity, entity_id, new_status, op_id):
    table = "purchase_order" if entity == "PO" else "sales_order"
    old = conn.execute(f"SELECT status FROM {table} WHERE id=?", (entity_id,)).fetchone()["status"]
    if old != new_status:
        conn.execute(f"UPDATE {table} SET status=?, updated_at=? WHERE id=?", (new_status, db.now(), entity_id))
        conn.execute("INSERT INTO status_history(entity, entity_id, from_status, to_status, op_id, created_at) VALUES(?,?,?,?,?,?)",
                     (entity, entity_id, old, new_status, op_id, db.now()))
    else:
        conn.execute(f"UPDATE {table} SET updated_at=? WHERE id=?", (db.now(), entity_id))


def _refresh_so(conn, so_id, op_id):
    _set_status(conn, "SO", so_id, derive_so_status(conn, so_id), op_id)


def _refresh_po(conn, po_id, op_id):
    _set_status(conn, "PO", po_id, derive_po_status(conn, po_id), op_id)


def _next_number(conn, table, prefix):
    n = conn.execute(f"SELECT COALESCE(MAX(id),0)+1 FROM {table}").fetchone()[0]
    return f"{prefix}-{n:05d}"


def _lines(payload, required=True):
    lines = payload.get("lines")
    if lines is None and not required:
        return None
    if not isinstance(lines, list) or (required and not lines):
        raise DomainError("at least one line is required")
    if len(lines) > 200:
        raise DomainError("too many lines")
    for l in lines:
        if not isinstance(l, dict):
            raise DomainError("each line must be an object")
    return lines


# ----------------------------------------------------------------------------------------------- service

class Warehouse:
    def __init__(self, path: str):
        self.path = path
        conn = db.connect(path)
        try:
            db.migrate(conn)
        finally:
            conn.close()
        # Test hook: called between lines of multi-line operations to simulate a crash mid-transaction.
        self.fault_hook: Callable[[str, int], None] | None = None

    def connect(self) -> sqlite3.Connection:
        return db.connect(self.path)

    # .......................................................................................... execute
    def execute(self, kind: str, payload: dict, idem_key: str | None, fn, ref=None) -> dict:
        if not isinstance(payload, dict):
            raise DomainError("request body must be a JSON object")
        if idem_key is not None:
            idem_key = str(idem_key).strip()
            if not idem_key or len(idem_key) > 120:
                raise DomainError("Idempotency-Key must be 1-120 characters")
        request_hash = hashlib.sha256(json.dumps([kind, ref, payload], sort_keys=True, default=str).encode()).hexdigest()
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if idem_key:
                    prior = conn.execute("SELECT id, kind, request_hash, result FROM op WHERE idem_key=?", (idem_key,)).fetchone()
                    if prior is not None:
                        conn.execute("ROLLBACK")
                        if prior["request_hash"] != request_hash:
                            raise Conflict("This Idempotency-Key was already used for a different request", "idempotency_mismatch")
                        result = json.loads(prior["result"])
                        result["replayed"] = True
                        return result
                cur = conn.execute("INSERT INTO op(idem_key, kind, request_hash, created_at) VALUES(?,?,?,?)",
                                   (idem_key, kind, request_hash, db.now()))
                op_id = cur.lastrowid
                result = fn(conn, op_id, payload) if ref is None else fn(conn, op_id, ref, payload)
                result = dict(result or {})
                summary = str(result.pop("_summary", ""))[:300]
                ref_type, ref_id = result.pop("_ref_type", None), result.pop("_ref_id", None)
                result["op_id"] = op_id
                result["summary"] = summary
                conn.execute("UPDATE op SET result=?, summary=?, ref_type=?, ref_id=? WHERE id=?",
                             (json.dumps(result, default=str), summary, ref_type, ref_id, op_id))
                conn.execute("COMMIT")
                result["replayed"] = False
                return result
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        except sqlite3.IntegrityError as e:
            raise Conflict(f"Rejected by database constraint: {e}", "constraint")
        finally:
            conn.close()

    def _fault(self, stage, index):
        if self.fault_hook:
            self.fault_hook(stage, index)

    # .......................................................................................... master data
    def create_product(self, payload, key=None):
        def fn(conn, op_id, p):
            sku = _text(p.get("sku"), "SKU", max_len=40).upper()
            name = _text(p.get("name"), "Name")
            unit = _text(p.get("unit") or "ea", "Unit", max_len=12)
            rp = _int(p.get("reorder_point", 0), "Reorder point", 0)
            if conn.execute("SELECT 1 FROM product WHERE sku=?", (sku,)).fetchone():
                raise Conflict(f"SKU {sku} already exists", "duplicate")
            pid = conn.execute("INSERT INTO product(sku,name,unit,reorder_point,created_at) VALUES(?,?,?,?,?)",
                               (sku, name, unit, rp, db.now())).lastrowid
            return {"id": pid, "_summary": f"Created product {sku}", "_ref_type": "product", "_ref_id": pid}
        return self.execute("PRODUCT_CREATE", payload, key, fn)

    def update_product(self, pid, payload, key=None):
        def fn(conn, op_id, pid, p):
            prod = _product(conn, pid)
            name = _text(p.get("name", prod["name"]), "Name")
            unit = _text(p.get("unit", prod["unit"]), "Unit", max_len=12)
            rp = _int(p.get("reorder_point", prod["reorder_point"]), "Reorder point", 0)
            active = 1 if p.get("active", bool(prod["active"])) else 0
            conn.execute("UPDATE product SET name=?, unit=?, reorder_point=?, active=? WHERE id=?", (name, unit, rp, active, prod["id"]))
            return {"id": prod["id"], "_summary": f"Edited product {prod['sku']}", "_ref_type": "product", "_ref_id": prod["id"]}
        return self.execute("PRODUCT_UPDATE", payload, key, fn, ref=pid)

    def create_location(self, payload, key=None):
        def fn(conn, op_id, p):
            code = _text(p.get("code"), "Bin code", max_len=20).upper()
            if conn.execute("SELECT 1 FROM location WHERE code=?", (code,)).fetchone():
                raise Conflict(f"Bin {code} already exists", "duplicate")
            lid = conn.execute("INSERT INTO location(code, description) VALUES(?,?)",
                               (code, _text(p.get("description"), "Description", required=False))).lastrowid
            return {"id": lid, "_summary": f"Created bin {code}", "_ref_type": "location", "_ref_id": lid}
        return self.execute("LOCATION_CREATE", payload, key, fn)

    def create_party(self, table, payload, key=None):
        assert table in ("supplier", "customer")
        def fn(conn, op_id, p):
            name = _text(p.get("name"), "Name")
            if conn.execute(f"SELECT 1 FROM {table} WHERE name=?", (name,)).fetchone():
                raise Conflict(f"{table.title()} {name} already exists", "duplicate")
            rid = conn.execute(f"INSERT INTO {table}(name, contact) VALUES(?,?)",
                               (name, _text(p.get("contact"), "Contact", required=False))).lastrowid
            return {"id": rid, "_summary": f"Created {table} {name}", "_ref_type": table, "_ref_id": rid}
        return self.execute(table.upper() + "_CREATE", payload, key, fn)

    # .......................................................................................... purchase orders
    def _po_lines(self, conn, po_id, lines):
        seen = set()
        conn.execute("DELETE FROM po_line WHERE po_id=?", (po_id,))
        for i, l in enumerate(lines, 1):
            prod = _product(conn, l.get("product_id"))
            if prod["id"] in seen:
                raise DomainError(f"{prod['sku']} appears on more than one line; combine the quantities")
            seen.add(prod["id"])
            conn.execute("INSERT INTO po_line(po_id, line_no, product_id, qty_ordered) VALUES(?,?,?,?)",
                         (po_id, i, prod["id"], _int(l.get("qty"), f"Line {i} quantity")))

    def create_po(self, payload, key=None):
        def fn(conn, op_id, p):
            sup = _one(conn, "SELECT * FROM supplier WHERE id=?", (_id(p.get("supplier_id"), "supplier"),), "Supplier")
            lines = _lines(p)
            number = _next_number(conn, "purchase_order", "PO")
            t = db.now()
            po_id = conn.execute("INSERT INTO purchase_order(number, supplier_id, status, expected_date, note, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                                 (number, sup["id"], "DRAFT", _date(p.get("expected_date"), "Expected date"),
                                  _text(p.get("note"), "Note", required=False, max_len=500), t, t)).lastrowid
            self._po_lines(conn, po_id, lines)
            conn.execute("INSERT INTO status_history(entity, entity_id, from_status, to_status, op_id, created_at) VALUES('PO',?,NULL,'DRAFT',?,?)", (po_id, op_id, t))
            if p.get("issue"):
                _set_status(conn, "PO", po_id, "OPEN", op_id)
            return {"id": po_id, "number": number, "_summary": f"Created {number}", "_ref_type": "po", "_ref_id": po_id}
        return self.execute("PO_CREATE", payload, key, fn)

    def update_po(self, po_id, payload, key=None):
        def fn(conn, op_id, po_id, p):
            po = _one(conn, "SELECT * FROM purchase_order WHERE id=?", (_id(po_id, "purchase order"),), "Purchase order")
            if po["status"] != "DRAFT":
                raise Conflict(f"{po['number']} is {po['status']}; only draft purchase orders can be edited", "not_draft")
            sup = _one(conn, "SELECT * FROM supplier WHERE id=?", (_id(p.get("supplier_id", po["supplier_id"]), "supplier"),), "Supplier")
            conn.execute("UPDATE purchase_order SET supplier_id=?, expected_date=?, note=?, updated_at=? WHERE id=?",
                         (sup["id"], _date(p.get("expected_date", po["expected_date"]), "Expected date"),
                          _text(p.get("note", po["note"]), "Note", required=False, max_len=500), db.now(), po["id"]))
            if "lines" in p:
                self._po_lines(conn, po["id"], _lines(p))
            return {"id": po["id"], "_summary": f"Edited draft {po['number']}", "_ref_type": "po", "_ref_id": po["id"]}
        return self.execute("PO_UPDATE", payload, key, fn, ref=po_id)

    def issue_po(self, po_id, payload=None, key=None):
        def fn(conn, op_id, po_id, p):
            po = _one(conn, "SELECT * FROM purchase_order WHERE id=?", (_id(po_id, "purchase order"),), "Purchase order")
            if po["status"] != "DRAFT":
                raise Conflict(f"{po['number']} is already {po['status']}", "state")
            if not conn.execute("SELECT 1 FROM po_line WHERE po_id=?", (po["id"],)).fetchone():
                raise DomainError("cannot issue a purchase order without lines")
            _set_status(conn, "PO", po["id"], "OPEN", op_id)
            return {"id": po["id"], "_summary": f"Issued {po['number']}", "_ref_type": "po", "_ref_id": po["id"]}
        return self.execute("PO_ISSUE", payload or {}, key, fn, ref=po_id)

    def receive_po(self, po_id, payload, key=None):
        """Post one receipt (possibly several lines and bins). Over-receipt is rejected (policy: no tolerance)."""
        def fn(conn, op_id, po_id, p):
            po = _one(conn, "SELECT * FROM purchase_order WHERE id=?", (_id(po_id, "purchase order"),), "Purchase order")
            if po["status"] not in ("OPEN", "PARTIAL"):
                raise Conflict(f"{po['number']} is {po['status']}; only issued, unfinished purchase orders can be received", "state")
            lines = _lines(p)
            rid = conn.execute("INSERT INTO receipt(op_id, po_id, created_at) VALUES(?,?,?)", (op_id, po["id"], db.now())).lastrowid
            total = 0
            for i, l in enumerate(lines):
                pl = _one(conn, "SELECT * FROM po_line WHERE id=? AND po_id=?", (_id(l.get("po_line_id"), "PO line"), po["id"]), "PO line")
                qty = _int(l.get("qty"), "Received quantity")
                loc = _location(conn, l.get("location_id"))
                outstanding = pl["qty_ordered"] - pl["qty_received"] - pl["qty_closed"]
                if qty > outstanding:
                    raise Conflict(f"Line {pl['line_no']}: receiving {qty} exceeds outstanding {outstanding} (over-receipt is not allowed)", "over_receipt")
                rl = conn.execute("INSERT INTO receipt_line(receipt_id, po_line_id, location_id, qty) VALUES(?,?,?,?)",
                                  (rid, pl["id"], loc["id"], qty)).lastrowid
                conn.execute("UPDATE po_line SET qty_received = qty_received + ? WHERE id=?", (qty, pl["id"]))
                _movement(conn, op_id, "RECEIPT", pl["product_id"], loc["id"], qty, po_line_id=pl["id"], receipt_line_id=rl)
                total += qty
                self._fault("receive", i)
            _refresh_po(conn, po["id"], op_id)
            return {"receipt_id": rid, "qty": total, "_summary": f"Received {total} on {po['number']}", "_ref_type": "po", "_ref_id": po["id"]}
        return self.execute("RECEIVE", payload, key, fn, ref=po_id)

    def close_po(self, po_id, payload=None, key=None):
        """Close the unreceived balance short (supplier will not deliver). Received history is untouched."""
        def fn(conn, op_id, po_id, p):
            po = _one(conn, "SELECT * FROM purchase_order WHERE id=?", (_id(po_id, "purchase order"),), "Purchase order")
            if po["status"] == "DRAFT":
                _set_status(conn, "PO", po["id"], "CANCELED", op_id)
                return {"id": po["id"], "_summary": f"Canceled draft {po['number']}", "_ref_type": "po", "_ref_id": po["id"]}
            if po["status"] not in ("OPEN", "PARTIAL"):
                raise Conflict(f"{po['number']} is already {po['status']}", "state")
            if conn.execute("SELECT COALESCE(SUM(qty_received),0) FROM po_line WHERE po_id=?", (po["id"],)).fetchone()[0] == 0:
                conn.execute("UPDATE po_line SET qty_closed = qty_ordered WHERE po_id=?", (po["id"],))
                _set_status(conn, "PO", po["id"], "CANCELED", op_id)
            else:
                conn.execute("UPDATE po_line SET qty_closed = qty_ordered - qty_received WHERE po_id=?", (po["id"],))
                _refresh_po(conn, po["id"], op_id)
            return {"id": po["id"], "_summary": f"Closed {po['number']} short", "_ref_type": "po", "_ref_id": po["id"]}
        return self.execute("PO_CLOSE", payload or {}, key, fn, ref=po_id)

    # .......................................................................................... sales orders
    def _so_lines(self, conn, so_id, lines):
        seen = set()
        conn.execute("DELETE FROM so_line WHERE so_id=?", (so_id,))
        for i, l in enumerate(lines, 1):
            prod = _product(conn, l.get("product_id"))
            if prod["id"] in seen:
                raise DomainError(f"{prod['sku']} appears on more than one line; combine the quantities")
            seen.add(prod["id"])
            conn.execute("INSERT INTO so_line(so_id, line_no, product_id, qty_ordered) VALUES(?,?,?,?)",
                         (so_id, i, prod["id"], _int(l.get("qty"), f"Line {i} quantity")))

    def create_so(self, payload, key=None):
        def fn(conn, op_id, p):
            cust = _one(conn, "SELECT * FROM customer WHERE id=?", (_id(p.get("customer_id"), "customer"),), "Customer")
            lines = _lines(p)
            number = _next_number(conn, "sales_order", "SO")
            t = db.now()
            so_id = conn.execute("INSERT INTO sales_order(number, customer_id, status, due_date, note, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                                 (number, cust["id"], "DRAFT", _date(p.get("due_date"), "Due date"),
                                  _text(p.get("note"), "Note", required=False, max_len=500), t, t)).lastrowid
            self._so_lines(conn, so_id, lines)
            conn.execute("INSERT INTO status_history(entity, entity_id, from_status, to_status, op_id, created_at) VALUES('SO',?,NULL,'DRAFT',?,?)", (so_id, op_id, t))
            if p.get("confirm"):
                _set_status(conn, "SO", so_id, "OPEN", op_id)
            return {"id": so_id, "number": number, "_summary": f"Created {number}", "_ref_type": "so", "_ref_id": so_id}
        return self.execute("SO_CREATE", payload, key, fn)

    def update_so(self, so_id, payload, key=None):
        def fn(conn, op_id, so_id, p):
            so = _one(conn, "SELECT * FROM sales_order WHERE id=?", (_id(so_id, "sales order"),), "Sales order")
            if so["status"] != "DRAFT":
                raise Conflict(f"{so['number']} is {so['status']}; only draft orders can be edited", "not_draft")
            cust = _one(conn, "SELECT * FROM customer WHERE id=?", (_id(p.get("customer_id", so["customer_id"]), "customer"),), "Customer")
            conn.execute("UPDATE sales_order SET customer_id=?, due_date=?, note=?, updated_at=? WHERE id=?",
                         (cust["id"], _date(p.get("due_date", so["due_date"]), "Due date"),
                          _text(p.get("note", so["note"]), "Note", required=False, max_len=500), db.now(), so["id"]))
            if "lines" in p:
                self._so_lines(conn, so["id"], _lines(p))
            return {"id": so["id"], "_summary": f"Edited draft {so['number']}", "_ref_type": "so", "_ref_id": so["id"]}
        return self.execute("SO_UPDATE", payload, key, fn, ref=so_id)

    def confirm_so(self, so_id, payload=None, key=None):
        def fn(conn, op_id, so_id, p):
            so = _one(conn, "SELECT * FROM sales_order WHERE id=?", (_id(so_id, "sales order"),), "Sales order")
            if so["status"] != "DRAFT":
                raise Conflict(f"{so['number']} is already {so['status']}", "state")
            _set_status(conn, "SO", so["id"], "OPEN", op_id)
            return {"id": so["id"], "_summary": f"Confirmed {so['number']}", "_ref_type": "so", "_ref_id": so["id"]}
        return self.execute("SO_CONFIRM", payload or {}, key, fn, ref=so_id)

    def _open_so(self, conn, so_id):
        so = _one(conn, "SELECT * FROM sales_order WHERE id=?", (_id(so_id, "sales order"),), "Sales order")
        if so["status"] == "DRAFT":
            raise Conflict(f"{so['number']} is a draft; confirm it first", "state")
        if so["status"] in ("SHIPPED", "CLOSED", "CANCELED"):
            raise Conflict(f"{so['number']} is {so['status']}", "state")
        return so

    def allocate_so(self, so_id, payload=None, key=None):
        """Reserve available stock for open demand, line by line, splitting across bins (largest available first).
        Optional payload.lines = [{so_line_id, max_qty}] limits which lines and how much. Shortfall stays backordered."""
        def fn(conn, op_id, so_id, p):
            so = self._open_so(conn, so_id)
            limits = None
            if p.get("lines"):
                limits = {}
                for l in _lines(p):
                    limits[_id(l.get("so_line_id"), "SO line")] = _int(l.get("max_qty"), "Maximum quantity") if l.get("max_qty") not in (None, "") else None
            out, backordered = [], 0
            lines = conn.execute("SELECT * FROM so_line WHERE so_id=? ORDER BY line_no", (so["id"],)).fetchall()
            if limits:
                unknown = set(limits) - {l["id"] for l in lines}
                if unknown:
                    raise NotFound(f"SO line {sorted(unknown)[0]} is not on {so['number']}")
            for i, line in enumerate(lines):
                if limits is not None and line["id"] not in limits:
                    continue
                need = line["qty_ordered"] - line["qty_shipped"] - line["qty_canceled"] - line["qty_reserved"]
                if limits is not None and limits[line["id"]] is not None:
                    need = min(need, limits[line["id"]])
                if need <= 0:
                    continue
                bins = conn.execute("""SELECT s.location_id, s.on_hand - s.reserved AS avail, l.code FROM stock s JOIN location l ON l.id=s.location_id
                                       WHERE s.product_id=? AND s.on_hand - s.reserved > 0 AND l.active=1
                                       ORDER BY avail DESC, l.code""", (line["product_id"],)).fetchall()
                for b in bins:
                    if need <= 0:
                        break
                    take = min(need, b["avail"])
                    _reserve_change(conn, op_id, line["id"], line["product_id"], b["location_id"], take, "RESERVE")
                    out.append({"so_line_id": line["id"], "location": b["code"], "qty": take})
                    need -= take
                self._fault("allocate", i)
            backordered = conn.execute("SELECT COALESCE(SUM(qty_ordered - qty_shipped - qty_canceled - qty_reserved),0) FROM so_line WHERE so_id=?",
                                       (so["id"],)).fetchone()[0]
            conn.execute("UPDATE sales_order SET allocation_attempted=1 WHERE id=?", (so["id"],))
            _refresh_so(conn, so["id"], op_id)
            total = sum(a["qty"] for a in out)
            return {"allocated": out, "allocated_qty": total, "unallocated_qty": backordered,
                    "_summary": f"Allocated {total} to {so['number']} ({backordered} unallocated)", "_ref_type": "so", "_ref_id": so["id"]}
        return self.execute("ALLOCATE", payload or {}, key, fn, ref=so_id)

    def _release(self, conn, op_id, line, qty, kind="RELEASE"):
        """Release qty of a line's reservations, highest bin code first (keeps the earliest bins for picking)."""
        res = conn.execute("""SELECT r.location_id, r.qty FROM reservation r JOIN location l ON l.id=r.location_id
                              WHERE r.so_line_id=? ORDER BY l.code DESC""", (line["id"],)).fetchall()
        for r in res:
            if qty <= 0:
                break
            take = min(qty, r["qty"])
            _reserve_change(conn, op_id, line["id"], line["product_id"], r["location_id"], -take, kind)
            qty -= take
        if qty > 0:
            raise DomainError("internal: reservation shortfall during release", "invariant")

    def release_so(self, so_id, payload=None, key=None):
        """Return reserved units to available stock without canceling demand (e.g. to re-prioritize)."""
        def fn(conn, op_id, so_id, p):
            so = self._open_so(conn, so_id)
            released = 0
            for line in conn.execute("SELECT * FROM so_line WHERE so_id=?", (so["id"],)).fetchall():
                if line["qty_reserved"]:
                    self._release(conn, op_id, line, line["qty_reserved"])
                    released += line["qty_reserved"]
            _refresh_so(conn, so["id"], op_id)
            return {"released_qty": released, "_summary": f"Released {released} reserved on {so['number']}", "_ref_type": "so", "_ref_id": so["id"]}
        return self.execute("RELEASE", payload or {}, key, fn, ref=so_id)

    def ship_so(self, so_id, payload, key=None):
        """Ship reserved units. payload.lines = [{so_line_id, qty, location_id?}]. Only reserved stock ships;
        each unit consumes this line's own reservation (from the given bin, else bins in code order)."""
        def fn(conn, op_id, so_id, p):
            so = self._open_so(conn, so_id)
            lines = _lines(p)
            sid = conn.execute("INSERT INTO shipment(op_id, so_id, created_at) VALUES(?,?,?)", (op_id, so["id"], db.now())).lastrowid
            total, seen = 0, set()
            for i, l in enumerate(lines):
                line = _one(conn, "SELECT * FROM so_line WHERE id=? AND so_id=?", (_id(l.get("so_line_id"), "SO line"), so["id"]), "SO line")
                if (line["id"], l.get("location_id")) in seen:
                    raise DomainError("the same line and bin appear twice in one shipment")
                seen.add((line["id"], l.get("location_id")))
                qty = _int(l.get("qty"), "Ship quantity")
                if qty > line["qty_reserved"]:
                    raise Conflict(f"Line {line['line_no']}: shipping {qty} exceeds reserved {line['qty_reserved']} (allocate first)", "not_reserved")
                if l.get("location_id") not in (None, ""):
                    loc = _location(conn, l.get("location_id"))
                    res = conn.execute("SELECT location_id, qty FROM reservation WHERE so_line_id=? AND location_id=?", (line["id"], loc["id"])).fetchall()
                else:
                    res = conn.execute("""SELECT r.location_id, r.qty FROM reservation r JOIN location l ON l.id=r.location_id
                                          WHERE r.so_line_id=? ORDER BY l.code""", (line["id"],)).fetchall()
                remaining = qty
                for r in res:
                    if remaining <= 0:
                        break
                    take = min(remaining, r["qty"])
                    _reserve_change(conn, op_id, line["id"], line["product_id"], r["location_id"], -take, "CONSUME")
                    sl = conn.execute("INSERT INTO shipment_line(shipment_id, so_line_id, location_id, qty) VALUES(?,?,?,?)",
                                      (sid, line["id"], r["location_id"], take)).lastrowid
                    _movement(conn, op_id, "SHIPMENT", line["product_id"], r["location_id"], -take, so_line_id=line["id"], shipment_line_id=sl)
                    remaining -= take
                if remaining:
                    raise Conflict(f"Line {line['line_no']}: only {qty - remaining} reserved in the chosen bin", "not_reserved")
                conn.execute("UPDATE so_line SET qty_shipped = qty_shipped + ? WHERE id=?", (qty, line["id"]))
                total += qty
                self._fault("ship", i)
            _refresh_so(conn, so["id"], op_id)
            return {"shipment_id": sid, "qty": total, "_summary": f"Shipped {total} on {so['number']} (shipment {sid})", "_ref_type": "so", "_ref_id": so["id"]}
        return self.execute("SHIP", payload, key, fn, ref=so_id)

    def cancel_so(self, so_id, payload=None, key=None):
        """Cancel unshipped demand (all lines, or payload.lines=[{so_line_id, qty?}]). Releases the matching
        reservations; completed shipments are untouched. Unreserved demand is canceled before reserved demand."""
        def fn(conn, op_id, so_id, p):
            so = _one(conn, "SELECT * FROM sales_order WHERE id=?", (_id(so_id, "sales order"),), "Sales order")
            if so["status"] in ("SHIPPED", "CLOSED", "CANCELED"):
                raise Conflict(f"{so['number']} is {so['status']}; nothing left to cancel", "state")
            all_lines = {l["id"]: l for l in conn.execute("SELECT * FROM so_line WHERE so_id=?", (so["id"],)).fetchall()}
            req = _lines(p, required=False)
            targets = []
            if req:
                for l in req:
                    lid = _id(l.get("so_line_id"), "SO line")
                    if lid not in all_lines:
                        raise NotFound(f"SO line {lid} is not on {so['number']}")
                    line = all_lines[lid]
                    open_qty = line["qty_ordered"] - line["qty_shipped"] - line["qty_canceled"]
                    qty = open_qty if l.get("qty") in (None, "") else _int(l.get("qty"), "Cancel quantity")
                    if qty > open_qty:
                        raise Conflict(f"Line {line['line_no']}: canceling {qty} exceeds open demand {open_qty}", "over_cancel")
                    targets.append((line, qty))
            else:
                targets = [(l, l["qty_ordered"] - l["qty_shipped"] - l["qty_canceled"]) for l in all_lines.values()]
            total = 0
            for line, qty in targets:
                if qty <= 0:
                    continue
                unreserved = line["qty_ordered"] - line["qty_shipped"] - line["qty_canceled"] - line["qty_reserved"]
                if qty > unreserved:
                    self._release(conn, op_id, line, qty - unreserved)
                conn.execute("UPDATE so_line SET qty_canceled = qty_canceled + ? WHERE id=?", (qty, line["id"]))
                total += qty
            if total == 0:
                raise Conflict("Nothing to cancel", "state")
            _refresh_so(conn, so["id"], op_id)
            return {"canceled_qty": total, "_summary": f"Canceled {total} open on {so['number']}", "_ref_type": "so", "_ref_id": so["id"]}
        return self.execute("CANCEL", payload or {}, key, fn, ref=so_id)

    # .......................................................................................... returns
    def post_return(self, payload, key=None):
        """payload.lines = [{shipment_line_id, qty, disposition: RESTOCK|SCRAP, location_id?}], reason.
        Policy: returns never reopen demand; RESTOCK puts units back as available stock (default: the bin
        they shipped from); SCRAP records the return without adding stock."""
        def fn(conn, op_id, p):
            reason = _text(p.get("reason"), "Return reason", max_len=300)
            total, so_ids = 0, set()
            for i, l in enumerate(_lines(p)):
                sl = _one(conn, """SELECT sl.*, so.product_id, so.so_id FROM shipment_line sl JOIN so_line so ON so.id=sl.so_line_id
                                   WHERE sl.id=?""", (_id(l.get("shipment_line_id"), "Shipment line"),), "Shipment line")
                qty = _int(l.get("qty"), "Return quantity")
                returnable = sl["qty"] - sl["qty_returned"]
                if qty > returnable:
                    raise Conflict(f"Returning {qty} exceeds the {returnable} still returnable on shipment line {sl['id']} "
                                   f"(shipped {sl['qty']}, already returned {sl['qty_returned']})", "over_return")
                disp = str(l.get("disposition") or "RESTOCK").upper()
                if disp not in ("RESTOCK", "SCRAP"):
                    raise DomainError("disposition must be RESTOCK or SCRAP")
                loc_id = None
                if disp == "RESTOCK":
                    loc_id = _location(conn, l.get("location_id") or sl["location_id"])["id"]
                rl = conn.execute("INSERT INTO return_line(op_id, shipment_line_id, qty, disposition, location_id, reason, created_at) VALUES(?,?,?,?,?,?,?)",
                                  (op_id, sl["id"], qty, disp, loc_id, reason, db.now())).lastrowid
                conn.execute("UPDATE shipment_line SET qty_returned = qty_returned + ? WHERE id=?", (qty, sl["id"]))
                conn.execute("UPDATE so_line SET qty_returned = qty_returned + ? WHERE id=?", (qty, sl["so_line_id"]))
                if disp == "RESTOCK":
                    _movement(conn, op_id, "RETURN", sl["product_id"], loc_id, qty, so_line_id=sl["so_line_id"],
                              shipment_line_id=sl["id"], return_line_id=rl, reason=reason)
                total += qty
                so_ids.add(sl["so_id"])
                self._fault("return", i)
            ref = so_ids.pop() if len(so_ids) == 1 else None
            return {"qty": total, "_summary": f"Returned {total} ({reason})", "_ref_type": "so" if ref else None, "_ref_id": ref}
        return self.execute("RETURN", payload, key, fn)

    # .......................................................................................... stock ops
    def transfer(self, payload, key=None):
        """Move available (unreserved) units between bins. Reserved units are not movable: release first.
        Policy keeps reservation ownership pinned to its bin, so a transfer can never strand a reservation."""
        def fn(conn, op_id, p):
            prod = _product(conn, p.get("product_id"))
            src = _location(conn, p.get("from_location_id"))
            dst = _location(conn, p.get("to_location_id"))
            qty = _int(p.get("qty"), "Transfer quantity")
            if src["id"] == dst["id"]:
                raise DomainError("source and destination bins must differ")
            on_hand, reserved = _stock_row(conn, prod["id"], src["id"])
            if qty > on_hand - reserved:
                raise Conflict(f"Only {on_hand - reserved} of {prod['sku']} available in {src['code']} "
                               f"(on hand {on_hand}, reserved {reserved})", "insufficient")
            reason = _text(p.get("reason"), "Reason", required=False, max_len=300)
            _movement(conn, op_id, "TRANSFER_OUT", prod["id"], src["id"], -qty, reason=reason)
            self._fault("transfer", 0)
            _movement(conn, op_id, "TRANSFER_IN", prod["id"], dst["id"], qty, reason=reason)
            return {"qty": qty, "_summary": f"Moved {qty} {prod['sku']} {src['code']} → {dst['code']}", "_ref_type": "product", "_ref_id": prod["id"]}
        return self.execute("TRANSFER", payload, key, fn)

    def adjust(self, payload, key=None):
        """Quantity adjustment with mandatory reason. Give `delta` (signed) or `counted` (cycle count result).
        Cannot take on-hand below zero or below units reserved in that bin."""
        def fn(conn, op_id, p):
            prod = _product(conn, p.get("product_id"))
            loc = _location(conn, p.get("location_id"))
            reason = _text(p.get("reason"), "Adjustment reason", max_len=300)
            on_hand, reserved = _stock_row(conn, prod["id"], loc["id"])
            if p.get("counted") not in (None, ""):
                delta = _int(p.get("counted"), "Counted quantity", 0) - on_hand
            else:
                delta = _int(p.get("delta"), "Adjustment", minimum=-10**9)
            if delta == 0:
                raise DomainError("adjustment changes nothing (count matches on-hand)")
            if on_hand + delta < reserved:
                raise Conflict(f"Cannot set {prod['sku']} in {loc['code']} to {on_hand + delta}: {reserved} units are reserved there", "below_commitment")
            _movement(conn, op_id, "ADJUSTMENT", prod["id"], loc["id"], delta, reason=reason)
            return {"delta": delta, "_summary": f"Adjusted {prod['sku']} in {loc['code']} by {delta:+d}: {reason}", "_ref_type": "product", "_ref_id": prod["id"]}
        return self.execute("ADJUST", payload, key, fn)

    def opening_balance(self, payload, key=None):
        """Opening stock for a new site: one auditable OPENING op with a movement per SKU/bin."""
        def fn(conn, op_id, p):
            n = 0
            for l in _lines(p):
                prod = _product(conn, l.get("product_id"))
                loc = _location(conn, l.get("location_id"))
                _movement(conn, op_id, "OPENING", prod["id"], loc["id"], _int(l.get("qty"), "Opening quantity"), reason="Opening balance")
                n += 1
            return {"lines": n, "_summary": f"Opening balance ({n} lines)"}
        return self.execute("OPENING", payload, key, fn)
