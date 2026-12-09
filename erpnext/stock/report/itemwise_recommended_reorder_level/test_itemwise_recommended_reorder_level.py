# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.report.itemwise_recommended_reorder_level.itemwise_recommended_reorder_level import execute
from erpnext.tests.utils import make_restricted_user

ITEM = "_Test Reorder Level Item"
ITEM_GROUP = "_Test Reorder Level Item Group"
WAREHOUSE = "_Test Warehouse - _TC"


class TestItemwiseRecommendedReorderLevel(FrappeTestCase):
	def setUp(self):
		from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		frappe.db.savepoint("before_test_reorder_level")
		self.addCleanup(frappe.db.rollback, save_point="before_test_reorder_level")

		frappe.get_doc({"doctype": "Item Group", "item_group_name": ITEM_GROUP, "parent_item_group": "All Item Groups"}).insert()
		make_item(ITEM, {"item_group": ITEM_GROUP, "is_stock_item": 1, "safety_stock": 5, "lead_time_days": 2})

		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=100, basic_rate=10, posting_date="2026-10-01")
		make_stock_entry(item_code=ITEM, source=WAREHOUSE, qty=10, posting_date="2026-11-05")
		create_delivery_note(item_code=ITEM, qty=4, posting_date="2026-11-06")
		# After the period
		make_stock_entry(item_code=ITEM, source=WAREHOUSE, qty=20, posting_date="2026-11-15")

	def test_reorder_level_from_outgoing_qty(self):
		data = execute({"from_date": "2026-11-01", "to_date": "2026-11-10", "item_group": ITEM_GROUP})[1]
		self.assertEqual(len(data), 1)

		item, _item_name, item_group, _brand, _description, safety_stock, lead_time_days, consumed, delivered, \
			total_outgoing, avg_daily_outgoing, reorder_level = data[0]
		self.assertEqual((item, item_group, safety_stock, lead_time_days), (ITEM, ITEM_GROUP, 5, 2))
		self.assertEqual((consumed, delivered, total_outgoing), (10, 4, 14))

		# 14 over 10 days, for 2 lead time days, plus the safety stock
		self.assertEqual(avg_daily_outgoing, 1.4)
		self.assertEqual(reorder_level, 7.8)

	def test_without_item_group(self):
		if not frappe.db.exists("Brand", "_Test Reorder Level Brand"):
			frappe.get_doc({"doctype": "Brand", "brand": "_Test Reorder Level Brand"}).insert()
		frappe.db.set_value("Item", ITEM, "brand", "_Test Reorder Level Brand")

		data = execute({"from_date": "2026-11-01", "to_date": "2026-11-10"})[1]
		self.assertIn(ITEM, [d[0] for d in data])

		data = execute({"from_date": "2026-11-01", "to_date": "2026-11-10", "brand": "_Test Reorder Level Brand"})[1]
		self.assertEqual([d[0] for d in data], [ITEM])

	def test_delivered_by_delivery_note_and_invoice(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		create_sales_invoice(item_code=ITEM, qty=3, update_stock=1, posting_date="2026-11-07")

		row = execute({"from_date": "2026-11-01", "to_date": "2026-11-10", "item_group": ITEM_GROUP})[1][0]
		consumed, delivered, total_outgoing = row[7:10]
		self.assertEqual((consumed, delivered, total_outgoing), (10, 7, 17))

	def test_average_rounded_to_float_precision(self):
		self.addCleanup(frappe.db.set_default, "float_precision", frappe.db.get_default("float_precision"))
		frappe.db.set_default("float_precision", "3")

		# 14 over 3 days
		row = execute({"from_date": "2026-11-04", "to_date": "2026-11-06", "item_group": ITEM_GROUP})[1][0]
		self.assertEqual(row[10], 4.667)

	def test_user_permissions(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		create_sales_invoice(item_code=ITEM, qty=3, update_stock=1, posting_date="2026-11-07")

		# The item is still listed, without another company's stock entries, deliveries and invoices
		make_restricted_user(self, ["Stock User"], "Company", "_Test Company 1")
		row = execute({"from_date": "2026-11-01", "to_date": "2026-11-10", "item_group": ITEM_GROUP})[1][0]
		self.assertEqual(row[0], ITEM)
		self.assertEqual(row[7:10], [0, 0, 0])
