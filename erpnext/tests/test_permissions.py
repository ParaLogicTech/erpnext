import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.doctype.pricing_rule.pricing_rule import apply_pricing_rule
from erpnext.permissions import check_page_permission
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.bundled_item.bundled_item import get_items_from_product_bundle
from erpnext.stock.get_item_details import get_bin_details, get_item_details, get_multilple_bin_details, get_serial_no
from erpnext.tests.utils import get_user_without_roles


class TestPermissions(FrappeTestCase):
	def test_page_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		check_page_permission("sales-funnel")

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, check_page_permission, "sales-funnel")

	def test_stock_and_price_lookups_are_for_desk_users(self):
		self.addCleanup(frappe.set_user, "Administrator")
		website_user = get_user_without_roles()
		self.assertEqual(frappe.db.get_value("User", website_user, "user_type"), "Website User")
		get_multilple_bin_details(["_Test Item"], "_Test Warehouse - _TC")

		frappe.set_user(website_user)
		self.assertRaises(frappe.PermissionError, get_multilple_bin_details, ["_Test Item"], "_Test Warehouse - _TC")
		self.assertRaises(frappe.PermissionError, apply_pricing_rule, {"items": []})
		self.assertRaises(frappe.PermissionError, get_bin_details, "_Test Item", "_Test Warehouse - _TC")
		self.assertRaises(frappe.PermissionError, get_item_details, {"item_code": "_Test Item", "doctype": "Sales Order"})
		self.assertRaises(frappe.PermissionError, get_serial_no, {"item_code": "_Test Item"})
		self.assertRaises(frappe.PermissionError, get_items_from_product_bundle, {"item_code": "_Test Item", "quantity": 1})

		# Orders a website user makes (e.g. on a portal) still get item details through erpnext's own calls
		frappe.set_user("Administrator")
		so = make_sales_order(do_not_save=True)
		so.items[0].item_name = None
		frappe.set_user(website_user)
		so.insert(ignore_permissions=True)
		self.assertEqual(so.items[0].item_name, frappe.db.get_value("Item", so.items[0].item_code, "item_name"))
