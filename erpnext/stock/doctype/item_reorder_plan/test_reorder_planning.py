# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return
from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.item_reorder_plan.reorder_planning import (
	calculate_area,
	calculate_item_plan,
	calculate_policy_in_background,
	get_demand_period,
	get_forecast,
	get_lead_time,
	get_purchase_pack,
	set_levels,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.utils import get_bin

COMPANY = "_Test Company"
POLICY = "_Test Reorder Policy"
AREA = "_Test Reorder Area"
PLANNING_WAREHOUSE = "_Test Warehouse Group - _TC"
WAREHOUSE = "_Test Warehouse Group-C1 - _TC"
EXCLUDED_WAREHOUSE = "_Test Warehouse Group-C2 - _TC"
OUTSIDE_WAREHOUSE = "_Test Warehouse - _TC"
NOT_DEMAND_TYPE = "_Test Reorder Not Demand"
FAST_ITEM = "_Test Reorder Item Fast"
SLOW_ITEM = "_Test Reorder Item Slow"
NEW_ITEM = "_Test Reorder Item New"
# Demand period: July 2025 to June 2026, m01 is June 2026
AS_OF_DATE = "2026-07-15"


class TestReorderPlanning(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_reorder_setup()

	def setUp(self):
		frappe.db.savepoint("before_test_reorder_planning")
		self.addCleanup(frappe.db.rollback, save_point="before_test_reorder_planning")
		clear_reorder_caches()
		self.policy = frappe.get_doc("Reorder Policy", POLICY)
		self.area = frappe.get_doc("Reorder Area", AREA)
		self.period = get_demand_period(AS_OF_DATE)

	def test_demand_period(self):
		self.assertEqual((str(self.period.from_date), str(self.period.to_date)), ("2025-07-01", "2026-06-30"))

	def test_forecast(self):
		weights = [0.3, 0.2, 0.2, 0.2, 0.1]
		# The highest (20) and lowest (0) months are dropped, then the most recent five are weighted
		self.assertAlmostEqual(get_forecast([20, 2, 4, 6, 8, 10, 0, 1], weights), 0.3 * 2 + 0.2 * 4 + 0.2 * 6 + 0.2 * 8 + 0.1 * 10)
		# Fewer than 5 months: nothing dropped, weights normalised over the months used
		self.assertAlmostEqual(get_forecast([4, 2], weights), (0.3 * 4 + 0.2 * 2) / 0.5)
		# Returns can't make a negative forecast
		self.assertEqual(get_forecast([-5, -1], weights), 0)
		self.assertEqual(get_forecast([], weights), 0)

	def test_levels(self):
		fast = frappe._dict(safety_factor=0.5, keep_min_reorder_level=0)
		area = frappe._dict(order_cycle_days=15)

		# 30 days lead time + 15 days cycle = 1.5 months: 2 x 1.5 + safety 1 = 4, plus 2 months' cover
		plan = set_levels(frappe._dict(forecast=2, lead_time_days=30, extra_cover_months=2), self.policy, fast, area)
		self.assertEqual((plan.safety_stock, plan.reorder_level, plan.max_level), (1, 4, 8))
		# The max level lasts 4 months at 2 a month
		self.assertEqual(plan.target_cover_months, 4)

		# Rounded up: 1.1 x 1.5 + 0.55 = 2.2
		plan = set_levels(frappe._dict(forecast=1.1, lead_time_days=30, extra_cover_months=1), self.policy, fast, area)
		self.assertEqual(plan.reorder_level, 3)
		# The cover is rounded normally: 1.1 months' usage is 1 unit
		self.assertEqual(plan.max_level, 4)

		# Below half a unit: no levels, unless the class keeps a minimum
		slow = frappe._dict(safety_factor=0, keep_min_reorder_level=0)
		plan = set_levels(frappe._dict(forecast=0.3, lead_time_days=30, extra_cover_months=1), self.policy, slow, area)
		self.assertEqual((plan.reorder_level, plan.max_level, plan.target_cover_months), (0, 0, 0))

		slow.keep_min_reorder_level = 1
		plan = set_levels(frappe._dict(forecast=0.3, lead_time_days=30, extra_cover_months=1), self.policy, slow, area)
		self.assertEqual((plan.reorder_level, plan.max_level, plan.target_cover_months), (1, 1, 3.3))

		# A forecast that shows as 0 gives no cover, not thousands of months
		plan = set_levels(frappe._dict(forecast=0.00003, lead_time_days=30, extra_cover_months=1), self.policy, slow, area)
		self.assertEqual((plan.max_level, plan.target_cover_months), (1, 0))

	def test_levels_in_packs(self):
		fast = frappe._dict(safety_factor=0.5, keep_min_reorder_level=1)
		area = frappe._dict(order_cycle_days=15)

		# In half-unit packs: 2.2 is 4.4 packs, up to 5 (2.5); 1.1 months' cover is 2.2 packs, rounded to 2 (1)
		plan = set_levels(frappe._dict(forecast=1.1, lead_time_days=30, extra_cover_months=1), self.policy, fast, area,
			pack=0.5)
		self.assertEqual((plan.reorder_level, plan.max_level), (2.5, 3.5))

		# The minimum is one pack, not one stock unit
		plan = set_levels(frappe._dict(forecast=0.005, lead_time_days=5, extra_cover_months=0.25), self.policy, fast,
			area, pack=0.5)
		self.assertEqual((plan.reorder_level, plan.max_level), (0.5, 0.5))

	def test_purchase_pack(self):
		item = frappe.get_doc("Item", FAST_ITEM)
		self.addCleanup(frappe.clear_document_cache, "Item", FAST_ITEM)
		frappe.db.set_value("UOM", "Box", "must_be_whole_number", 0)

		def get_pack(from_qty, to_qty):
			item.set("uom_conversion_graph", [{"from_uom": "Box", "from_qty": from_qty, "to_uom": "Nos", "to_qty": to_qty}])
			item.purchase_uom = "Box"
			item.save()
			return get_purchase_pack(frappe._dict(name=item.name, stock_uom=item.stock_uom, purchase_uom="Box"))

		# A box of half a unit is a pack, even if its UOM allows fractions: levels in half units
		self.assertEqual(get_pack(2, 1), 0.5)
		# A box of 4 units: levels stay in units, orders are rounded to boxes
		self.assertEqual(get_pack(1, 4), 1)

	def test_lead_time(self):
		supplier = frappe.get_doc("Supplier", "_Test Supplier")
		supplier.db_set("lead_time_days", 12)
		clear_reorder_caches()

		purchase = frappe._dict(lead_time_days=0, default_material_request_type="Purchase")
		self.assertEqual(get_lead_time(frappe._dict(purchase, lead_time_days=5), "_Test Supplier", self.policy),
			(5, "Item"))
		self.assertEqual(get_lead_time(purchase, "_Test Supplier", self.policy), (12, "Supplier"))
		self.assertEqual(get_lead_time(purchase, None, self.policy), (30, "Policy"))
		# Made in house or transferred: the supplier's lead time doesn't apply
		transfer = frappe._dict(purchase, default_material_request_type="Material Transfer")
		self.assertEqual(get_lead_time(transfer, "_Test Supplier", self.policy), (30, "Policy"))

	def test_item_classes(self):
		def get_plan(picks, months, actual_qty=0, first_stocked="2024-01-01"):
			item = frappe._dict(name=FAST_ITEM, item_name=FAST_ITEM, stock_uom="Nos", valuation_rate=10)
			demand = frappe._dict(picks=picks, months=months + [0] * (12 - len(months)))
			stock = frappe._dict(actual_qty=actual_qty, stock_value=actual_qty * 10)
			return calculate_item_plan(item, self.area, self.policy, self.period, demand, stock, first_stocked)

		plan = get_plan(12, [2] * 12)
		self.assertEqual((plan.movement_class, plan.forecast, plan.reorder_level, plan.max_level), ("Fast", 2, 4, 8))
		self.assertEqual((plan.lead_time_days, plan.lead_time_source), (30, "Policy"))

		self.assertEqual(get_plan(5, [1] * 5).movement_class, "Slow")

		# Stocked for 5 months: 5 picks scale to 12 a year, and only those months are forecast
		plan = get_plan(5, [1] * 5, first_stocked="2026-02-10")
		self.assertEqual((plan.movement_class, plan.forecast), ("Fast", 1))

		# First stocked within 6 months, with under 3 months of history
		plan = get_plan(2, [1, 1], actual_qty=5, first_stocked="2026-05-10")
		self.assertEqual((plan.movement_class, plan.forecast, plan.reorder_level), ("New", 0, 0))

		# More returns than sales: classed as no picks, or Inactive without stock
		self.assertEqual(get_plan(-2, [-2], actual_qty=5).movement_class, "Dead")
		self.assertEqual(get_plan(-2, [-2]).movement_class, "Inactive")
		self.assertEqual(get_plan(0, [], actual_qty=0).movement_class, "Inactive")

		# Dead doesn't propose orders: the forecast stays, the levels don't
		plan = get_plan(0, [], actual_qty=5)
		self.assertEqual((plan.movement_class, plan.reorder_level, plan.max_level), ("Dead", 0, 0))

	def test_calculate_area(self):
		make_demand()
		plans = {d.item_code: d for d in calculate_area(AREA, as_of_date=AS_OF_DATE)}
		self.assertEqual(set(plans), {FAST_ITEM, SLOW_ITEM, NEW_ITEM})

		fast = plans[FAST_ITEM]
		# 12 issues and a delivery: not the transfer, the not-demand issue or the excluded warehouse's issue
		self.assertEqual((fast.picks_12m, fast.qty_12m, fast.m01, fast.m12), (13, 26, 4, 2))
		self.assertEqual((fast.p01, fast.p02, fast.p12), (2, 1, 1))
		self.assertEqual(fast.item_group, frappe.db.get_value("Item", FAST_ITEM, "item_group"))
		self.assertEqual((fast.movement_class, fast.forecast, fast.valuation_rate), ("Fast", 2, 10))
		self.assertEqual((fast.safety_stock, fast.reorder_level, fast.max_level), (1, 4, 8))

		slow = plans[SLOW_ITEM]
		self.assertEqual((slow.picks_12m, slow.m01, slow.m04, slow.m07), (3, 1, 1, 1))
		# Under half a unit over 1.5 months: no levels. Over 1000 a unit: 1 month's cover
		self.assertEqual((slow.movement_class, slow.forecast, slow.reorder_level, slow.extra_cover_months), ("Slow", 0.3, 0, 1))

		self.assertEqual(plans[NEW_ITEM].movement_class, "New")

		# Recalculating keeps a plan's name, creation and dismissal
		name = frappe.db.get_value("Item Reorder Plan", {"item_code": FAST_ITEM, "reorder_area": AREA})
		frappe.db.set_value("Item Reorder Plan", name, {"dismissed_until_movement": 1, "dismissed_on": "2026-07-01 10:00:00",
			"creation": "2026-01-01 10:00:00"}, update_modified=False)
		calculate_area(AREA, as_of_date=AS_OF_DATE)

		plan = frappe.get_doc("Item Reorder Plan", {"item_code": FAST_ITEM, "reorder_area": AREA})
		self.assertEqual((plan.name, plan.dismissed_until_movement, str(plan.dismissed_on), str(plan.creation)),
			(name, 1, "2026-07-01 10:00:00", "2026-01-01 10:00:00"))

		# Issued again since an earlier dismissal: it no longer applies, and goes
		frappe.db.set_value("Item Reorder Plan", name, "dismissed_on", "2026-06-01 10:00:00")
		calculate_area(AREA, as_of_date=AS_OF_DATE)
		self.assertEqual(frappe.db.get_value("Item Reorder Plan", name, ["dismissed_until_movement", "dismissed_on"]),
			(0, None))
		self.assertEqual(frappe.db.count("Item Reorder Plan", {"reorder_area": AREA}), 3)

		# A plan for an item no longer planned goes
		stale = frappe.get_doc({"doctype": "Item Reorder Plan", "item_code": "_Test Item", "reorder_area": AREA,
			"company": COMPANY, "reorder_policy": POLICY})
		stale.db_insert()
		calculate_area(AREA, as_of_date=AS_OF_DATE)
		self.assertFalse(frappe.db.exists("Item Reorder Plan", stale.name))
		self.assertEqual(frappe.db.count("Item Reorder Plan", {"reorder_area": AREA}), 3)

	def test_item_filter_with_percent(self):
		# Not a query parameter
		make_demand()
		filters = [*self.area.get_item_filters(), ["Item", "item_name", "!=", "50% Off"]]
		frappe.db.set_value("Reorder Area", AREA, "item_filters", frappe.as_json(filters))
		plans = calculate_area(AREA, as_of_date=AS_OF_DATE)
		self.assertEqual({d.item_code for d in plans}, {FAST_ITEM, SLOW_ITEM, NEW_ITEM})

	def test_policy_area_failure(self):
		other_area = frappe.copy_doc(self.area)
		other_area.area_name = "_Test Reorder Area Other"
		other_area.insert()

		def fake_calculate_area(area, on_progress=None):
			frappe.db.set_value("Reorder Area", area, "order_cycle_days", 99)
			if area == AREA:
				raise ValueError("test failure")

		# The failed area is rolled back and logged; the next one is still calculated
		with (
			patch("erpnext.stock.doctype.item_reorder_plan.reorder_planning.calculate_area", side_effect=fake_calculate_area),
			patch("erpnext.stock.doctype.item_reorder_plan.reorder_planning.publish_progress") as publish,
		):
			calculate_policy_in_background(POLICY, [AREA, other_area.name])

		self.assertEqual(frappe.db.get_value("Reorder Area", AREA, "order_cycle_days"), 15)
		self.assertEqual(frappe.db.get_value("Reorder Area", other_area.name, "order_cycle_days"), 99)
		self.assertTrue(frappe.db.exists("Error Log", {"reference_doctype": "Reorder Area", "reference_name": AREA}))
		publish.assert_any_call("Reorder Area", other_area.name, 100, done=True)
		self.assertIn("1 of 2 areas", publish.call_args.kwargs["error"])

	def test_items_with_a_stock_position(self):
		make_demand()
		reserved, on_order, returned = (
			"_Test Reorder Item Reserved", "_Test Reorder Item On Order", "_Test Reorder Item Returned",
		)
		for item_code in (reserved, on_order, returned):
			make_item(item_code, {"is_stock_item": 1})

		# Delivered and returned, then moved out of the area: demand that nets to 0 still shows the year's activity
		make_stock_entry(item_code=returned, target=WAREHOUSE, qty=1, rate=10, posting_date="2026-03-01")
		delivery = create_delivery_note(item_code=returned, warehouse=WAREHOUSE, qty=1, posting_date="2026-03-05")
		sales_return = make_sales_return(delivery.name)
		sales_return.posting_date = "2026-03-10"
		sales_return.set_posting_time = 1
		sales_return.submit()
		make_stock_entry(item_code=returned, source=WAREHOUSE, target=OUTSIDE_WAREHOUSE, qty=1, posting_date="2026-03-15")

		# No stock or demand: reserved for a customer, or ordered
		get_bin(reserved, WAREHOUSE).db_set({"reserved_qty": 2, "projected_qty": -2})
		get_bin(on_order, WAREHOUSE).db_set({"ordered_qty": 3, "projected_qty": 3})

		# Disabled: shown while it has stock, without levels
		frappe.db.set_value("Item", FAST_ITEM, "disabled", 1)

		plans = {d.item_code: d for d in calculate_area(AREA, as_of_date=AS_OF_DATE)}
		self.assertEqual(set(plans), {FAST_ITEM, SLOW_ITEM, NEW_ITEM, reserved, on_order, returned})
		self.assertEqual({plans[d].movement_class for d in (reserved, on_order, returned)}, {"Inactive"})
		# The delivery and its return cancel out, and the return is counted apart
		self.assertEqual((plans[returned].picks_12m, plans[returned].returned_picks_12m), (0, 1))
		self.assertEqual((plans[FAST_ITEM].movement_class, plans[FAST_ITEM].reorder_level, plans[FAST_ITEM].max_level),
			("Fast", 0, 0))

	def test_partial_return(self):
		item_code = "_Test Reorder Item Partly Returned"
		make_item(item_code, {"is_stock_item": 1})
		make_stock_entry(item_code=item_code, target=WAREHOUSE, qty=5, rate=10, posting_date="2026-03-01")
		delivery = create_delivery_note(item_code=item_code, warehouse=WAREHOUSE, qty=5, posting_date="2026-03-05")

		# 2 of the 5 back: still a pick
		sales_return = make_sales_return(delivery.name)
		sales_return.items[0].qty = -2
		sales_return.posting_date = "2026-03-10"
		sales_return.set_posting_time = 1
		sales_return.submit()

		plan = next(d for d in calculate_area(AREA, as_of_date=AS_OF_DATE) if d.item_code == item_code)
		self.assertEqual((plan.picks_12m, plan.returned_picks_12m, plan.qty_12m), (1, 0, 3))


def make_reorder_setup():
	for item_code in (FAST_ITEM, SLOW_ITEM, NEW_ITEM):
		make_item(item_code, {"is_stock_item": 1, "valuation_method": "FIFO"})

	if not frappe.db.exists("Stock Entry Type", NOT_DEMAND_TYPE):
		frappe.get_doc({"doctype": "Stock Entry Type", "name": NOT_DEMAND_TYPE, "purpose": "Material Issue",
			"not_demand": 1}).insert()

	if not frappe.db.exists("Reorder Policy", POLICY):
		frappe.get_doc({
			"doctype": "Reorder Policy",
			"policy_name": POLICY,
			"currency": frappe.get_cached_value("Company", COMPANY, "default_currency"),
			"default_lead_time_days": 30,
			"new_item_months": 6,
			"new_item_min_demand_months": 3,
			"classes": [
				{"movement_class": "Dead", "min_picks": 0, "safety_factor": 0, "propose_orders": 0},
				{"movement_class": "Slow", "min_picks": 1, "safety_factor": 0, "propose_orders": 1},
				{"movement_class": "Fast", "min_picks": 10, "safety_factor": 0.5, "propose_orders": 1,
					"keep_min_reorder_level": 1},
			],
			"coverage": [
				{"unit_cost_from": 0, "extra_cover_months": 2},
				{"unit_cost_from": 1000, "extra_cover_months": 1},
			],
		}).insert()

	if not frappe.db.exists("Reorder Area", AREA):
		frappe.get_doc({
			"doctype": "Reorder Area",
			"area_name": AREA,
			"company": COMPANY,
			"reorder_policy": POLICY,
			"planning_warehouse": PLANNING_WAREHOUSE,
			"receiving_warehouse": WAREHOUSE,
			"order_cycle_days": 15,
			"excluded_warehouses": [{"warehouse": EXCLUDED_WAREHOUSE}],
			"item_filters": frappe.as_json([["Item", "name", "like", "_Test Reorder Item%"]]),
		}).insert()


def make_demand():
	"""Backdated stock for the area: see the expected plans in test_calculate_area"""
	make_stock_entry(item_code=FAST_ITEM, target=WAREHOUSE, qty=100, rate=10, posting_date="2025-06-10")
	make_stock_entry(item_code=FAST_ITEM, target=EXCLUDED_WAREHOUSE, qty=60, rate=10, posting_date="2025-06-10")
	for month in range(12):
		posting_date = frappe.utils.add_months("2025-07-05", month)
		make_stock_entry(item_code=FAST_ITEM, source=WAREHOUSE, qty=2, posting_date=posting_date)
	create_delivery_note(item_code=FAST_ITEM, warehouse=WAREHOUSE, qty=2, posting_date="2026-06-20")

	# Not demand: a transfer, an issue of a not-demand type, and an issue in the excluded warehouse
	make_stock_entry(item_code=FAST_ITEM, source=WAREHOUSE, target=OUTSIDE_WAREHOUSE, qty=5,
		posting_date="2026-06-10")
	se = make_stock_entry(item_code=FAST_ITEM, source=WAREHOUSE, qty=3, posting_date="2026-06-11", do_not_save=1)
	se.stock_entry_type = NOT_DEMAND_TYPE
	se.insert()
	se.submit()
	make_stock_entry(item_code=FAST_ITEM, source=EXCLUDED_WAREHOUSE, qty=50, posting_date="2026-06-12")

	make_stock_entry(item_code=SLOW_ITEM, target=WAREHOUSE, qty=10, rate=2000, posting_date="2025-06-10")
	for posting_date in ("2025-12-05", "2026-03-05", "2026-06-05"):
		make_stock_entry(item_code=SLOW_ITEM, source=WAREHOUSE, qty=1, posting_date=posting_date)

	make_stock_entry(item_code=NEW_ITEM, target=WAREHOUSE, qty=5, rate=10, posting_date="2026-05-10")
	make_stock_entry(item_code=NEW_ITEM, source=WAREHOUSE, qty=1, posting_date="2026-06-05")


def clear_reorder_caches():
	for namespace in ("reorder_default_supplier_rules", "reorder_supplier_lead_times"):
		frappe.local.cache.pop(namespace, None)
