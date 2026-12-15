"""Junk input to every command: always a clean rejection or a consistent success, never a crash."""
import random

from warehouse.commands import REGISTRY
from warehouse.common import DomainError

from .helpers import DbTest

FIELDS = ["id", "lines", "line_id", "product_id", "location_id", "from_location_id", "to_location_id",
          "customer_id", "supplier_id", "shipment_line_id", "quantity", "delta", "counted", "expected",
          "version", "reason", "note", "reference", "sku", "code", "name", "unit", "reorder_point",
          "contact", "description", "due_date", "expected_date", "disposition"]
VALUES = [None, True, False, 0, 1, 2, 5, -1, 10**30, 2.5, "", "x", "1", "2026-13-45", "20260101",
          "a" * 500, "\ud800", "'; DROP TABLE stock;--", [], [1], {}, [{}], "restock"]


class Fuzz(DbTest):
    def test_random_payloads(self):
        rng = random.Random(2026)
        order = self.order(30)
        self.do("sales.allocate", {"id": order})
        self.do("sales.ship", {"id": order, "lines": [{"line_id": self.line(order)["id"], "quantity": 5}]})
        self.purchase(10)
        value = lambda: rng.choice(VALUES)
        entry = lambda: {f: rng.choice([1, 2, value()]) for f in rng.sample(FIELDS, 8)}
        crashes, accepted = set(), 0
        for name in sorted(REGISTRY):
            for _ in range(40):
                payload = {f: rng.choice([1, 1, 2, value()]) for f in rng.sample(FIELDS, rng.randint(0, 14))}
                if rng.random() < 0.6:
                    payload["lines"] = [entry() for _ in range(rng.randint(1, 3))]
                try:
                    self.do(name, payload)
                    accepted += 1
                except DomainError:
                    pass
                except Exception as error:
                    crashes.add((name, type(error).__name__, str(error)[:90]))
        self.assertEqual(sorted(crashes), [])
        self.assertGreater(accepted, 0)
        self.assert_reconciled()

    def test_text_that_cannot_be_stored_is_rejected_cleanly(self):
        before = self.snapshot()
        with self.assertRaises(DomainError):
            self.do("customer.save", {"name": "bad \ud800 text"})
        self.assertEqual(self.snapshot(), before)
