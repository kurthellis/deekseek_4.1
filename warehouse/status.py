"""Order status is derived from line quantities, never stored, so it cannot drift."""


def sales_totals(conn, order_id):
    r = conn.execute(
        "SELECT COALESCE(SUM(ordered),0) ordered, COALESCE(SUM(reserved),0) reserved,"
        " COALESCE(SUM(shipped),0) shipped, COALESCE(SUM(cancelled),0) cancelled"
        " FROM sales_order_lines WHERE order_id = ?", (order_id,)).fetchone()
    return dict(r)


def sales_status(state, attempted, t) -> str:
    remaining = t["ordered"] - t["shipped"] - t["cancelled"]
    unallocated = remaining - t["reserved"]
    if remaining == 0:
        if t["shipped"] == 0:
            return "cancelled"
        return "closed_short" if t["cancelled"] else "shipped"
    if state == "draft":
        return "draft"
    if unallocated == 0:
        return "part_shipped" if t["shipped"] else "allocated"
    if attempted:
        return "backordered"
    return "part_shipped" if t["shipped"] else "awaiting_allocation"


def purchase_status(state, ordered, received, cancelled) -> str:
    if ordered - received - cancelled == 0:
        if received == 0:
            return "cancelled"
        return "closed_short" if cancelled else "received"
    if state == "draft":
        return "draft"
    return "part_received" if received else "open"


def current_sales_status(conn, order_id):
    o = conn.execute("SELECT state, allocation_attempted FROM sales_orders WHERE id=?", (order_id,)).fetchone()
    return sales_status(o["state"], o["allocation_attempted"], sales_totals(conn, order_id))


def current_purchase_status(conn, order_id):
    o = conn.execute("SELECT state FROM purchase_orders WHERE id=?", (order_id,)).fetchone()
    t = conn.execute("SELECT SUM(ordered) o, SUM(received) r, SUM(cancelled) c FROM purchase_order_lines"
                     " WHERE order_id=?", (order_id,)).fetchone()
    return purchase_status(o["state"], t["o"], t["r"], t["c"])
