# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.report.supplier_wise_sales_analytics.supplier_wise_sales_analytics import execute
from erpnext.tests.utils import insert_record, make_restricted_user

ITEM = "_Test Supplier Wise Analytics Item"


class TestSupplierWiseSalesAnalytics(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_supplier_wise_sales_analytics")
		self.addCleanup(frappe.db.rollback, save_point="before_test_supplier_wise_sales_analytics")

	def test_user_permissions(self):
		make_item(ITEM, {"is_stock_item": 1})
		make_purchase_and_consumption("_Test Company", "_Test Supplier", 2)
		make_purchase_and_consumption("_Test Company 1", "_Test Supplier 1", 3)
		self.assertEqual(get_row(), (5, {"_Test Supplier", "_Test Supplier 1"}))

		make_restricted_user(self, ["Stock User"], "Company", "_Test Company 1")
		self.assertEqual(get_row(), (3, {"_Test Supplier 1"}))

	def test_valuation_permission(self):
		make_item(ITEM, {"is_stock_item": 1})
		make_purchase_and_consumption("_Test Company", "_Test Supplier", 2)
		frappe.db.set_single_value("Stock Settings", "restrict_stock_valuation_to_role", "Accounts Manager")

		# Amounts are stock value: only the role Stock Settings names sees them
		make_restricted_user(self, ["Stock User"])
		self.assertNotIn("Consumed Amount", get_column_labels())

		make_restricted_user(self, ["Stock User", "Accounts Manager"])
		self.assertIn("Consumed Amount", get_column_labels())


def make_purchase_and_consumption(company, supplier, consumed_qty):
	receipt = insert_record("Purchase Receipt", company=company, supplier=supplier, docstatus=1)
	insert_record(
		"Purchase Receipt Item",
		parent=receipt,
		parenttype="Purchase Receipt",
		parentfield="items",
		item_code=ITEM,
		qty=10,
		docstatus=1,
	)
	insert_record(
		"Stock Ledger Entry",
		company=company,
		item_code=ITEM,
		warehouse="_Test Warehouse - _TC",
		posting_date="2045-06-15",
		actual_qty=-consumed_qty,
		voucher_type="Stock Entry",
		voucher_no=frappe.generate_hash(),
		docstatus=1,
	)


def get_row():
	data = execute({"from_date": "2045-06-01", "to_date": "2045-06-30"})[1]
	row = next(d for d in data if d[0] == ITEM)
	# Consumed quantity and suppliers
	return row[4], set(row[-1].split(","))


def get_column_labels():
	columns, data = execute({"from_date": "2045-06-01", "to_date": "2045-06-30"})
	row = next(d for d in data if d[0] == ITEM)
	assert len(row) == len(columns)
	return [c.split(":")[0] for c in columns]
