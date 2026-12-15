"""Operational screens read consistent SQLite snapshots."""

from .service import find, rows


STOCK_TOTALS = """
WITH totals AS (
    SELECT product_id, SUM(on_hand) AS on_hand, SUM(reserved) AS reserved
    FROM stock WHERE (? IS NULL OR bin_id=?) GROUP BY product_id
)
SELECT p.*, COALESCE(t.on_hand,0) AS on_hand, COALESCE(t.reserved,0) AS reserved,
       COALESCE(t.on_hand-t.reserved,0) AS available
FROM product p LEFT JOIN totals t ON t.product_id=p.id
"""


def dashboard(db):
    tally = dict(db.execute("""SELECT COUNT(*) AS open_orders,
        COUNT(*) FILTER (WHERE kind='purchase') AS receiving,
        COUNT(*) FILTER (WHERE kind='sale' AND reserved>0) AS shipping,
        COUNT(*) FILTER (WHERE kind='sale' AND remaining>reserved) AS backordered,
        COUNT(*) FILTER (WHERE due<date('now','localtime')) AS late
        FROM order_totals WHERE submitted=1 AND remaining>0""").fetchone())
    tally.update(dict(db.execute("""SELECT COUNT(*) AS skus,
        COUNT(*) FILTER (WHERE available<=reorder_point) AS low,
        COALESCE(SUM(on_hand),0) AS on_hand, COALESCE(SUM(reserved),0) AS reserved,
        COALESCE(SUM(available),0) AS available
        FROM (""" + STOCK_TOTALS + ")", (None, None)).fetchone()))
    work = rows(db, """SELECT * FROM order_totals WHERE submitted=1 AND remaining>0
        ORDER BY due IS NULL, due, id DESC LIMIT 8""")
    movements = ledger(db, limit=6)
    return {"counts": tally, "work": work, "recent": movements}


def catalog(db):
    return {
        "products": rows(db, "SELECT * FROM product ORDER BY sku"),
        "bins": rows(db, "SELECT * FROM bin ORDER BY code"),
        "parties": rows(db, "SELECT * FROM party ORDER BY kind,name"),
    }


def inventory(db, *, query="", bin_id=None, low=False, limit=50, offset=0):
    # instr uses literal fragments, so punctuation does not act as a wildcard.
    return rows(db, f"""SELECT * FROM ({STOCK_TOTALS})
        WHERE (instr(lower(sku),lower(?)) OR instr(lower(name),lower(?)))
          AND (?=0 OR available<=reorder_point)
        ORDER BY sku LIMIT ? OFFSET ?""", (bin_id, bin_id, query, query, low, limit, offset))


def product_detail(db, product_id):
    product = dict(find(db, "SELECT * FROM product WHERE id=?", (product_id,), "Product"))
    product["bins"] = rows(db, """SELECT b.*, COALESCE(s.on_hand,0) AS on_hand,
        COALESCE(s.reserved,0) AS reserved, COALESCE(s.on_hand-s.reserved,0) AS available
        FROM bin b LEFT JOIN stock s ON s.bin_id=b.id AND s.product_id=? ORDER BY b.code""", (product_id,))
    product["reservations"] = rows(db, """SELECT r.qty, b.code, o.id AS order_id, o.party, o.status
        FROM reservation r JOIN bin b ON b.id=r.bin_id JOIN line l ON l.id=r.line_id
        JOIN order_totals o ON o.id=l.order_id WHERE r.product_id=? ORDER BY b.code,o.id""", (product_id,))
    return product


WORK_FILTERS = {
    "all": "1",
    "open": "submitted=1 AND remaining>0",
    "draft": "status='Draft'",
    "receiving": "kind='purchase' AND submitted=1 AND remaining>0",
    "shipping": "kind='sale' AND submitted=1 AND reserved>0",
    "backordered": "kind='sale' AND submitted=1 AND remaining>reserved",
    "late": "submitted=1 AND remaining>0 AND due<date('now','localtime')",
    "closed": "remaining=0",
}


