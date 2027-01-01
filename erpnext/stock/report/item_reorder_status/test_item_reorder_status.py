# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_months, format_date

from erpnext.stock.doctype.item_reorder_plan.reorder_planning import calculate_area
from erpnext.stock.doctype.item_reorder_plan.reorder_status import set_status
from erpnext.stock.doctype.item_reorder_plan.test_reorder_planning import (
	AREA,
	AS_OF_DATE,
	COMPANY,
	FAST_ITEM,
	NEW_ITEM,
	OUTSIDE_WAREHOUSE,
	SLOW_ITEM,
	WAREHOUSE,
	clear_reorder_caches,
	make_demand,
	make_reorder_setup,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.doctype.stock_entry.test_stock_entry import set_test_transit_warehouse
from erpnext.stock.report.item_reorder_status.item_reorder_status import ItemReorderStatus, execute
from erpnext.stock.utils import get_bin


class TestItemReorderStatus(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_reorder_setup()

	def setUp(self):
		frappe.db.savepoint("before_test_item_reorder_status")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_reorder_status")
		clear_reorder_caches()

	def test_status(self):
		levels = {"reorder_level": 4, "max_level": 8, "valuation_rate": 10, "forecast": 2, "movement_class": "Fast"}
		no_levels = dict(levels, reorder_level=0, max_level=0)

		for row, status, suggested_qty, excess_qty in (
			# No rate is shown on the rate, not the status
			(dict(levels, valuation_rate=0, actual_qty=0, available_qty=0, projected_qty=0), "Out of Stock", 8, 0),
			# Projected after customers' reservations, with no levels: order only what they need
			(dict(no_levels, actual_qty=0, available_qty=0, projected_qty=-2), "Backorder", 2, 0),
			(dict(levels, actual_qty=0, available_qty=0, projected_qty=3), "Out of Stock", 5, 0),
			# At the reorder level is low
			(dict(levels, actual_qty=4, available_qty=4, projected_qty=4), "Low Stock", 4, 0),
			# Nothing more to order, but the shelf is low until open orders and requests arrive
			(dict(levels, actual_qty=0, available_qty=-2, projected_qty=9), "On Order", 0, 0),
			(dict(levels, actual_qty=4, available_qty=4, projected_qty=6), "On Order", 0, 0),
			(dict(no_levels, actual_qty=0, available_qty=-2, projected_qty=1), "On Order", 0, 0),
			# Without levels: requested or ordered with nothing on hand
			(dict(no_levels, actual_qty=0, available_qty=0, projected_qty=1), "On Order", 0, 0),
			(dict(levels, actual_qty=5, available_qty=5, projected_qty=5), "OK", 0, 0),
			(dict(levels, actual_qty=10, available_qty=10, projected_qty=10), "Excess", 0, 2),
			(dict(no_levels, actual_qty=0, available_qty=0, projected_qty=0), "No Levels", 0, 0),
			(dict(no_levels, actual_qty=3, available_qty=3, projected_qty=3), "Excess", 0, 3),
			# Stock reserved for customers isn't excess: ordered for a customer, waiting for delivery
			(dict(no_levels, actual_qty=1, available_qty=0, projected_qty=0), "No Levels", 0, 0),
			(dict(levels, actual_qty=10, available_qty=5, projected_qty=5), "OK", 0, 0),
			# New items have no levels yet: their stock isn't excess
			(dict(no_levels, movement_class="New", actual_qty=3, available_qty=3, projected_qty=3), "No Levels", 0, 0),
			# Disabled or customer provided: nothing to order, even with levels from before
			(dict(no_levels, is_non_orderable=True, actual_qty=0, available_qty=0, projected_qty=-2), "No Levels", 0, 0),
			(dict(levels, is_non_orderable=True, actual_qty=0, available_qty=0, projected_qty=0), "No Levels", 0, 0),
			(dict(no_levels, is_non_orderable=True, actual_qty=3, available_qty=3, projected_qty=3), "Excess", 0, 3),
			# A shortfall that rounds to 0 isn't an order, and nothing is coming
			(dict(levels, reorder_level=1, max_level=1, actual_qty=0.999731, available_qty=0.999731,
				projected_qty=0.999731), "OK", 0, 0),
		):
			row = frappe._dict(row)
			set_status(row)
			self.assertEqual((row.status, row.suggested_qty, row.excess_qty), (status, suggested_qty, excess_qty), row)

		row = frappe._dict(levels, actual_qty=3, available_qty=3, projected_qty=3)
		set_status(row)
		self.assertEqual(row.stock_cover_months, 1.5)

	def test_report(self):
		make_report_data()

		rows = {d.item_code: d for d in run_report()[1]}
		self.assertEqual({d: rows[d].status for d in rows}, {FAST_ITEM: "Low Stock", SLOW_ITEM: "Excess", NEW_ITEM: "No Levels"})
		self.assertEqual((rows[FAST_ITEM].actual_qty, rows[FAST_ITEM].suggested_qty), (3, 5))
		self.assertEqual((rows[SLOW_ITEM].excess_qty, rows[SLOW_ITEM].excess_value), (7, 14000))

		self.assertEqual([d.item_code for d in run_report(show_only="To Order")[1]], [FAST_ITEM])
		self.assertEqual([d.item_code for d in run_report(show_only="With Excess")[1]], [SLOW_ITEM])
		self.assertEqual([d.item_code for d in run_report(status="No Levels")[1]], [NEW_ITEM])
		self.assertEqual([d.item_code for d in run_report(movement_class="Slow")[1]], [SLOW_ITEM])

		# A parent group includes its children
		self.assertEqual(len(run_report(item_group="All Item Groups")[1]), 3)
		self.assertEqual(run_report(brand="_Test Brand")[1], [])

		# Disabled areas only when picked
		self.assertIn(FAST_ITEM, [d.item_code for d in execute({"company": COMPANY})[1]])
		frappe.db.set_value("Reorder Area", AREA, "disabled", 1)
		self.assertNotIn(FAST_ITEM, [d.item_code for d in execute({"company": COMPANY})[1]])
		self.assertEqual(len(run_report()[1]), 3)

	def test_non_orderable_items(self):
		make_report_data()

		for field, value in (("disabled", 1), ("default_material_request_type", "Customer Provided")):
			original_value = frappe.db.get_value("Item", FAST_ITEM, field)
			frappe.db.set_value("Item", FAST_ITEM, field, value)
			self.assertEqual(run_report(show_only="To Order")[1], [])
			row = run_report(item_code=FAST_ITEM)[1][0]
			self.assertEqual((row.status, row.suggested_qty, row.projected_qty), ("No Levels", 0, 3))
			frappe.db.set_value("Item", FAST_ITEM, field, original_value)

		self.assertEqual([d.item_code for d in run_report(show_only="To Order")[1]], [FAST_ITEM])

	def test_in_transit(self):
		make_report_data()
		transit_warehouse = set_test_transit_warehouse(self)
		frappe.db.set_value("Warehouse", transit_warehouse, "stock_type", "In Transit")

		# Sent to the area from outside it: on order until received
		make_stock_entry(item_code=FAST_ITEM, target=OUTSIDE_WAREHOUSE, qty=5, basic_rate=100)
		send = make_stock_entry(item_code=FAST_ITEM, purpose="Send to Warehouse", source=OUTSIDE_WAREHOUSE, qty=5,
			do_not_save=True)
		send.to_warehouse = WAREHOUSE
		send.submit()

		row = next(d for d in run_report()[1] if d.item_code == FAST_ITEM)
		self.assertEqual((row.actual_qty, row.in_transit_qty, row.projected_qty), (3, 5, 8))
		self.assertEqual((row.status, row.suggested_qty), ("On Order", 0))

	def test_ordered_and_reserved_totals(self):
		make_report_data()

		# Every kind of incoming and reserved qty
		bin = get_bin(SLOW_ITEM, WAREHOUSE)
		bin.db_set({
			"ordered_qty": 2, "planned_qty": 4, "reserved_qty": 1, "packed_qty_for_customers": 2,
			"reserved_qty_for_production": 3, "projected_qty": bin.actual_qty,
		})

		# The order's reservation is covered by its own Work Order, so it doesn't take the stock on hand
		covered = {(SLOW_ITEM, WAREHOUSE): {"_Test Sales Order": 1}}
		with patch("erpnext.stock.doctype.item_reorder_plan.reorder_status.get_reservations_covered_by_production",
			return_value=covered,
		):
			row = next(d for d in run_report()[1] if d.item_code == SLOW_ITEM)

		self.assertEqual((row.total_ordered_qty, row.total_reserved_qty), (6, 6))
		self.assertEqual(row.available_qty, row.actual_qty - 5)
		# Only stock that can still be promised is excess
		self.assertEqual(row.excess_qty, 2)

	def test_expired_stock(self):
		make_report_data()
		columns, _data = run_report()
		self.assertNotIn("expired_qty", [c["fieldname"] for c in columns])

		# All 3 in stock expired: nothing left to use
		bin = get_bin(FAST_ITEM, WAREHOUSE)
		bin.db_set({"expired_qty": 3, "projected_qty": bin.projected_qty - 3})
		columns, data = run_report()
		self.assertIn("expired_qty", [c["fieldname"] for c in columns])
		row = next(d for d in data if d.item_code == FAST_ITEM)
		self.assertEqual((row.actual_qty, row.expired_qty, row.available_qty, row.projected_qty), (3, 3, 0, 0))
		self.assertEqual((row.status, row.suggested_qty, row.stock_cover_months), ("Out of Stock", 8, 0))

		# Enough on order
		bin.db_set({"ordered_qty": 5, "projected_qty": 5})
		row = next(d for d in run_report()[1] if d.item_code == FAST_ITEM)
		self.assertEqual((row.status, row.suggested_qty), ("On Order", 0))

		# Expired stock isn't excess
		bin = get_bin(SLOW_ITEM, WAREHOUSE)
		row = next(d for d in run_report()[1] if d.item_code == SLOW_ITEM)
		excess_qty = row.excess_qty
		bin.db_set({"expired_qty": 1, "projected_qty": bin.projected_qty - 1})
		row = next(d for d in run_report()[1] if d.item_code == SLOW_ITEM)
		self.assertEqual(row.excess_qty, excess_qty - 1)

	def test_grouped(self):
		make_report_data()

		columns, data = run_report(group_by_1="Group by Status", group_by_2="Group by Class")
		fieldnames = [c["fieldname"] for c in columns]
		self.assertEqual(fieldnames[0], "reference")
		self.assertNotIn("item_code", fieldnames)

		self.assertEqual([d.totals.reference for d in data], ["'Low Stock'", "'Excess'", "'No Levels'"])
		excess = data[1]
		self.assertEqual(excess.totals.stock_value, 14000)
		self.assertEqual((excess.rows[0].totals.reference_type, excess.rows[0].totals.reference), ("Item Movement Class", "Slow"))
		self.assertEqual(excess.rows[0].rows[0].reference, SLOW_ITEM)

		# Cover from values: 14000 over 0.3 x 2000 a month
		self.assertEqual(excess.totals.stock_cover_months, 23.3)

	def test_chart(self):
		make_report_data()

		# All in Nos: qty, oldest month first, with month names
		chart = execute({"company": COMPANY, "reorder_area": AREA})[3]
		self.assertEqual((chart["title"], chart["fieldtype"]), ("Monthly Demand (Nos)", "Float"))
		demand, forecast = chart["data"]["datasets"]
		self.assertEqual(demand["values"], [2, 2, 2, 2, 2, 3, 2, 2, 3, 2, 2, 6])
		self.assertEqual(forecast["values"], [2.3] * 12)
		calculated_on = frappe.db.get_value("Item Reorder Plan", {"reorder_area": AREA}, "calculated_on")
		self.assertEqual(chart["data"]["labels"][-1], format_date(add_months(calculated_on, -1), "MMM yy"))

		# Different units don't add up: no chart
		rows = [
			frappe._dict(stock_uom="Nos", forecast=2, m01=4, calculated_on="2026-07-01"),
			frappe._dict(stock_uom="Kg", forecast=1, m01=2, calculated_on="2026-07-01"),
		]
		self.assertIsNone(get_chart(rows))

		# Calculated in different months: the months don't line up
		rows[1].stock_uom = "Nos"
		rows[1].calculated_on = "2026-08-01"
		chart = get_chart(rows)
		self.assertEqual((chart["data"]["labels"][-1], chart["data"]["datasets"][0]["values"][-1]), ("M-1", 6))

	def test_month_columns(self):
		make_report_data()

		# Most recent month first
		calculated_on = frappe.db.get_value("Item Reorder Plan", {"reorder_area": AREA}, "calculated_on")
		labels = get_month_column_labels(run_report(show_monthly=1)[0])
		self.assertEqual(len(labels), 12)
		self.assertEqual(labels["m01"], format_date(add_months(calculated_on, -1), "MMM yy"))
		self.assertEqual(labels["m12"], format_date(add_months(calculated_on, -12), "MMM yy"))

		# A column would mix months
		frappe.db.set_value("Item Reorder Plan", {"reorder_area": AREA, "item_code": FAST_ITEM}, "calculated_on",
			add_months(calculated_on, -1))
		labels = get_month_column_labels(run_report(show_monthly=1)[0])
		self.assertEqual((labels["m01"], labels["m12"]), ("M-1", "M-12"))

	def test_valuation_hidden(self):
		make_report_data()

		with patch("erpnext.stock.report.utils.has_valuation_read_permission",
			return_value=False):
			columns, data = run_report()

		value_fields = {"valuation_rate", "stock_value", "excess_value"}
		self.assertFalse(value_fields & {c["fieldname"] for c in columns})
		for row in data:
			self.assertFalse(value_fields & set(row), row)


def get_chart(rows):
	report = ItemReorderStatus()
	report.data = rows
	return report.get_chart()


def get_month_column_labels(columns):
	return {c["fieldname"]: c["label"] for c in columns if c["fieldname"] in [f"m{i:02}" for i in range(1, 13)]}


def make_report_data():
	make_demand()
	calculate_area(AREA, as_of_date=AS_OF_DATE)
	make_stock_entry(item_code=FAST_ITEM, source=WAREHOUSE, qty=63)


def run_report(**filters):
	return execute({"company": COMPANY, "reorder_area": AREA, **filters})[:2]
