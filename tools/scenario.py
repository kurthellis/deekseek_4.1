"""Run the README's representative scenario on a fresh temporary database and print
expected against observed values.  python tools/scenario.py"""
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from warehouse import queries, reconcile  # noqa: E402
from warehouse.commands import execute  # noqa: E402
from warehouse.common import DomainError  # noqa: E402
from warehouse.db import migrate, read_snapshot  # noqa: E402
from warehouse.seed import seed  # noqa: E402

folder = Path(tempfile.mkdtemp(prefix="wh-scenario-"))
db = folder / "scenario.db"
migrate(db)
seed(db)
failures, counter = [], iter(range(1000))


def do(command, payload, key=None):
    return execute(db, command, payload, key or f"scenario-{next(counter):04d}")


def read(fn, *args):
    with read_snapshot(db) as conn:
        return fn(conn, *args)


def check(label, expected, observed):
    ok = expected == observed
    failures.extend([] if ok else [label])
    print(f"| {label} | {expected} | {observed} | {'PASS' if ok else 'FAIL'} |")


def widget():
    p = next(x for x in read(queries.stock_summary) if x["sku"] == "W-100")
    return p["on_hand"], p["reserved"], p["available"]


def rejected(command, payload):
    before = widget()
    try:
        do(command, payload)
    except DomainError:
        return "rejected, unchanged" if widget() == before else "rejected, CHANGED"
    return "accepted"


master = read(queries.masterdata)
product = {p["sku"]: p["id"] for p in master["products"]}["W-100"]
bins = {b["code"]: b["id"] for b in master["locations"]}
a, b = bins["A-01"], bins["B-01"]
line = lambda order: read(queries.sales_detail, order)["lines"][0]


def new_order(quantity):
    order = do("sales.save", {"customer_id": master["customers"][0]["id"],
                              "lines": [{"product_id": product, "quantity": quantity}]})[0]["id"]
    do("sales.confirm", {"id": order})
    return order


print("W-100 values are (on hand, reserved, available).\n")
print("| Step | Expected | Observed | Result |\n|---|---|---|---|")
check("Opening stock", (100, 0, 100), widget())
first, second = new_order(75), new_order(40)
do("sales.allocate", {"id": first})
short = do("sales.allocate", {"id": second})[0]["short"]
check("1. Allocate 75 then 40", (100, 100, 0), widget())
check("1. Second order backordered", 15, short)

po = do("purchase.save", {"supplier_id": master["suppliers"][0]["id"],
                          "lines": [{"product_id": product, "quantity": 30}]})[0]["id"]
do("purchase.confirm", {"id": po})
po_line = read(queries.purchase_detail, po)["lines"][0]["id"]
receipt = {"id": po, "lines": [{"line_id": po_line, "quantity": 10, "location_id": b}]}
do("purchase.receive", receipt, "receipt-once")
do("sales.allocate", {"id": second, "lines": [{"line_id": line(second)["id"], "quantity": 10}]})
check("2. Receive 10, allocate 10", (110, 110, 0), widget())
check("2. PO outstanding", 20, read(queries.purchase_detail, po)["lines"][0]["outstanding"])
check("2. Second order unallocated", 5, line(second)["unallocated"])

shipment = {"id": first, "lines": [{"line_id": line(first)["id"], "quantity": 20}]}
do("sales.ship", shipment, "shipment-once")
check("3. Ship 20", (90, 90, 0), widget())
check("3. First order remaining reserved", 55, line(first)["reserved"])
do("sales.cancel", {"id": first, "reason": "scenario"})
check("3. Cancel balance", (90, 35, 55), widget())
check("3. Shipped history kept", 20, line(first)["shipped"])

source = read(queries.sales_detail, first)["shipment_lines"][0]["id"]
back = {"shipment_line_id": source, "location_id": a, "reason": "scenario"}
do("sales.return", {**back, "quantity": 5})
check("4. Return 5", (95, 35, 60), widget())
check("4. First order stays closed", "closed_short", read(queries.sales_detail, first)["order"]["status"])
check("4. Return another 16", "rejected, unchanged", rejected("sales.return", {**back, "quantity": 16}))
do("stock.transfer", {"product_id": product, "from_location_id": a, "to_location_id": b, "quantity": 10})
check("4. Transfer 10 A-01 to B-01", (95, 35, 60), widget())

check("5. Excessive receipt (21 of 20)", "rejected, unchanged",
      rejected("purchase.receive", {"id": po, "lines": [{"line_id": po_line, "quantity": 21, "location_id": a}]}))
check("5. Invalid adjustment (-1000)", "rejected, unchanged",
      rejected("stock.adjust", {"product_id": product, "location_id": a, "delta": -1000, "reason": "x"}))
check("5. Invalid transfer (1000)", "rejected, unchanged",
      rejected("stock.transfer", {"product_id": product, "from_location_id": a, "to_location_id": b, "quantity": 1000}))
check("5. Duplicate receipt key replays", True, do("purchase.receive", receipt, "receipt-once")[1])
check("5. Duplicate shipment key replays", True, do("sales.ship", shipment, "shipment-once")[1])
check("5. Totals after duplicates", (95, 35, 60), widget())
check("Restart (reopened database)", (95, 35, 60), widget())
check("Reconciliation", True, read(reconcile.run)["ok"])
print("\nRaces, mid-transaction crash and real process restart are exercised by python -m unittest.")
shutil.rmtree(folder, ignore_errors=True)
sys.exit(1 if failures else 0)
