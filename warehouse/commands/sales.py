"""Sales orders: draft, confirm, allocate, release, ship, cancel, return."""
from ..common import Conflict, DomainError, date_or_none, integer, items, row, text
from ..status import current_sales_status as status_of
from . import command


@command("sales.save")
def save(ctx, p):
    customer = row(ctx.conn, "customers", p.get("customer_id"), "Customer")
    header = dict(customer_id=customer["id"], note=text(p.get("note"), "Note", False),
                  due_date=date_or_none(p.get("due_date"), "Due date"))
    if p.get("id") is None:
        order_id = ctx.insert("sales_orders", created_at=ctx.at, **header)
        action = "created"
    else:
        order = row(ctx.conn, "sales_orders", p["id"], "Sales order")
        if order["state"] != "draft":
            raise DomainError("Only draft sales orders can be edited.")
        if ctx.conn.execute("SELECT 1 FROM sales_order_lines WHERE order_id=? AND cancelled>0",
                            (order["id"],)).fetchone():
            raise DomainError("This draft has cancelled quantities on record; create a new order instead.")
        if p.get("version") != order["version"]:
            raise Conflict("The order changed since you opened it. Reload and edit again.")
        order_id, action = order["id"], "edited"
        ctx.conn.execute("UPDATE sales_orders SET customer_id=?, note=?, due_date=?, version=version+1"
                         " WHERE id=?", (*header.values(), order_id))
        # A draft has no reservations or shipments, so its lines are safe to replace.
        ctx.conn.execute("DELETE FROM sales_order_lines WHERE order_id=?", (order_id,))
    for line in items(p.get("lines"), "The sales order"):
        product = row(ctx.conn, "products", line.get("product_id"), "Product")
        ctx.insert("sales_order_lines", order_id=order_id, product_id=product["id"],
                   ordered=integer(line.get("quantity"), "Quantity"))
    ctx.log("sales", order_id, action, status_of(ctx.conn, order_id))
    return {"id": order_id}


def _confirmed(ctx, order_id):
    order = row(ctx.conn, "sales_orders", order_id, "Sales order")
    if order["state"] != "confirmed":
        raise DomainError("Confirm the sales order first.")
    return order


def _line_of(ctx, order_id, line_id):
    line = row(ctx.conn, "sales_order_lines", line_id, "Order line")
    if line["order_id"] != order_id:
        raise DomainError("That line belongs to a different sales order.")
    return line


def _touch(ctx, order_id):
    ctx.conn.execute("UPDATE sales_orders SET version=version+1 WHERE id=?", (order_id,))


@command("sales.confirm")
def confirm(ctx, p):
    order = row(ctx.conn, "sales_orders", p.get("id"), "Sales order")
    if order["state"] != "draft" or status_of(ctx.conn, order["id"]) == "cancelled":
        raise DomainError("Only a live draft can be confirmed.")
    ctx.conn.execute("UPDATE sales_orders SET state='confirmed', version=version+1 WHERE id=?", (order["id"],))
    ctx.log("sales", order["id"], "confirmed", status_of(ctx.conn, order["id"]))
    return {"id": order["id"]}


