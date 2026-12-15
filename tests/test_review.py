"""Regressions for defects found in self-review."""
from warehouse import queries
from warehouse.common import Conflict, DomainError
from warehouse.seed import seed

from .helpers import DbTest


class Review(DbTest):
    def test_cancellation_cannot_be_erased_by_editing_the_draft(self):
        for kind, partner in (("sales", {"customer_id": self.customers[0]}),
                              ("purchase", {"supplier_id": self.supplier})):
            lines = [{"product_id": self.products["W-100"], "quantity": 5}]
            oid = self.do(f"{kind}.save", {**partner, "lines": lines})["id"]
            self.do(f"{kind}.cancel", {"id": oid, "reason": "not wanted"})
            detail = self.read(getattr(queries, f"{kind}_detail"), oid)
            with self.assertRaises(DomainError):
                self.do(f"{kind}.save", {**partner, "id": oid, "version": detail["order"]["version"], "lines": lines})
            self.assertEqual(self.read(getattr(queries, f"{kind}_detail"), oid)["lines"][0]["cancelled"], 5)

    def test_identifiers_with_history_are_frozen(self):
        w = {"id": self.products["W-100"], "sku": "W-100", "name": "Widget", "unit": "each", "reorder_point": 25}
        self.do("product.save", {**w, "name": "Widget mk2", "reorder_point": 3})  # descriptive edits are fine
        for change in ({"unit": "box of 12"}, {"sku": "W-101"}):
            with self.assertRaises(Conflict):
                self.do("product.save", {**w, **change})
        with self.assertRaises(Conflict):
            self.do("location.save", {"id": self.bins["A-01"], "code": "Z-99", "description": ""})
        unused = self.do("location.save", {"code": "C-01", "description": ""})["id"]
        self.do("location.save", {"id": unused, "code": "C-02", "description": "renamed before use"})

    def test_release_clears_backorder_label_but_shortage_keeps_it(self):
        oid = self.order(120)
        self.do("sales.allocate", {"id": oid})
        status = lambda: self.read(queries.sales_detail, oid)["order"]["status"]
        self.assertEqual(status(), "backordered")
        self.do("sales.release", {"id": oid, "lines": [{"line_id": self.line(oid)["id"], "quantity": 100}]})
        self.assertEqual(status(), "awaiting_allocation")

    def test_missing_choice_message_and_seed_is_repeatable(self):
        po, line = self.purchase(5)
        with self.assertRaisesRegex(DomainError, "Choose a location"):
            self.do("purchase.receive", {"id": po, "lines": [{"line_id": line, "quantity": 1, "location_id": None}]})
        before = self.snapshot()
        self.assertFalse(seed(self.db))
        self.assertEqual(self.snapshot(), before)

    def test_bin_contents_and_full_history_search(self):
        rows = self.read(queries.stock_summary)
        self.assertIn(("S-400", 0), [(r["sku"], r["on_hand"]) for r in rows])
        self.assertIn("S-400,Sealant tube,each,,0,0,0", self.read(queries.export_csv, "stock"))
        w, a = self.products["W-100"], self.bins["A-01"]
        self.do("stock.adjust", {"product_id": w, "location_id": a, "delta": -1, "reason": "needle-in-history"})
        for _ in range(3):
            self.do("stock.adjust", {"product_id": w, "location_id": a, "delta": 1, "reason": "filler"})
        with_search = self.read(lambda c: queries.movements(c, search="needle-in", limit=2))
        self.assertEqual([m["reason"] for m in with_search], ["needle-in-history"])
