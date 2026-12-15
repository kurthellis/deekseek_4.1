"""Bin transfers, reasoned adjustments and opening balances."""
from ..common import DomainError, integer, row, text
from . import command


def _balance(ctx, product_id, location_id):
    b = ctx.conn.execute("SELECT on_hand, reserved FROM stock WHERE product_id=? AND location_id=?",
                         (product_id, location_id)).fetchone()
    return (b["on_hand"], b["reserved"]) if b else (0, 0)


@command("stock.transfer")
def transfer(ctx, p):
    """Moves available units only; reserved units stay where their reservation points."""
    product = row(ctx.conn, "products", p.get("product_id"), "Product")
    source = row(ctx.conn, "locations", p.get("from_location_id"), "Source location")
    target = row(ctx.conn, "locations", p.get("to_location_id"), "Destination location")
    quantity = integer(p.get("quantity"), "Quantity")
    if source["id"] == target["id"]:
        raise DomainError("Source and destination must differ.")
    on_hand, reserved = _balance(ctx, product["id"], source["id"])
    if quantity > on_hand - reserved:
        raise DomainError(f"Only {on_hand - reserved} available in {source['code']} "
                          f"({on_hand} on hand, {reserved} reserved).")
    note = text(p.get("reason"), "Reason", False)
    reason = f"{source['code']} → {target['code']}" + (f": {note}" if note else "")
    ctx.move(product["id"], source["id"], -quantity, "transfer_out", reason=reason)
    ctx.move(product["id"], target["id"], quantity, "transfer_in", reason=reason)
    return {"moved": quantity}


@command("stock.adjust")
def adjust(ctx, p):
    """Either a signed `delta`, or a physical `counted` quantity with the `expected` on-hand
    the counter saw (rejected if stock moved in between)."""
    product = row(ctx.conn, "products", p.get("product_id"), "Product")
    location = row(ctx.conn, "locations", p.get("location_id"), "Location")
    reason = text(p.get("reason"), "Reason")
    on_hand, reserved = _balance(ctx, product["id"], location["id"])
    if p.get("counted") is not None:
        if p.get("expected") != on_hand:
            raise DomainError(f"Stock is now {on_hand}, not what was counted against. Count again.")
        delta = integer(p["counted"], "Counted quantity", 0) - on_hand
        reason = f"Count: {reason}"
    else:
        delta = integer(p.get("delta"), "Adjustment", -1_000_000_000)
    if delta == 0:
        raise DomainError("The adjustment does not change anything.")
    if on_hand + delta < reserved:
        raise DomainError(f"Rejected: {location['code']} holds {on_hand} with {reserved} reserved; "
                          f"it cannot drop to {on_hand + delta}. Release reservations first.")
    ctx.move(product["id"], location["id"], delta, "adjustment", reason=reason)
    return {"delta": delta, "on_hand": on_hand + delta}


@command("stock.opening")
def opening(ctx, p):
    """Initial balance, allowed once per product and bin before any other movement there."""
    product = row(ctx.conn, "products", p.get("product_id"), "Product")
    location = row(ctx.conn, "locations", p.get("location_id"), "Location")
    quantity = integer(p.get("quantity"), "Quantity")
    if ctx.conn.execute("SELECT 1 FROM stock_movements WHERE product_id=? AND location_id=?",
                        (product["id"], location["id"])).fetchone():
        raise DomainError("This product already has history in that bin; use an adjustment.")
    ctx.move(product["id"], location["id"], quantity, "opening", reason="Opening balance")
    return {"on_hand": quantity}
