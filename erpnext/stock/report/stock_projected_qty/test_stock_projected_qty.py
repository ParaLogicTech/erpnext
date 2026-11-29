# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.report.stock_projected_qty.stock_projected_qty import execute

ITEM = "_Test Stock Projected Qty Item"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"


class TestStockProjectedQty(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		make_item(ITEM, {"is_stock_item": 1, "item_name": "_Test Projected Item Name"})

	def setUp(self):
		frappe.db.savepoint("before_test_stock_projected_qty")
		self.addCleanup(frappe.db.rollback, save_point="before_test_stock_projected_qty")

	def test_grouping(self):
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=5, basic_rate=10, company="_Test Company")
		make_stock_entry(item_code=ITEM, target=OTHER_WAREHOUSE, qty=3, basic_rate=10, company="_Test Company")

		for group_by_2 in ("", "Group by Warehouse"):
			with self.subTest(group_by_2=group_by_2):
				data = run_report(group_by_1="Group by Item", group_by_2=group_by_2)
				item = data[0]
				total = frappe._dict(item.totals)
				self.assertEqual((item.group_value, total.item_code, total.item_name, total.actual_qty), (
					ITEM, ITEM, "_Test Projected Item Name", 8,
				))

				# With a second level, the item's rows are its warehouses
				if group_by_2:
					self.assertEqual(sorted(d.group_value for d in item.rows), [WAREHOUSE, OTHER_WAREHOUSE])


def run_report(**filters):
	return execute(frappe._dict({"company": "_Test Company", "item_code": ITEM, **filters}))[1]
