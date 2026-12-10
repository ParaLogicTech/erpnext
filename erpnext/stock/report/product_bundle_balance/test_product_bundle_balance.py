# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.report.product_bundle_balance.product_bundle_balance import execute
from erpnext.tests.utils import insert_record, make_restricted_user

BUNDLE = "_Test Bundle Balance Bundle"
ITEM = "_Test Bundle Balance Item"


class TestProductBundleBalance(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_product_bundle_balance")
		self.addCleanup(frappe.db.rollback, save_point="before_test_product_bundle_balance")

	def test_user_permissions(self):
		make_item(BUNDLE, {"is_stock_item": 0})
		make_item(ITEM, {"is_stock_item": 1})
		bundle = insert_record("Product Bundle", new_item_code=BUNDLE)
		insert_record(
			"Product Bundle Item",
			parent=bundle,
			parenttype="Product Bundle",
			parentfield="items",
			item_code=ITEM,
			qty=1,
		)
		make_stock_entry(item_code=ITEM, target="_Test Warehouse - _TC", qty=5, basic_rate=10)
		make_stock_entry(item_code=ITEM, target="_Test Warehouse 1 - _TC", qty=7, basic_rate=10)
		self.assertEqual(get_bundles(), {"_Test Warehouse - _TC": 5, "_Test Warehouse 1 - _TC": 7})

		make_restricted_user(self, ["Stock User"], "Warehouse", "_Test Warehouse 1 - _TC")
		self.assertEqual(get_bundles(), {"_Test Warehouse 1 - _TC": 7})


def get_bundles():
	data = execute(frappe._dict({"date": frappe.utils.today(), "item_code": BUNDLE}))[1]
	return {d["warehouse"]: d["bundle_qty"] for d in data if d["indent"] == 0}
