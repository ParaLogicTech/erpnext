# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.report.total_stock_summary.total_stock_summary import execute
from erpnext.tests.utils import insert_record, make_restricted_user

ITEM = "_Test Total Stock Summary Item"


class TestTotalStockSummary(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_total_stock_summary")
		self.addCleanup(frappe.db.rollback, save_point="before_test_total_stock_summary")

	def test_user_permissions(self):
		make_item(ITEM, {"is_stock_item": 1})
		insert_record("Bin", item_code=ITEM, warehouse="_Test Warehouse - _TC", actual_qty=5)
		insert_record("Bin", item_code=ITEM, warehouse="_Test Warehouse 1 - _TC", actual_qty=7)
		self.assertEqual(get_stock(), {"_Test Warehouse - _TC": 5, "_Test Warehouse 1 - _TC": 7})

		make_restricted_user(self, ["Stock User"], "Warehouse", "_Test Warehouse 1 - _TC")
		self.assertEqual(get_stock(), {"_Test Warehouse 1 - _TC": 7})


def get_stock():
	data = execute({"group_by": "Warehouse", "company": "_Test Company"})[1]
	return {warehouse: qty for _company, warehouse, item_code, _description, qty in data if item_code == ITEM}
