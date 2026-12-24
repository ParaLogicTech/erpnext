import frappe
from frappe.desk.doctype.dock.dock import get_app_entry_set
from frappe.tests import IntegrationTestCase, change_settings

from erpnext.accounts.report.accounts_receivable.accounts_receivable import execute as accounts_receivable
from erpnext.accounts.report.budget_variance_report.budget_variance_report import execute as budget_variance
from erpnext.accounts.report.profit_and_loss_statement.profit_and_loss_statement import execute as profit_and_loss
from erpnext.crm.crm_api import find_customer_or_lead
from erpnext.hr.report.employees_receivable.employees_receivable import execute as employees_receivable
from erpnext.overrides.opportunity.opportunity_hooks import create_quotation
from erpnext.permissions import (
	check_page_permission,
	check_report_permission,
	check_website_user_fields,
	get_report_match_conditions,
	has_app_permission,
	has_valuation_read_permission,
)
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.get_item_details import get_bin_details_for_form, get_item_details_for_form
from erpnext.tests.utils import get_user_without_roles, make_restricted_user


class TestPermissions(IntegrationTestCase):
	def test_page_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		check_page_permission("sales-funnel")

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, check_page_permission, "sales-funnel")

	def test_home_screen_icon_and_dock(self):
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertTrue(has_app_permission())

		# The dock follows the workspaces' roles
		make_restricted_user(self, ["HR User"])
		self.assertEqual([d["link_to"] for d in get_app_entry_set("erpnext")], ["HR"])
		self.assertTrue(has_app_permission())

		# crm's dock is mounted on erpnext's
		make_restricted_user(self, ["CR User"])
		self.assertEqual([d["link_to"] for d in get_app_entry_set("erpnext")], ["CRM"])
		self.assertTrue(has_app_permission())

		# A desk user without any of them
		make_restricted_user(self, ["Website Manager"])
		self.assertFalse(has_app_permission())

		frappe.set_user(get_user_without_roles())
		self.assertFalse(has_app_permission())

	def test_report_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		check_report_permission("Supplier Lead Time")

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, check_report_permission, "Supplier Lead Time")

	def test_methods_are_for_desk_users(self):
		# hooks.py sets desk_only_whitelist: website users can't call erpnext's whitelisted methods
		self.addCleanup(frappe.set_user, "Administrator")
		website_user = get_user_without_roles()
		self.assertEqual(frappe.db.get_value("User", website_user, "user_type"), "Website User")
		frappe.is_whitelisted(get_bin_details_for_form)

		frappe.set_user(website_user)
		self.assertRaises(frappe.PermissionError, frappe.is_whitelisted, get_bin_details_for_form)
		self.assertRaises(frappe.PermissionError, frappe.is_whitelisted, get_item_details_for_form)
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

	def test_website_user_fields(self):
		self.addCleanup(frappe.set_user, "Administrator")
		check_website_user_fields({"rate": 1}, ["branch"])

		frappe.set_user(get_user_without_roles())
		check_website_user_fields({"branch": "x"}, ["branch"])
		self.assertRaises(frappe.PermissionError, check_website_user_fields, {"branch": "x", "rate": 1}, ["branch"])

		# create_quotation refuses prices from website users before reading anything
		self.assertRaises(frappe.PermissionError, create_quotation, "_Test Opportunity", {"discount_amount": 100})

	def test_valuation_read_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertTrue(has_valuation_read_permission())

		# No valuation role set: every desk user, but no portal (website) user
		with change_settings("Stock Settings", {"restrict_stock_valuation_to_role": None}):
			frappe.set_user(get_user_without_roles())
			self.assertFalse(has_valuation_read_permission())
			frappe.set_user("Administrator")

	def test_report_match_conditions(self):
		self.assertEqual(get_report_match_conditions("GL Entry"), "")

		# HR Users run Employees Receivable but can't read GL Entry: their User Permissions still apply
		make_restricted_user(self, ["HR User"], "Cost Center", "_Test Cost Center - _TC")
		self.assertFalse(frappe.has_permission("GL Entry", "read"))
		conditions = get_report_match_conditions("GL Entry", alias="gle")
		self.assertIn("gle.`cost_center` IN ('_Test Cost Center - _TC')", conditions)
		self.assertNotIn("tabGL Entry", conditions)

	def test_gl_report_permission(self):
		make_restricted_user(self, ["Purchase User", "HR User"])
		self.assertFalse(frappe.has_permission("GL Entry", "read"))
		self.assertRaises(frappe.PermissionError, profit_and_loss, frappe._dict({
			"company": "_Test Company",
			"from_fiscal_year": "_Test Fiscal Year 2013",
			"to_fiscal_year": "_Test Fiscal Year 2013",
			"periodicity": "Yearly",
		}))

		# Reports meant for other roles go by their report roles, e.g. Budget Variance, HR's own ledgers and receivables
		budget_variance(frappe._dict({
			"company": "_Test Company",
			"from_fiscal_year": "_Test Fiscal Year 2013",
			"to_fiscal_year": "_Test Fiscal Year 2013",
			"period": "Yearly",
			"budget_against": "Cost Center",
			"budget_against_filter": [],
		}))
		employees_receivable(frappe._dict({
			"company": "_Test Company",
			"report_date": frappe.utils.today(),
			"ageing_range": "30, 60, 90, 120",
			"ageing_based_on": "Posting Date",
		}))
		accounts_receivable(frappe._dict({
			"company": "_Test Company",
			"report_date": frappe.utils.today(),
			"ageing_range": "30, 60, 90, 120",
			"ageing_based_on": "Posting Date",
		}))
