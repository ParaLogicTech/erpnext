# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.doctype.item_reorder_plan.test_reorder_planning import (
	AREA,
	COMPANY,
	clear_reorder_caches,
	make_reorder_setup,
)
from erpnext.stock.report.item_reorder_status.test_item_reorder_status import make_report_data
from erpnext.stock.report.item_reorder_summary.item_reorder_summary import execute


class TestItemReorderSummary(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_reorder_setup()

	def setUp(self):
		frappe.db.savepoint("before_test_item_reorder_summary")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_reorder_summary")
		clear_reorder_caches()

	def test_by_class(self):
		make_report_data()
		columns, data = execute({"company": COMPANY, "reorder_area": AREA})

		# In the classes' sort order
		# One level: the totals rows themselves
		rows = data
		self.assertEqual([d.group_value for d in rows], ["New", "Fast", "Slow"])
		new, fast, slow = rows

		self.assertEqual((fast.item_count, fast.stocked_items, fast.items_to_order, fast.picks), (1, 1, 1, 13))
		self.assertEqual((fast.stock_value, fast.usage_value, fast.stock_cover_months, fast.suggested_value), (30, 20, 1.5, 50))
		self.assertEqual((slow.stocked_items, slow.excess_value, slow.stock_cover_months), (0, 14000, 23.3))
		self.assertEqual((new.items_with_stock, new.excess_value, new.stock_cover_months), (1, 0, None))
		# 13 of 17 picks
		self.assertEqual(fast.picks_percent, 76.47)

	def test_by_status(self):
		make_report_data()
		columns, data = execute({"company": COMPANY, "reorder_area": AREA, "group_by_1": "Group by Status",
			"group_by_2": "Group by Class"})

		self.assertEqual([d.totals.group_value for d in data], ["Low Stock", "Excess", "No Levels"])
		self.assertEqual([d.group_value for d in data[0].rows], ["Fast"])
		# Class-only columns stay with a class level
		self.assertIn("stocked_items", [c["fieldname"] for c in columns])

		columns, data = execute({"company": COMPANY, "reorder_area": AREA, "group_by_1": "Group by Status"})
		self.assertNotIn("stocked_items", [c["fieldname"] for c in columns])
