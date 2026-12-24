# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import DEFAULT, patch

import frappe
from frappe.tests import IntegrationTestCase

import erpnext.stock.utils
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.utils import get_bin


class TestBin(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_bin")
		self.addCleanup(frappe.db.rollback, save_point="before_test_bin")

	def test_company_from_warehouse(self):
		item = make_item("_Test Bin Company Item", {"is_stock_item": 1}).name
		self.assertEqual(get_bin(item, "_Test Warehouse - _TC").company, "_Test Company")
		self.assertEqual(get_bin(item, "_Test Warehouse 2 - _TC1").company, "_Test Company 1")

	def test_bin_inserted_by_concurrent_request(self):
		item = make_item("_Test Bin Concurrent Item", {"is_stock_item": 1}).name
		existing_bin = get_bin(item, "_Test Warehouse - _TC")
		frappe.clear_messages()

		# As if a concurrent request inserted it after the lookup
		with patch.object(erpnext.stock.utils, "get_locked_bin", side_effect=[None, DEFAULT],
				wraps=erpnext.stock.utils.get_locked_bin):
			bin = get_bin(item, "_Test Warehouse - _TC")

		self.assertEqual(bin.name, existing_bin.name)
		self.assertEqual(frappe.db.count("Bin", {"item_code": item, "warehouse": "_Test Warehouse - _TC"}), 1)
		self.assertFalse(frappe.get_message_log())