def orders(db, *, kind, stage, query, limit, offset):
    return rows(db, f"""SELECT * FROM order_totals o
        WHERE (?='' OR kind=?) AND ({WORK_FILTERS[stage]})
          AND (instr(lower(reference),lower(?)) OR instr(lower(party),lower(?))
               OR CAST(o.id AS TEXT)=?
               OR instr(lower((CASE kind WHEN 'purchase' THEN 'PO-' ELSE 'SO-' END) || printf('%04d',o.id)),lower(?))
               OR EXISTS(
                 SELECT 1 FROM line l JOIN product p ON p.id=l.product_id
                 WHERE l.order_id=o.id AND instr(lower(p.sku),lower(?))))
        ORDER BY CASE WHEN remaining>0 THEN 0 ELSE 1 END, due IS NULL, due, id DESC LIMIT ? OFFSET ?""",
                (kind, kind, query, query, query, query, query, limit, offset))


def order_detail(db, order_id):
    order = dict(find(db, "SELECT * FROM order_totals WHERE id=?", (order_id,), "Order"))
    order["lines"] = rows(db, """SELECT l.*, p.sku,p.name,p.unit FROM line_totals l
        JOIN product p ON p.id=l.product_id WHERE l.order_id=? ORDER BY l.id""", (order_id,))
    order["picks"] = rows(db, """SELECT r.*, b.code,p.sku FROM reservation r JOIN bin b ON b.id=r.bin_id
        JOIN product p ON p.id=r.product_id JOIN line l ON l.id=r.line_id
        WHERE l.order_id=? ORDER BY l.id,b.code""", (order_id,))
    order["history"] = rows(db, """SELECT e.*, o.kind, o.created, o.reason
        FROM order_event e JOIN operation o ON o.id=e.operation_id WHERE e.order_id=? ORDER BY e.id DESC""",
                            (order_id,))
    order["shipments"] = rows(db, """SELECT m.id, m.operation_id, op.created, p.sku,b.code,-m.on_hand_delta AS qty,
        COALESCE((SELECT SUM(ret.on_hand_delta) FROM movement ret WHERE ret.shipment_id=m.id),0) AS returned
        FROM movement m JOIN operation op ON op.id=m.operation_id JOIN product p ON p.id=m.product_id
        JOIN bin b ON b.id=m.bin_id JOIN line l ON l.id=m.line_id WHERE l.order_id=? AND op.kind='ship'
        ORDER BY m.id DESC""", (order_id,))
    order["movements"] = ledger(db, order_id=order_id, limit=20)
    return order


def ledger(db, *, query="", bin_id=None, product_id=None, order_id=None, kind="", limit=50, offset=0):
    return rows(db, """SELECT m.*,o.kind,o.created,o.reason,p.sku,b.code,l.order_id, ord.kind AS order_kind
        FROM movement m JOIN operation o ON o.id=m.operation_id JOIN product p ON p.id=m.product_id
        JOIN bin b ON b.id=m.bin_id LEFT JOIN line l ON l.id=m.line_id LEFT JOIN orders ord ON ord.id=l.order_id
        WHERE (?='' OR o.kind=?) AND (? IS NULL OR m.bin_id=?) AND (? IS NULL OR m.product_id=?)
         AND (? IS NULL OR l.order_id=?) AND (instr(lower(p.sku),lower(?)) OR instr(lower(b.code),lower(?))
              OR instr(lower(o.reason),lower(?)) OR CAST(o.id AS TEXT)=?)
        ORDER BY m.id DESC LIMIT ? OFFSET ?""",
                (kind, kind, bin_id, bin_id, product_id, product_id, order_id, order_id,
                 query, query, query, query, limit, offset))


