"""The README's representative scenario, with its expected numbers, and core rules."""
from warehouse import queries
from warehouse.common import Conflict, DomainError

from .helpers import DbTest


class Scenario(DbTest):
    def test_representative_scenario(self):
        self.assertEqual(self.totals(), (100, 0, 100))
        self.assertEqual(self.totals("G-200"), (20, 0, 20))
        first, second = self.order(75), self.order(40)
        self.do("sales.allocate", {"id": first})
        self.assertEqual(self.do("sales.allocate", {"id": second})["short"], 15)
        self.assertEqual(self.totals(), (100, 100, 0))
        self.assertEqual(self.read(queries.sales_detail, second)["order"]["status"], "backordered")

        po, po_line = self.purchase(30)
        self.do("purchase.receive", {"id": po, "lines": [
            {"line_id": po_line, "quantity": 10, "location_id": self.bins["B-01"]}]})
        self.assertEqual(self.read(queries.purchase_detail, po)["lines"][0]["outstanding"], 20)
        self.do("sales.allocate", {"id": second, "lines": [{"line_id": self.line(second)["id"], "quantity": 10}]})
        self.assertEqual(self.totals(), (110, 110, 0))
        self.assertEqual(self.line(second)["unallocated"], 5)

        shipment = self.do("sales.ship", {"id": first, "lines": [{"line_id": self.line(first)["id"], "quantity": 20}]})
        self.assertEqual(self.totals(), (90, 90, 0))
        self.assertEqual(self.line(first)["reserved"], 55)
        self.assertEqual(self.line(first)["remaining"], 55)
        self.do("sales.cancel", {"id": first, "reason": "customer changed mind"})
        self.assertEqual(self.totals(), (90, 35, 55))
        line = self.line(first)
        self.assertEqual((line["shipped"], line["cancelled"], line["remaining"]), (20, 55, 0))

        source = self.read(queries.sales_detail, first)["shipment_lines"][0]
        self.assertEqual(source["shipment_id"], shipment["shipment_id"])
        back = {"shipment_line_id": source["id"], "location_id": self.bins["A-01"], "reason": "unused"}
        self.do("sales.return", {**back, "quantity": 5})
        self.assertEqual(self.totals(), (95, 35, 60))
        self.assertEqual(self.read(queries.sales_detail, first)["order"]["status"], "closed_short")
        with self.assertRaises(DomainError):
            self.do("sales.return", {**back, "quantity": 16})

        self.do("stock.transfer", {"product_id": self.products["W-100"], "quantity": 10,
                                   "from_location_id": self.bins["A-01"], "to_location_id": self.bins["B-01"]})
        self.assertEqual(self.totals(), (95, 35, 60))
        self.assert_reconciled()


class Rules(DbTest):
    def rejected(self, command, payload, error=DomainError, key=None):
        before = self.snapshot()
        with self.assertRaises(error):
            self.do(command, payload, key)
        self.assertEqual(self.snapshot(), before, "a rejected operation changed state")

    def test_over_receipt_and_bad_quantities(self):
        po, line = self.purchase(30)
        for quantity in (31, 0, -1, 2.5, "5", True, None, 10**30):
            self.rejected("purchase.receive", {"id": po, "lines": [
                {"line_id": line, "quantity": quantity, "location_id": self.bins["A-01"]}]})
        # Two entries for one line may not exceed the outstanding quantity together.
        entry = {"line_id": line, "quantity": 20, "location_id": self.bins["A-01"]}
        self.rejected("purchase.receive", {"id": po, "lines": [entry, entry]})

    def test_adjust_and_transfer_cannot_break_commitments(self):
        oid = self.order(55)
        self.do("sales.allocate", {"id": oid})  # A-01 holds 60: 55 reserved
        w, a, b = self.products["W-100"], self.bins["A-01"], self.bins["B-01"]
        self.rejected("stock.adjust", {"product_id": w, "location_id": a, "delta": -6, "reason": "damaged"})
        self.rejected("stock.adjust", {"product_id": w, "location_id": a, "delta": -1, "reason": " "})
        self.rejected("stock.transfer", {"product_id": w, "from_location_id": a, "to_location_id": b, "quantity": 6})
        self.rejected("stock.transfer", {"product_id": w, "from_location_id": a, "to_location_id": a, "quantity": 1})
        self.rejected("stock.adjust", {"product_id": w, "location_id": a, "counted": 59, "expected": 61,
                                       "reason": "stale count"})
        self.assertEqual(self.do("stock.adjust", {"product_id": w, "location_id": a, "counted": 58,
                                                  "expected": 60, "reason": "cycle count"})["delta"], -2)
        self.assert_reconciled()

    def test_allocation_spans_bins_and_release_returns_it(self):
        oid = self.order(75)
        self.do("sales.allocate", {"id": oid})
        self.assertEqual({b["code"]: b["quantity"] for b in self.line(oid)["bins"]}, {"A-01": 60, "B-01": 15})
        self.do("sales.allocate", {"id": oid})  # nothing left to want
        self.assertEqual(self.totals()[1], 75)
        self.do("sales.release", {"id": oid, "lines": [{"line_id": self.line(oid)["id"], "quantity": 20}]})
        self.assertEqual({b["code"]: b["quantity"] for b in self.line(oid)["bins"]}, {"A-01": 55})
        self.assert_reconciled()

    def test_partial_cancel_keeps_needed_reservations(self):
        oid = self.order(120)
        self.do("sales.allocate", {"id": oid})  # 100 reserved, 20 backordered
        line = self.line(oid)["id"]
        self.do("sales.cancel", {"id": oid, "reason": "trim", "lines": [{"line_id": line, "quantity": 30}]})
        self.assertEqual((self.line(oid)["reserved"], self.line(oid)["unallocated"]), (90, 0))
        self.assert_reconciled()

    def test_cannot_ship_unreserved_or_edit_posted_order(self):
        oid = self.order(10)
        self.rejected("sales.ship", {"id": oid, "lines": [{"line_id": self.line(oid)["id"], "quantity": 1}]})
        version = self.read(queries.sales_detail, oid)["order"]["version"]
        self.rejected("sales.save", {"id": oid, "version": version, "customer_id": self.customers[0],
                                     "lines": [{"product_id": self.products["W-100"], "quantity": 1}]})

    def test_stale_draft_edit_rejected(self):
        oid = self.order(10, confirm=False)
        edit = {"id": oid, "version": 1, "customer_id": self.customers[0],
                "lines": [{"product_id": self.products["W-100"], "quantity": 12}]}
        self.do("sales.save", edit)
        self.rejected("sales.save", edit, Conflict)

    def test_scrapped_return_adds_no_stock(self):
        oid = self.order(10)
        self.do("sales.allocate", {"id": oid})
        self.do("sales.ship", {"id": oid, "lines": [{"line_id": self.line(oid)["id"], "quantity": 10}]})
        source = self.read(queries.sales_detail, oid)["shipment_lines"][0]["id"]
        payload = {"shipment_line_id": source, "quantity": 10, "disposition": "scrap", "reason": "broken"}
        self.do("sales.return", payload)
        self.assertEqual(self.totals(), (90, 0, 90))
        self.assertEqual(self.line(oid)["unallocated"], 0, "returns must not reopen demand")
        self.rejected("sales.return", {**payload, "quantity": 1})
        self.assert_reconciled()

    def test_duplicate_sku_and_opening(self):
        self.rejected("product.save", {"sku": "w-100", "name": "dupe", "unit": "each"}, Conflict)
        self.rejected("stock.opening", {"product_id": self.products["W-100"],
                                        "location_id": self.bins["A-01"], "quantity": 5})
