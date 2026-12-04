import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.crm.crm_api import find_customer_or_lead
from erpnext.overrides.opportunity.opportunity_hooks import create_quotation
from erpnext.permissions import check_page_permission
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.get_item_details import get_bin_details, get_item_details
from erpnext.tests.utils import get_user_without_roles


class TestPermissions(FrappeTestCase):
	def test_page_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		check_page_permission("sales-funnel")

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, check_page_permission, "sales-funnel")

	def test_methods_are_for_desk_users(self):
		# hooks.py sets desk_only_whitelist: website users can't call erpnext's whitelisted methods
		self.addCleanup(frappe.set_user, "Administrator")
		website_user = get_user_without_roles()
		self.assertEqual(frappe.db.get_value("User", website_user, "user_type"), "Website User")
		frappe.is_whitelisted(get_bin_details)

		frappe.set_user(website_user)
		self.assertRaises(frappe.PermissionError, frappe.is_whitelisted, get_bin_details)
		self.assertRaises(frappe.PermissionError, frappe.is_whitelisted, get_item_details)
		# allow_website: the customer app calls these as website users, and they check permissions themselves
		frappe.is_whitelisted(find_customer_or_lead)
		frappe.is_whitelisted(create_quotation)

		# Orders a website user makes (e.g. on a portal) still get item details through erpnext's own calls
		frappe.set_user("Administrator")
		so = make_sales_order(do_not_save=True)
		so.items[0].item_name = None
		frappe.set_user(website_user)
		so.insert(ignore_permissions=True)
		self.assertEqual(so.items[0].item_name, frappe.db.get_value("Item", so.items[0].item_code, "item_name"))
