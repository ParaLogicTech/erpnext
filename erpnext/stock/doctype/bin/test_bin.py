# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.utils import get_bin


class TestBin(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_bin")
		self.addCleanup(frappe.db.rollback, save_point="before_test_bin")

	def test_company_from_warehouse(self):
		item = make_item("_Test Bin Company Item", {"is_stock_item": 1}).name
		self.assertEqual(get_bin(item, "_Test Warehouse - _TC").company, "_Test Company")
		self.assertEqual(get_bin(item, "_Test Warehouse 2 - _TC1").company, "_Test Company 1")
