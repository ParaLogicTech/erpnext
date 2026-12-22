# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse


class TestWarehouseType(IntegrationTestCase):
	def test_stock_type_passes_to_warehouses(self):
		warehouse_type = frappe.get_doc({"doctype": "Warehouse Type", "name": "_Test Stock Type Warehouse Type"}).insert()
		warehouse = create_warehouse("_Test Stock Type Warehouse", {"warehouse_type": warehouse_type.name})
		self.assertEqual(frappe.get_cached_value("Warehouse", warehouse, "stock_type"), "Available")

		warehouse_type.stock_type = "In Transit"
		warehouse_type.save()
		self.assertEqual(frappe.get_cached_value("Warehouse", warehouse, "stock_type"), "In Transit")
