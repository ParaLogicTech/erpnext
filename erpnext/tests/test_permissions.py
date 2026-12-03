import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.doctype.pricing_rule.pricing_rule import apply_pricing_rule
from erpnext.manufacturing.doctype.bom.bom import get_bom_items
from erpnext.manufacturing.doctype.work_order.work_order import get_bom_operations
from erpnext.permissions import check_page_permission
from erpnext.projects.doctype.timesheet.timesheet import get_activity_cost
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.delivery_trip.delivery_trip import get_contact_and_address
from erpnext.stock.doctype.pick_list.pick_list import get_pending_work_orders
from erpnext.stock.get_item_details import get_bin_details, get_item_details, get_multilple_bin_details
from erpnext.tests.utils import get_user_without_roles
from erpnext.utilities.doctype.rename_tool.rename_tool import get_doctypes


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

		# Orders a website user makes (e.g. on a portal) still get item details through erpnext's own calls
		frappe.set_user("Administrator")
		so = make_sales_order(do_not_save=True)
		so.items[0].item_name = None
		frappe.set_user(website_user)
		so.insert(ignore_permissions=True)
		self.assertEqual(so.items[0].item_name, frappe.db.get_value("Item", so.items[0].item_code, "item_name"))

	def test_lookups(self):
		self.addCleanup(frappe.set_user, "Administrator")
		bom = frappe.db.get_value("BOM", {"docstatus": 1}, "name")
		self.assertTrue(get_bom_items(bom, "_Test Company"))

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_bom_items, bom, "_Test Company")
		self.assertRaises(frappe.PermissionError, get_bom_operations, "Operation", "", "name", 0, 20, {"parent": bom})
		self.assertEqual(get_bom_operations("Operation", "", "name", 0, 20, {}), [])
		self.assertRaises(frappe.PermissionError, get_pending_work_orders, "Work Order", "", "name", 0, 20, {
			"company": "_Test Company",
		}, False)
		self.assertRaises(frappe.PermissionError, get_contact_and_address, "_Test Customer")
		self.assertRaises(frappe.PermissionError, get_doctypes)
		self.assertRaises(frappe.PermissionError, get_activity_cost, activity_type="_Test Activity Type")
