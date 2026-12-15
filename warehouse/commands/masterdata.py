"""Products, bins, suppliers and customers (create and edit; no deletion)."""
import sqlite3

from ..common import Conflict, integer, row, text
from . import command

FIELDS = {
    "product": ("products", [("sku", True), ("name", True), ("unit", True)]),
    "location": ("locations", [("code", True), ("description", False)]),
    "supplier": ("suppliers", [("name", True), ("contact", False)]),
    "customer": ("customers", [("name", True), ("contact", False)]),
}


# Renaming these would silently change what posted records mean.
FROZEN = {
    "product": (("sku", "unit"), ("SELECT 1 FROM stock_movements WHERE product_id=?",
                                  "SELECT 1 FROM sales_order_lines WHERE product_id=?",
                                  "SELECT 1 FROM purchase_order_lines WHERE product_id=?")),
    "location": (("code",), ("SELECT 1 FROM stock_movements WHERE location_id=?",)),
}


def _guard_history(conn, kind, current, values):
    fields, uses = FROZEN.get(kind, ((), ()))
    changed = [f for f in fields if values[f] != current[f]]
    if changed and any(conn.execute(sql + " LIMIT 1", (current["id"],)).fetchone() for sql in uses):
        raise Conflict(f"The {' and '.join(changed)} cannot change once the {kind} appears in orders or "
                       "stock history. Add a new record instead.")


def save(ctx, kind, payload):
    table, fields = FIELDS[kind]
    values = {f: text(payload.get(f), f.upper() if f == "sku" else f.capitalize(), required)
              for f, required in fields}
    if kind == "product":
        values["reorder_point"] = integer(payload.get("reorder_point", 0), "Reorder point", 0)
    ident = payload.get("id")
    try:
        if ident is None:
            return {"id": ctx.insert(table, **values)}
        current = row(ctx.conn, table, ident, kind.capitalize())
        _guard_history(ctx.conn, kind, current, values)
        sets = ", ".join(f"{c}=?" for c in values)
        ctx.conn.execute(f"UPDATE {table} SET {sets} WHERE id=?", (*values.values(), ident))
        return {"id": ident}
    except sqlite3.IntegrityError:
        raise Conflict(f"A {kind} with that {fields[0][0]} already exists.")


for _kind in FIELDS:
    command(f"{_kind}.save")(lambda ctx, payload, kind=_kind: save(ctx, kind, payload))
