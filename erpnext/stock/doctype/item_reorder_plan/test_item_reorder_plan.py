# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.doctype.item_reorder_plan.item_reorder_plan import get_live_values_for_form
from erpnext.stock.reorder.test_planning import AREA, FAST_ITEM, clear_reorder_caches, make_reorder_setup
from erpnext.stock.report.item_reorder_status.test_item_reorder_status import make_report_data


class TestItemReorderPlan(FrappeTestCase):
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

		# Loading the plan computes nothing for its virtual fields (their options would be run as code)
		frappe.get_doc("Item Reorder Plan", name).as_dict()

		status = get_live_values_for_form(name)
		self.assertEqual(status["status"], "Low Stock")
		self.assertEqual((status["actual_qty"], status["projected_qty"], status["suggested_qty"]), (3, 3, 5))
		self.assertEqual((status["excess_qty"], status["stock_cover_months"], status["stock_value"]), (0, 1.5, 30))

		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertRaises(frappe.PermissionError, get_live_values_for_form, name)
