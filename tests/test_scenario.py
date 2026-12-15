"""Fixture checks and the full WAREHOUSE-001 benchmark scenario."""

import unittest

from base import DomainCase
from app import catalog, ledger, operations, purchasing, reporting, returns, sales
from app.errors import ConflictError


class FixtureTests(DomainCase):
    def test_initial_fixture(self):
        self.assertEqual(self.stock_map("W-100"), {"A-01": (60, 0), "B-01": (40, 0), "C-01": (0, 0)})
        self.assertEqual(self.stock_map("G-200"), {"A-01": (20, 0), "B-01": (0, 0), "C-01": (0, 0)})
        self.assertGreaterEqual(len(self.locations), 2)
        self.assertGreaterEqual(len(self.suppliers), 1)
        self.assertEqual(len(self.customers), 2)
        w = self.product("W-100")
        self.assertEqual((w["on_hand"], w["reserved"], w["available"]), (100, 0, 100))
        self.assertEqual(reporting.reconcile(self.db)["issue_count"], 0)
        self.assertEqual(len(ledger.list_movements(self.db, movement_type="OPENING")), 7)
        low = {p["sku"] for p in catalog.list_products(self.db, low_only=True)}
        self.assertIn("P-300", low)
        self.assertNotIn("W-100", low)


