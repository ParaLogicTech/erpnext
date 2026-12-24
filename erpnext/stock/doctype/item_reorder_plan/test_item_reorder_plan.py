# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.doctype.item_reorder_plan.test_reorder_planning import (
	AREA,
	FAST_ITEM,
	OUTSIDE_WAREHOUSE,
	PLANNING_WAREHOUSE,
	clear_reorder_caches,
	make_reorder_setup,
)
from erpnext.stock.report.item_reorder_status.test_item_reorder_status import make_report_data, run_report
from erpnext.tests.utils import make_restricted_user


class TestItemReorderPlan(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_reorder_setup()

	def setUp(self):
		frappe.db.savepoint("before_test_item_reorder_plan")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_reorder_plan")
		clear_reorder_caches()

	def test_stock_status(self):
		# Fast: 3 in stock, reorder level 4, max level 8, forecast 2 a month
		make_report_data()
		name = frappe.db.get_value("Item Reorder Plan", {"item_code": FAST_ITEM, "reorder_area": AREA})

		# Virtual fields stay empty on load
		frappe.get_doc("Item Reorder Plan", name).as_dict()

		plan = frappe.get_doc("Item Reorder Plan", name)
		plan.run_method("onload")
		self.assertEqual(plan.status, "Low Stock")
		self.assertEqual((plan.actual_qty, plan.projected_qty, plan.suggested_qty), (3, 3, 5))
		self.assertEqual((plan.excess_qty, plan.stock_cover_months, plan.stock_value), (0, 1.5, 30))
		self.assertEqual(plan.as_dict().status, "Low Stock")
		self.assertIn("Fast", plan.get_onload().class_colors)

		frappe.db.set_value("Item", FAST_ITEM, "disabled", 1)
		plan = frappe.get_doc("Item Reorder Plan", name)
		plan.run_method("onload")
		self.assertEqual((plan.status, plan.suggested_qty), ("No Levels", 0))

	def test_plans_follow_area_permissions(self):
		make_report_data()
		name = frappe.db.get_value("Item Reorder Plan", {"item_code": FAST_ITEM, "reorder_area": AREA})

		def can_see_plan():
			frappe.local.cache.pop("permitted_reorder_areas", None)
			in_list = name in frappe.get_list("Item Reorder Plan", pluck="name", limit_page_length=0)
			in_report = any(d.get("name") == name for d in run_report()[1])
			self.assertEqual(frappe.has_permission("Item Reorder Plan", "read", name), in_list)
			self.assertEqual(in_report, in_list)
			return in_list

		# Area not readable
		make_restricted_user(self, ["Stock User"], "Warehouse", OUTSIDE_WAREHOUSE)
		self.assertFalse(can_see_plan())

		make_restricted_user(self, ["Stock User"], "Warehouse", PLANNING_WAREHOUSE)
		self.assertTrue(can_see_plan())

		make_restricted_user(self, ["Stock User"])
		self.assertTrue(can_see_plan())
