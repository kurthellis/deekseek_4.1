"""Purchase orders: draft, issue, partial receipt, cancel outstanding."""
from ..common import Conflict, DomainError, date_or_none, integer, items, row, text
from ..status import current_purchase_status as status_of
from . import command


def _replace_lines(ctx, order_id, lines):
    ctx.conn.execute("DELETE FROM purchase_order_lines WHERE order_id=?", (order_id,))
    for line in items(lines, "The purchase order"):
        product = row(ctx.conn, "products", line.get("product_id"), "Product")
        ctx.insert("purchase_order_lines", order_id=order_id, product_id=product["id"],
                   ordered=integer(line.get("quantity"), "Quantity"))


@command("purchase.save")
def save(ctx, p):
    """Create a draft, or replace a draft's content. `version` guards against stale edits."""
    supplier = row(ctx.conn, "suppliers", p.get("supplier_id"), "Supplier")
    header = dict(supplier_id=supplier["id"], note=text(p.get("note"), "Note", False),
                  expected_date=date_or_none(p.get("expected_date"), "Expected date"))
    if p.get("id") is None:
        order_id = ctx.insert("purchase_orders", created_at=ctx.at, **header)
        action = "created"
    else:
        order = row(ctx.conn, "purchase_orders", p["id"], "Purchase order")
        if order["state"] != "draft":
            raise DomainError("Only draft purchase orders can be edited.")
        if ctx.conn.execute("SELECT 1 FROM purchase_order_lines WHERE order_id=? AND cancelled>0",
                            (order["id"],)).fetchone():
            raise DomainError("This draft has cancelled quantities on record; create a new order instead.")
        if p.get("version") != order["version"]:
            raise Conflict("The order changed since you opened it. Reload and edit again.")
        order_id, action = order["id"], "edited"
        ctx.conn.execute("UPDATE purchase_orders SET supplier_id=?, note=?, expected_date=?,"
                         " version=version+1 WHERE id=?", (*header.values(), order_id))
    _replace_lines(ctx, order_id, p.get("lines"))
    ctx.log("purchase", order_id, action, status_of(ctx.conn, order_id))
    return {"id": order_id}


@command("purchase.confirm")
def confirm(ctx, p):
    order = row(ctx.conn, "purchase_orders", p.get("id"), "Purchase order")
    if order["state"] != "draft" or status_of(ctx.conn, order["id"]) == "cancelled":
        raise DomainError("Only a live draft can be issued.")
    ctx.conn.execute("UPDATE purchase_orders SET state='confirmed', version=version+1 WHERE id=?", (order["id"],))
    ctx.log("purchase", order["id"], "issued", status_of(ctx.conn, order["id"]))
    return {"id": order["id"]}


def _line_of(ctx, order_id, line_id):
    line = row(ctx.conn, "purchase_order_lines", line_id, "Purchase line")
    if line["order_id"] != order_id:
        raise DomainError("That line belongs to a different purchase order.")
    return line


@command("purchase.receive")
def receive(ctx, p):
    order = row(ctx.conn, "purchase_orders", p.get("id"), "Purchase order")
    if order["state"] != "confirmed":
        raise DomainError("Issue the purchase order before receiving against it.")
    total, notes = 0, []
    for entry in items(p.get("lines"), "The receipt"):
        line = _line_of(ctx, order["id"], entry.get("line_id"))
        quantity = integer(entry.get("quantity"), "Received quantity")
        location = row(ctx.conn, "locations", entry.get("location_id"), "Location")
        outstanding = line["ordered"] - line["received"] - line["cancelled"]
        if quantity > outstanding:
            raise DomainError(f"Over-receipt rejected: only {outstanding} outstanding, {quantity} entered.")
        ctx.conn.execute("UPDATE purchase_order_lines SET received=received+? WHERE id=?", (quantity, line["id"]))
        ctx.move(line["product_id"], location["id"], quantity, "receipt", po_line_id=line["id"],
                 reason=text(p.get("reference"), "Reference", False))
        total += quantity
        notes.append(f"{quantity} into {location['code']}")
    ctx.log("purchase", order["id"], "received", status_of(ctx.conn, order["id"]), ", ".join(notes))
    return {"id": order["id"], "received": total}


@command("purchase.cancel")
def cancel(ctx, p):
    """Cancel everything still outstanding; receipts already posted stay."""
    order = row(ctx.conn, "purchase_orders", p.get("id"), "Purchase order")
    reason = text(p.get("reason"), "Reason")
    changed = ctx.conn.execute(
        "UPDATE purchase_order_lines SET cancelled=ordered-received"
        " WHERE order_id=? AND ordered-received-cancelled > 0", (order["id"],)).rowcount
    if not changed:
        raise DomainError("Nothing is outstanding on this order.")
    ctx.conn.execute("UPDATE purchase_orders SET version=version+1 WHERE id=?", (order["id"],))
    ctx.log("purchase", order["id"], "cancelled outstanding", status_of(ctx.conn, order["id"]), reason)
    return {"id": order["id"]}