@command("sales.allocate")
def allocate(ctx, p):
    """Reserve available stock, lowest bin code first. Takes as much as exists, up to the
    requested quantity (default: all unallocated demand). The shortfall stays backordered."""
    order = _confirmed(ctx, p.get("id"))
    if p.get("lines") is None:
        requested = [(line, None) for line in ctx.conn.execute(
            "SELECT * FROM sales_order_lines WHERE order_id=? ORDER BY id", (order["id"],)).fetchall()]
    else:
        requested = [(_line_of(ctx, order["id"], e.get("line_id")), integer(e.get("quantity"), "Quantity"))
                     for e in items(p["lines"], "The allocation")]
    allocated, short = 0, 0
    for stale, limit in requested:
        line = row(ctx.conn, "sales_order_lines", stale["id"], "Order line")  # re-read: may repeat
        open_qty = line["ordered"] - line["shipped"] - line["cancelled"] - line["reserved"]
        if limit is not None and limit > open_qty:
            raise DomainError(f"Only {open_qty} unallocated on that line; {limit} requested.")
        want = open_qty if limit is None else limit
        bins = ctx.conn.execute(
            "SELECT s.location_id, s.on_hand - s.reserved AS free FROM stock s"
            " JOIN locations l ON l.id = s.location_id"
            " WHERE s.product_id=? AND s.on_hand > s.reserved ORDER BY l.code", (line["product_id"],)).fetchall()
        for b in bins:
            take = min(want, b["free"])
            if take > 0:
                ctx.reserve(line["id"], line["product_id"], b["location_id"], take, "reserve")
                want -= take
                allocated += take
        short += want
    # "Backordered" records that an allocation came up short.
    ctx.conn.execute("UPDATE sales_orders SET allocation_attempted=MAX(allocation_attempted, ?), version=version+1"
                     " WHERE id=?", (int(short > 0), order["id"]))
    ctx.log("sales", order["id"], "allocated", status_of(ctx.conn, order["id"]),
            f"{allocated} reserved, {short} short")
    return {"id": order["id"], "allocated": allocated, "short": short}


def _reserved_bins(ctx, line_id):
    return ctx.conn.execute(
        "SELECT r.location_id, r.quantity, l.code FROM reservations r JOIN locations l ON l.id=r.location_id"
        " WHERE r.order_line_id=? AND r.quantity>0 ORDER BY l.code", (line_id,)).fetchall()


def _release(ctx, line, quantity):
    """Give back `quantity` reserved units, highest bin code first."""
    for b in reversed(_reserved_bins(ctx, line["id"])):
        take = min(quantity, b["quantity"])
        if take > 0:
            ctx.reserve(line["id"], line["product_id"], b["location_id"], -take, "release")
            quantity -= take


@command("sales.release")
def release(ctx, p):
    """Un-reserve without cancelling demand (e.g. to move stock or serve an urgent order)."""
    order = _confirmed(ctx, p.get("id"))
    total = 0
    for entry in items(p.get("lines"), "The release"):
        line = _line_of(ctx, order["id"], entry.get("line_id"))
        quantity = integer(entry.get("quantity"), "Quantity")
        if quantity > line["reserved"]:
            raise DomainError(f"Only {line['reserved']} reserved on that line.")
        _release(ctx, line, quantity)
        total += quantity
    ctx.conn.execute("UPDATE sales_orders SET allocation_attempted=0, version=version+1 WHERE id=?", (order["id"],))
    ctx.log("sales", order["id"], "released reservation", status_of(ctx.conn, order["id"]), f"{total} released")
    return {"id": order["id"], "released": total}


@command("sales.ship")
def ship(ctx, p):
    """Ship reserved units only. All lines post together or none do."""
    order = _confirmed(ctx, p.get("id"))
    shipment = ctx.insert("shipments", order_id=order["id"], operation_id=ctx.operation_id, created_at=ctx.at)
    total = 0
    for entry in items(p.get("lines"), "The shipment"):
        line = _line_of(ctx, order["id"], entry.get("line_id"))
        quantity = integer(entry.get("quantity"), "Shipped quantity")
        if quantity > line["reserved"]:
            raise DomainError(f"Cannot ship {quantity}: only {line['reserved']} reserved on that line.")
        left = quantity
        for b in _reserved_bins(ctx, line["id"]):
            take = min(left, b["quantity"])
            if take == 0:
                continue
            # Release the commitment first so reserved <= on_hand holds at every statement.
            ctx.reserve(line["id"], line["product_id"], b["location_id"], -take, "ship")
            ctx.move(line["product_id"], b["location_id"], -take, "shipment", so_line_id=line["id"],
                     reason=f"Shipment {shipment}")
            ctx.insert("shipment_lines", shipment_id=shipment, order_line_id=line["id"],
                       location_id=b["location_id"], quantity=take)
            left -= take
        ctx.conn.execute("UPDATE sales_order_lines SET shipped=shipped+? WHERE id=?", (quantity, line["id"]))
        total += quantity
    _touch(ctx, order["id"])
    ctx.log("sales", order["id"], "shipped", status_of(ctx.conn, order["id"]),
            f"shipment {shipment}: {total} units")
    return {"id": order["id"], "shipment_id": shipment, "shipped": total}


