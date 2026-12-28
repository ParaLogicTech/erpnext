# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.manufacturing.report.bom_stock_calculated.bom_stock_calculated import execute

FG_ITEM = "_Test BOM Stock FG Item"
RM_ITEM = "_Test BOM Stock RM Item"
WAREHOUSE = "_Test Warehouse - _TC"


class TestBOMStockCalculated(IntegrationTestCase):
	def setUp(self):
		from erpnext.manufacturing.doctype.production_plan.test_production_plan import make_bom
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		frappe.db.savepoint("before_test_bom_stock_calculated")
		self.addCleanup(frappe.db.rollback, save_point="before_test_bom_stock_calculated")

		make_item(FG_ITEM, {"is_stock_item": 1})
		make_item(RM_ITEM, {"is_stock_item": 1, "valuation_rate": 10})
		self.bom = make_bom(item=FG_ITEM, raw_materials=[RM_ITEM], rm_qty=2, rate=10).name

		frappe.get_doc({"doctype": "Manufacturer", "short_name": "_Test BOM Stock Manufacturer"}).insert()
		frappe.get_doc({"doctype": "Item Manufacturer", "item_code": RM_ITEM, "manufacturer": "_Test BOM Stock Manufacturer",
			"manufacturer_part_no": "_TEST-MPN-1"}).insert()

		make_stock_entry(item_code=RM_ITEM, target=WAREHOUSE, qty=7, basic_rate=10)

	def test_stock_of_bom_items(self):
		data = execute(frappe._dict({"bom": self.bom, "warehouse": WAREHOUSE, "qty_to_make": 1}))[1]
		self.assertEqual(len(data), 1)

		item_code, _description, manufacturer, part_no, actual_qty, to_build = data[0][:6]
		self.assertEqual((item_code, manufacturer, part_no), (RM_ITEM, "_Test BOM Stock Manufacturer", "_TEST-MPN-1"))
		# 7 in stock, 2 per finished item
		self.assertEqual((actual_qty, to_build), (7, "3.0"))

	def test_stock_in_other_warehouse(self):
		data = execute(frappe._dict({"bom": self.bom, "warehouse": "_Test Warehouse 1 - _TC", "qty_to_make": 1}))[1]
		self.assertEqual([row[:1] + row[4:6] for row in data], [[RM_ITEM, 0, "0"]])
