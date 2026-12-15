"""Read-only comparison of current balances with the records that should produce them.

Every check is a query returning the rows that disagree. Nothing here writes."""

CHECKS = [
    ("On-hand equals movement ledger",
     """WITH k AS (SELECT product_id, location_id FROM stock UNION SELECT product_id, location_id FROM stock_movements),
        v AS (SELECT k.product_id, k.location_id,
          COALESCE((SELECT on_hand FROM stock s WHERE s.product_id=k.product_id AND s.location_id=k.location_id),0) current,
          COALESCE((SELECT SUM(quantity) FROM stock_movements m WHERE m.product_id=k.product_id AND m.location_id=k.location_id),0) ledger
          FROM k)
        SELECT p.sku, l.code bin, v.current, v.ledger FROM v JOIN products p ON p.id=v.product_id
        JOIN locations l ON l.id=v.location_id WHERE v.current <> v.ledger"""),
    ("Reserved equals reservation ledger",
     """WITH k AS (SELECT product_id, location_id FROM stock UNION SELECT product_id, location_id FROM reservation_events),
        v AS (SELECT k.product_id, k.location_id,
          COALESCE((SELECT reserved FROM stock s WHERE s.product_id=k.product_id AND s.location_id=k.location_id),0) current,
          COALESCE((SELECT SUM(quantity) FROM reservation_events e WHERE e.product_id=k.product_id AND e.location_id=k.location_id),0) ledger
          FROM k)
        SELECT p.sku, l.code bin, v.current, v.ledger FROM v JOIN products p ON p.id=v.product_id
        JOIN locations l ON l.id=v.location_id WHERE v.current <> v.ledger"""),
    ("Bin reserved equals order reservations",
     """SELECT p.sku, l.code bin, s.reserved current, COALESCE(SUM(r.quantity),0) ledger FROM stock s
        JOIN products p ON p.id=s.product_id JOIN locations l ON l.id=s.location_id
        LEFT JOIN reservations r ON r.product_id=s.product_id AND r.location_id=s.location_id
        GROUP BY s.product_id, s.location_id HAVING s.reserved <> COALESCE(SUM(r.quantity),0)"""),
    ("Order reservations equal reservation ledger",
     """SELECT r.order_line_id, r.location_id, r.quantity current,
          (SELECT COALESCE(SUM(quantity),0) FROM reservation_events e
            WHERE e.order_line_id=r.order_line_id AND e.location_id=r.location_id) ledger
        FROM reservations r WHERE current <> ledger"""),
    ("Sales line reserved equals its reservations",
     """SELECT s.order_id, s.id line_id, s.reserved current,
          (SELECT COALESCE(SUM(quantity),0) FROM reservations r WHERE r.order_line_id=s.id) ledger
        FROM sales_order_lines s WHERE current <> ledger"""),
    ("Sales line shipped equals shipments and movements",
     """SELECT s.order_id, s.id line_id, s.shipped current,
          (SELECT COALESCE(SUM(quantity),0) FROM shipment_lines x WHERE x.order_line_id=s.id) shipments,
          (SELECT COALESCE(-SUM(quantity),0) FROM stock_movements m WHERE m.so_line_id=s.id AND m.kind='shipment') ledger
        FROM sales_order_lines s WHERE current <> shipments OR current <> ledger"""),
    ("Purchase line received equals receipt movements",
     """SELECT o.order_id, o.id line_id, o.received current,
          (SELECT COALESCE(SUM(quantity),0) FROM stock_movements m WHERE m.po_line_id=o.id) ledger
        FROM purchase_order_lines o WHERE current <> ledger"""),
    ("Returned quantities equal return records and movements",
     """SELECT x.id shipment_line, x.returned current,
          (SELECT COALESCE(SUM(quantity),0) FROM returns r WHERE r.shipment_line_id=x.id) ledger
        FROM shipment_lines x WHERE current <> ledger
        UNION ALL
        SELECT s.id, (SELECT COALESCE(SUM(r.quantity),0) FROM returns r JOIN shipment_lines x ON x.id=r.shipment_line_id
                       WHERE x.order_line_id=s.id AND r.disposition='restock') current,
          (SELECT COALESCE(SUM(quantity),0) FROM stock_movements m WHERE m.so_line_id=s.id AND m.kind='return') ledger
        FROM sales_order_lines s WHERE current <> ledger"""),
    ("Transfers conserve stock",
     """SELECT operation_id, SUM(quantity) net FROM stock_movements
        WHERE kind IN ('transfer_in','transfer_out') GROUP BY operation_id HAVING net <> 0"""),
    ("No negative or over-committed balance",
     """SELECT product_id, location_id, on_hand, reserved FROM stock
        WHERE on_hand < 0 OR reserved < 0 OR reserved > on_hand"""),
]


def run(conn):
    results = []
    for name, sql in CHECKS:
        rows = [dict(r) for r in conn.execute(sql).fetchmany(100)]
        results.append({"check": name, "ok": not rows, "discrepancies": rows})
    integrity = [r[0] for r in conn.execute("PRAGMA integrity_check")]
    results.append({"check": "SQLite integrity check", "ok": integrity == ["ok"],
                    "discrepancies": [] if integrity == ["ok"] else [{"message": m} for m in integrity]})
    orphans = [dict(zip(("table", "rowid", "parent", "fk"), r)) for r in conn.execute("PRAGMA foreign_key_check")]
    results.append({"check": "Foreign keys", "ok": not orphans, "discrepancies": orphans})
    return {"ok": all(r["ok"] for r in results), "checks": results}