@command("sales.cancel")
def cancel(ctx, p):
    """Cancel unshipped demand (whole order, or per line) and release its reservations."""
    order = row(ctx.conn, "sales_orders", p.get("id"), "Sales order")
    reason = text(p.get("reason"), "Reason")
    if p.get("lines") is None:
        requested = [(line["id"], None) for line in ctx.conn.execute(
            "SELECT id FROM sales_order_lines WHERE order_id=?", (order["id"],)).fetchall()]
    else:
        requested = [(e.get("line_id"), integer(e.get("quantity"), "Quantity"))
                     for e in items(p["lines"], "The cancellation")]
    total = 0
    for line_id, quantity in requested:
        line = _line_of(ctx, order["id"], line_id)
        remaining = line["ordered"] - line["shipped"] - line["cancelled"]
        if quantity is None:
            quantity = remaining
        if quantity > remaining:
            raise DomainError(f"Only {remaining} remains unshipped on that line.")
        # Cancel unallocated demand first; release reservations only as far as needed.
        excess = line["reserved"] - (remaining - quantity)
        if excess > 0:
            _release(ctx, line, excess)
        ctx.conn.execute("UPDATE sales_order_lines SET cancelled=cancelled+? WHERE id=?", (quantity, line["id"]))
        total += quantity
    if total == 0:
        raise DomainError("Nothing is left to cancel on this order.")
    _touch(ctx, order["id"])
    ctx.log("sales", order["id"], "cancelled demand", status_of(ctx.conn, order["id"]), f"{total} units: {reason}")
    return {"id": order["id"], "cancelled": total}


@command("sales.return")
def return_goods(ctx, p):
    """Return against one shipment line. 'restock' adds available stock to a bin; 'scrap'
    records the return without adding stock. Returns never reopen demand."""
    source = row(ctx.conn, "shipment_lines", p.get("shipment_line_id"), "Shipment line")
    line = row(ctx.conn, "sales_order_lines", source["order_line_id"], "Order line")
    quantity = integer(p.get("quantity"), "Returned quantity")
    returnable = source["quantity"] - source["returned"]
    if quantity > returnable:
        raise DomainError(f"Only {returnable} can still be returned from that shipment line.")
    disposition = p.get("disposition", "restock")
    if disposition not in ("restock", "scrap"):
        raise DomainError("Disposition must be 'restock' or 'scrap'.")
    location = None
    if disposition == "restock":
        location = row(ctx.conn, "locations", p.get("location_id"), "Location")["id"]
    reason = text(p.get("reason"), "Reason")
    ctx.conn.execute("UPDATE shipment_lines SET returned=returned+? WHERE id=?", (quantity, source["id"]))
    return_id = ctx.insert("returns", shipment_line_id=source["id"], quantity=quantity, disposition=disposition,
                           location_id=location, reason=reason, operation_id=ctx.operation_id, created_at=ctx.at)
    if location is not None:
        ctx.move(line["product_id"], location, quantity, "return", so_line_id=line["id"],
                 reason=f"Return {return_id}: {reason}")
    _touch(ctx, line["order_id"])
    ctx.log("sales", line["order_id"], "return", status_of(ctx.conn, line["order_id"]),
            f"{quantity} from shipment {source['shipment_id']} ({disposition}): {reason}")
    return {"id": line["order_id"], "return_id": return_id}