RECON_STOCK = """
WITH ledger AS (
    SELECT product_id,bin_id,SUM(on_hand_delta) AS hand,SUM(reserved_delta) AS held FROM movement GROUP BY 1,2
), allocated AS (
    SELECT product_id,bin_id,SUM(qty) AS held FROM reservation GROUP BY 1,2
), keys AS (
    SELECT product_id,bin_id FROM stock UNION SELECT product_id,bin_id FROM ledger
    UNION SELECT product_id,bin_id FROM allocated
)
SELECT p.sku,b.code,COALESCE(s.on_hand,0) AS physical,COALESCE(l.hand,0) AS ledger_physical,
       COALESCE(s.reserved,0) AS reserved,COALESCE(l.held,0) AS ledger_reserved,
       COALESCE(a.held,0) AS allocation_reserved
FROM keys k JOIN product p ON p.id=k.product_id JOIN bin b ON b.id=k.bin_id
LEFT JOIN stock s USING (product_id,bin_id) LEFT JOIN ledger l USING (product_id,bin_id)
LEFT JOIN allocated a USING (product_id,bin_id) ORDER BY p.sku,b.code
"""


def reconcile(db):
    comparisons = rows(db, RECON_STOCK)
    stock_errors = [r for r in comparisons if
                    r["physical"] != r["ledger_physical"] or
                    r["reserved"] != r["ledger_reserved"] or
                    r["reserved"] != r["allocation_reserved"]]
    reservations = rows(db, """WITH ledger AS (
        SELECT line_id,bin_id,SUM(reserved_delta) AS held FROM movement
        WHERE line_id IS NOT NULL AND reserved_delta!=0 GROUP BY 1,2
    ), keys AS (SELECT line_id,bin_id FROM reservation UNION SELECT line_id,bin_id FROM ledger)
    SELECT l.order_id,l.id AS line_id,p.sku,b.code,COALESCE(r.qty,0) AS actual,COALESCE(a.held,0) AS expected
    FROM keys k JOIN line l ON l.id=k.line_id JOIN bin b ON b.id=k.bin_id JOIN product p ON p.id=l.product_id
    LEFT JOIN reservation r USING (line_id,bin_id) LEFT JOIN ledger a USING (line_id,bin_id)
    WHERE actual!=expected ORDER BY l.order_id,l.id,b.code""")
    line_errors = rows(db, """WITH posted AS (
        SELECT line_id,SUM(fulfilled_delta) AS total FROM movement GROUP BY line_id
    ), canceled AS (
        SELECT CAST(change.key AS INTEGER) AS line_id,SUM(change.value) AS total
        FROM order_event e JOIN json_each(e.detail,'$.canceled_by_line') AS change GROUP BY 1
    )
    SELECT l.order_id,l.id AS line_id,p.sku,l.fulfilled,COALESCE(m.total,0) AS ledger_fulfilled,
        l.canceled,COALESCE(c.total,0) AS audit_canceled,l.reserved,l.remaining
    FROM line_totals l JOIN product p ON p.id=l.product_id
    LEFT JOIN posted m ON m.line_id=l.id LEFT JOIN canceled c ON c.line_id=l.id
    WHERE l.fulfilled!=ledger_fulfilled OR l.canceled!=audit_canceled OR l.reserved>l.remaining""")
    foreign_keys = rows(db, "PRAGMA foreign_key_check")
    return {"balanced": not (stock_errors or reservations or line_errors or foreign_keys),
            "comparisons": comparisons, "stock_errors": stock_errors, "reservation_errors": reservations,
            "line_errors": line_errors, "foreign_key_errors": foreign_keys}


def inventory_export(db):
    return rows(db, """SELECT p.sku,p.name,p.unit,b.code AS bin,s.on_hand,s.reserved,s.on_hand-s.reserved AS available
        FROM stock s JOIN product p ON p.id=s.product_id JOIN bin b ON b.id=s.bin_id ORDER BY p.sku,b.code""")
