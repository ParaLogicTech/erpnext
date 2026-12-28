# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.report.item_price_stock.item_price_stock import execute
from erpnext.tests.utils import insert_record, make_restricted_user

ITEM = "_Test Item Price Stock Item"


class TestItemPriceStock(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_item_price_stock")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_price_stock")

		make_item(ITEM, {"is_stock_item": 1})
		for price_list, rate in (("_Test Price List", 100), ("_Test Price List 2", 200)):
			insert_record("Item Price", item_code=ITEM, price_list=price_list, price_list_rate=rate, selling=1)
		insert_record("Bin", item_code=ITEM, warehouse="_Test Warehouse - _TC", actual_qty=5)
		insert_record("Bin", item_code=ITEM, warehouse="_Test Warehouse 1 - _TC", actual_qty=7)

	def test_price_list_permissions(self):
		self.assertEqual(get_prices(), {"_Test Price List": 100, "_Test Price List 2": 200})

		make_restricted_user(self, ["Stock Manager"], "Price List", "_Test Price List 2")
		self.assertEqual(get_prices(), {"_Test Price List 2": 200})

	def test_warehouse_permissions(self):
		self.assertEqual(get_stock(), {"_Test Warehouse - _TC": 5, "_Test Warehouse 1 - _TC": 7})

		make_restricted_user(self, ["Stock Manager"], "Warehouse", "_Test Warehouse 1 - _TC")
		self.assertEqual(get_stock(), {"_Test Warehouse 1 - _TC": 7})

		# Prices stay when the user can't see any of the item's warehouses
		make_restricted_user(self, ["Stock Manager"], "Warehouse", "_Test Warehouse 2 - _TC")
		self.assertEqual(get_stock(), {None: 0})
		self.assertEqual(get_prices(), {"_Test Price List": 100, "_Test Price List 2": 200})


def get_data():
	return execute({"item_code": ITEM})[1]


def get_prices():
	return {d["selling_price_list"]: d["selling_rate"] for d in get_data()}


def get_stock():
	return {d["warehouse"]: d["stock_available"] for d in get_data()}
