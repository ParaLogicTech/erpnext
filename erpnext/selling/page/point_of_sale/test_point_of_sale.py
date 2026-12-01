# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.selling.page.point_of_sale.point_of_sale import get_items

ITEM_GROUP = "_Test POS Item Group"
ITEMS = ["_Test POS Item A", "_Test POS Item B", "_Test POS Item C"]


class TestPointOfSale(FrappeTestCase):
	def setUp(self):
		from erpnext.stock.doctype.item.test_item import make_item

		frappe.db.savepoint("before_test_point_of_sale")
		self.addCleanup(frappe.db.rollback, save_point="before_test_point_of_sale")

		if not frappe.db.exists("Item Group", ITEM_GROUP):
			frappe.get_doc({"doctype": "Item Group", "item_group_name": ITEM_GROUP, "parent_item_group": "All Item Groups"}).insert()
		for item_code in ITEMS:
			make_item(item_code, {"item_group": ITEM_GROUP, "is_sales_item": 1})

		frappe.get_doc({"doctype": "Item Price", "item_code": ITEMS[0], "price_list": "_Test Price List",
			"price_list_rate": 150}).insert()

	def test_items_of_item_group(self):
		items = get_items(0, 10, "_Test Price List", ITEM_GROUP)["items"]
		self.assertEqual(sorted(d["item_code"] for d in items), ITEMS)

		item_a = next(d for d in items if d["item_code"] == ITEMS[0])
		self.assertEqual(item_a["price_list_rate"], 150)

	def test_paging(self):
		first_page = get_items(0, 2, "_Test Price List", ITEM_GROUP)["items"]
		second_page = get_items(2, 2, "_Test Price List", ITEM_GROUP)["items"]

		self.assertEqual(len(first_page), 2)
		self.assertEqual(len(second_page), 1)
		self.assertEqual(sorted(d["item_code"] for d in first_page + second_page), ITEMS)

	def test_search(self):
		items = get_items(0, 10, "_Test Price List", ITEM_GROUP, search_value="POS Item B")["items"]
		self.assertEqual([d["item_code"] for d in items], [ITEMS[1]])