class ScenarioTests(DomainCase):
    def test_full_benchmark_scenario(self):
        state = self.steps_1_2()
        state.update(self.step_3(state))
        self.step_4(state)

    def steps_1_2(self):
        # 1. two orders compete for 100 available W-100
        so1 = self.so([("W-100", 75)])
        so1_line = so1["lines"][0]["id"]
        r1 = sales.allocate_sales_order(self.db, so1["id"], {"idempotency_key": "alloc-1"})
        self.assertEqual(r1["allocated_total"], 75)
        self.assertEqual({a["location_code"]: a["qty"] for a in r1["allocations"]}, {"A-01": 60, "B-01": 15})
        so2 = self.so([("W-100", 40)], customer="CUST-002")
        so2_line = so2["lines"][0]["id"]
        r2 = sales.allocate_sales_order(self.db, so2["id"], {"idempotency_key": "alloc-2"})
        self.assertEqual(r2["allocated_total"], 25)
        self.assertEqual(r2["order"]["lines"][0]["qty_backordered"], 15)
        self.assertEqual(r2["order"]["totals"]["reserved"], 25)  # 40 ordered, 25 allocated, 15 backordered
        w = self.product("W-100")
        self.assertEqual((w["on_hand"], w["reserved"], w["available"]), (100, 100, 0))

        # 2. receive 10 of a 30-unit PO into B-01; allocate 10 more to order 2
        po = self.po([("W-100", 30)], expected_date="2027-01-01")
        self.assertEqual(po["status"], "OPEN")
        po_line = po["lines"][0]["id"]
        rec = purchasing.receive_purchase_order(self.db, po["id"], {
            "idempotency_key": "rcpt-1", "note": "first drop",
            "lines": [{"po_line_id": po_line, "quantity": 10, "location_id": self.loc("B-01")}]})
        self.assertEqual(rec["order"]["status"], "PARTIALLY_RECEIVED")
        self.assertEqual(rec["order"]["lines"][0]["qty_outstanding"], 20)
        self.assertEqual(self.stock_map("W-100"), {"A-01": (60, 60), "B-01": (50, 40), "C-01": (0, 0)})
        r3 = sales.allocate_sales_order(self.db, so2["id"], {"idempotency_key": "alloc-3"})
        self.assertEqual(r3["allocated_total"], 10)
        self.assertEqual(r3["backordered_total"], 5)
        w = self.product("W-100")
        self.assertEqual((w["on_hand"], w["reserved"], w["available"]), (110, 110, 0))
        self.assertEqual(sales.get_sales_order(self.db, so2["id"])["lines"][0]["qty_backordered"], 5)
        self.assert_reconciles()
        return {"so1": so1["id"], "so1_line": so1_line, "so2": so2["id"], "so2_line": so2_line,
                "po": po["id"], "po_line": po_line}

    def step_3(self, state):
        # 3. ship 20 from first order; cancel its unshipped balance
        so1_id, so1_line = state["so1"], state["so1_line"]
        ship = sales.ship_sales_order(self.db, so1_id, {
            "idempotency_key": "ship-1", "lines": [{"order_line_id": so1_line, "quantity": 20}]})
        self.assertTrue(ship["shipment"]["shipment_no"].startswith("SHP-"))
        w = self.product("W-100")
        self.assertEqual((w["on_hand"], w["reserved"], w["available"]), (90, 90, 0))
        line = sales.get_sales_order(self.db, so1_id)["lines"][0]
        self.assertEqual((line["qty_shipped"], line["qty_reserved"], line["qty_remaining"]), (20, 55, 55))
        cancel = sales.cancel_sales_order(self.db, so1_id, {"idempotency_key": "cancel-1", "reason": "customer cut"})
        self.assertEqual((cancel["released_reserved"], cancel["canceled_units"]), (55, 55))
        self.assertEqual(cancel["order"]["status"], "CANCELED")
        w = self.product("W-100")
        self.assertEqual((w["on_hand"], w["reserved"], w["available"]), (90, 35, 55))
        so1_final = sales.get_sales_order(self.db, so1_id)
        line = so1_final["lines"][0]
        self.assertEqual((line["qty_shipped"], line["qty_canceled"], line["qty_reserved"]), (20, 55, 0))
        self.assertEqual(len(so1_final["shipments"]), 1)
        self.assertEqual(so1_final["shipments"][0]["totals"]["shipped"], 20)
        state["shipment_id"] = so1_final["shipments"][0]["id"]
        state["ship_line_id"] = so1_final["shipments"][0]["lines"][0]["id"]
        self.assertEqual(so1_final["shipments"][0]["lines"][0]["qty_returnable"], 20)
        return {"shipment": state["shipment_id"], "ship_line": state["ship_line_id"]}

    def step_4(self, state):
        so1_id, so2_id = state["so1"], state["so2"]
        shipment_id, ship_line_id = state["shipment_id"], state["ship_line_id"]
        ret = returns.create_return(self.db, {
            "idempotency_key": "return-1", "shipment_id": shipment_id,
            "location_id": self.loc("A-01"), "note": "units OK",
            "lines": [{"shipment_line_id": ship_line_id, "quantity": 5}]})
        self.assertEqual(ret["return"]["total_qty"], 5)
        self.assertTrue(ret["return"]["return_no"].startswith("RET-"))
        w = self.product("W-100")
        self.assertEqual((w["on_hand"], w["reserved"], w["available"]), (95, 35, 60))
        so1_after = sales.get_sales_order(self.db, so1_id)
        self.assertEqual(so1_after["status"], "CANCELED")
        self.assertEqual(so1_after["lines"][0]["qty_remaining"], 0)
        self.assertEqual(so1_after["lines"][0]["qty_shipped"], 20)
        self.assertEqual(so1_after["shipments"][0]["lines"][0]["qty_returned"], 5)
        self.assertEqual(so1_after["shipments"][0]["lines"][0]["qty_returnable"], 15)
        with self.assertRaises(ConflictError) as ctx:
            returns.create_return(self.db, {
                "idempotency_key": "return-2", "shipment_id": shipment_id,
                "location_id": self.loc("A-01"),
                "lines": [{"shipment_line_id": ship_line_id, "quantity": 16}]})
        self.assertEqual(ctx.exception.code, "EXCESSIVE_RETURN")
        w = self.product("W-100")
        self.assertEqual((w["on_hand"], w["reserved"], w["available"]), (95, 35, 60))
        before = self.stock_map("W-100")
        tr = operations.transfer_stock(self.db, {
            "idempotency_key": "transfer-1", "product_id": self.sku("W-100"),
            "from_location_id": self.loc("B-01"), "to_location_id": self.loc("A-01"),
            "quantity": 10, "reason": "rebalance for picking"})
        self.assertEqual(tr["transfer"]["transfer_no"], "TRF-0001")
        after = self.stock_map("W-100")
        self.assertEqual(after, {"A-01": (55, 0), "B-01": (40, 35), "C-01": (0, 0)})  # A-01: 40 + 5 returned + 10 transfer
        self.assertEqual(sum(v[0] for v in before.values()), sum(v[0] for v in after.values()))
        self.assertEqual(sum(v[1] for v in before.values()), sum(v[1] for v in after.values()))
        w = self.product("W-100")
        self.assertEqual((w["on_hand"], w["reserved"], w["available"]), (95, 35, 60))
        rec = self.assert_reconciles()
        self.assertEqual(rec["totals"]["ledger_on_hand"], 160)  # 165 opening - 20 shipped + 10 received + 5 returned
        self.assertEqual(rec["totals"]["ledger_reserved"], 35)
        so2_final = sales.get_sales_order(self.db, so2_id)
        self.assertEqual(so2_final["status"], "OPEN")
        self.assertEqual((so2_final["totals"]["reserved"], so2_final["totals"]["backordered"]), (35, 5))
