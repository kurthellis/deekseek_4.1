"""The only write path.

execute() runs one named command inside one BEGIN IMMEDIATE transaction and records its
idempotency key and result in that same transaction. A retry therefore either finds the
committed result (and returns it without doing anything) or finds nothing and runs once.
Rejected commands are rolled back entirely and do not consume their key.
"""
import hashlib
import json

from ..common import Conflict, DomainError
from ..db import connect, now, write_transaction

REGISTRY = {}


def command(name):
    def register(fn):
        REGISTRY[name] = fn
        return fn
    return register


class Context:
    def __init__(self, conn, operation_id, at):
        self.conn, self.operation_id, self.at = conn, operation_id, at

    def insert(self, table, **values) -> int:
        cols = ", ".join(values)
        marks = ", ".join("?" * len(values))
        return self.conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})",
                                 tuple(values.values())).lastrowid

    def move(self, product_id, location_id, quantity, kind, **extra):
        self.insert("stock_movements", operation_id=self.operation_id, product_id=product_id,
                    location_id=location_id, quantity=quantity, kind=kind, created_at=self.at, **extra)

    def reserve(self, line_id, product_id, location_id, quantity, kind):
        self.insert("reservation_events", operation_id=self.operation_id, order_line_id=line_id,
                    product_id=product_id, location_id=location_id, quantity=quantity, kind=kind,
                    created_at=self.at)

    def log(self, order_type, order_id, action, status_after, detail=""):
        self.insert("order_events", operation_id=self.operation_id, order_type=order_type,
                    order_id=order_id, action=action, status_after=status_after, detail=detail,
                    created_at=self.at)


def execute(db_path, name, payload, key):
    """Return (result, replayed)."""
    handler = REGISTRY.get(name)
    if handler is None:
        raise DomainError(f"Unknown command '{name}'.")
    if not isinstance(payload, dict):
        raise DomainError("Request body must be an object.")
    if not isinstance(key, str) or not 8 <= len(key) <= 200:
        raise DomainError("Every write needs an idempotency key of 8-200 characters.")
    request = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(f"{name}\n{request}".encode()).hexdigest()
    conn = connect(db_path)
    try:
        with write_transaction(conn):
            prior = conn.execute("SELECT request_hash, result_json FROM operations WHERE idem_key=?",
                                 (key,)).fetchone()
            if prior:
                if prior["request_hash"] != digest:
                    raise Conflict("This request key was already used for a different operation. "
                                   "The earlier attempt WAS saved; check it before trying again.")
                return json.loads(prior["result_json"]), True
            at = now()
            op = conn.execute(
                "INSERT INTO operations(idem_key, command, request_hash, request_json, created_at)"
                " VALUES (?,?,?,?,?)", (key, name, digest, request, at)).lastrowid
            result = handler(Context(conn, op, at), payload) or {}
            result["operation_id"] = op
            conn.execute("UPDATE operations SET result_json=? WHERE id=?", (json.dumps(result), op))
        return result, False
    finally:
        conn.close()


from . import masterdata, purchasing, sales, inventory  # noqa: E402,F401  (register handlers)
