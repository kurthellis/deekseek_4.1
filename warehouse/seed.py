"""Deterministic demo fixture. Every record is created through the normal service layer, so the opening
stock is an auditable OPENING operation and the ledger reconciles from the first moment.

Comparable fixture: W-100 Widget (60 in A-01, 40 in B-01), G-200 Gasket (20 in A-01), one supplier, two
customers, no reservations. Extra demo SKUs (B-300, C-400, H-500) and bin C-01 never touch W-100 or G-200."""
from __future__ import annotations

from datetime import date, timedelta

from .services import Warehouse


def seed(wh: Warehouse, extras: bool = True) -> None:
    k = "seed:"
    sup = wh.create_party("supplier", {"name": "Acme Industrial Supply", "contact": "orders@acme.example"}, k + "sup1")["id"]
    c1 = wh.create_party("customer", {"name": "Northwind Retail", "contact": "buyer@northwind.example"}, k + "cus1")["id"]
    c2 = wh.create_party("customer", {"name": "Bluebird Hardware", "contact": "ap@bluebird.example"}, k + "cus2")["id"]
    a = wh.create_location({"code": "A-01", "description": "Aisle A, bay 1 (pick face)"}, k + "locA")["id"]
    b = wh.create_location({"code": "B-01", "description": "Aisle B, bay 1 (reserve)"}, k + "locB")["id"]
    w = wh.create_product({"sku": "W-100", "name": "Widget", "unit": "ea", "reorder_point": 20}, k + "W-100")["id"]
    g = wh.create_product({"sku": "G-200", "name": "Gasket", "unit": "ea", "reorder_point": 10}, k + "G-200")["id"]
    lines = [{"product_id": w, "location_id": a, "qty": 60}, {"product_id": w, "location_id": b, "qty": 40},
             {"product_id": g, "location_id": a, "qty": 20}]
    if not extras:
        wh.opening_balance({"lines": lines}, k + "opening")
        return
    c = wh.create_location({"code": "C-01", "description": "Aisle C, bay 1 (bulk)"}, k + "locC")["id"]
    bolt = wh.create_product({"sku": "B-300", "name": "Hex bolt M8 (box of 50)", "unit": "box", "reorder_point": 15}, k + "B-300")["id"]
    cable = wh.create_product({"sku": "C-400", "name": "Cable tie 200mm (bag)", "unit": "bag", "reorder_point": 25}, k + "C-400")["id"]
    hinge = wh.create_product({"sku": "H-500", "name": "Steel hinge 75mm", "unit": "ea", "reorder_point": 8}, k + "H-500")["id"]
    lines += [{"product_id": bolt, "location_id": c, "qty": 12}, {"product_id": cable, "location_id": c, "qty": 80},
              {"product_id": hinge, "location_id": b, "qty": 30}]
    wh.opening_balance({"lines": lines}, k + "opening")
    today = date.today()
    po = wh.create_po({"supplier_id": sup, "expected_date": (today - timedelta(days=2)).isoformat(), "issue": True,
                       "note": "Demo: overdue bolt replenishment", "lines": [{"product_id": bolt, "qty": 40}]}, k + "po1")["id"]
    wh.receive_po(po, {"lines": [{"po_line_id": _line(wh, "po_line", po), "qty": 10, "location_id": c}]}, k + "po1-r1")
    so = wh.create_so({"customer_id": c2, "due_date": (today + timedelta(days=3)).isoformat(), "confirm": True,
                       "note": "Demo: ties and hinges", "lines": [{"product_id": cable, "qty": 30}, {"product_id": hinge, "qty": 10}]}, k + "so1")["id"]
    wh.allocate_so(so, {}, k + "so1-alloc")
    wh.create_so({"customer_id": c1, "due_date": (today - timedelta(days=1)).isoformat(), "confirm": True,
                  "note": "Demo: overdue bolts (short)", "lines": [{"product_id": bolt, "qty": 30}]}, k + "so2")
    wh.create_so({"customer_id": c1, "due_date": (today + timedelta(days=10)).isoformat(),
                  "note": "Demo draft", "lines": [{"product_id": hinge, "qty": 5}]}, k + "so3")


def _line(wh, table, po_id):
    conn = wh.connect()
    try:
        return conn.execute(f"SELECT id FROM {table} WHERE po_id=? ORDER BY line_no LIMIT 1", (po_id,)).fetchone()[0]
    finally:
        conn.close()


def is_empty(wh: Warehouse) -> bool:
    conn = wh.connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM op").fetchone()[0] == 0
    finally:
        conn.close()
