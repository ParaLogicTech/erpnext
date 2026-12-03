# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import nowdate

from erpnext.stock.doctype.quick_stock_balance.quick_stock_balance import get_stock_item_details
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.utils import get_user_without_roles


class TestQuickStockBalance(FrappeTestCase):
	def test_stock_value_needs_value_field_and_valuation_role(self):
		self.addCleanup(frappe.set_user, "Administrator")
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=5, basic_rate=100)
		args = {"warehouse": "_Test Warehouse - _TC", "date": nowdate(), "item": "_Test Item"}
		stock_user = get_user_with_roles("test_qsb_stock_user@example.com", "Stock User")
		accounts_manager = get_user_with_roles("test_qsb_accounts_manager@example.com", "Accounts Manager")

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_stock_item_details, **args)

		# Stock User can open Quick Stock Balance, but not its Value field
		frappe.set_user(stock_user)
		out = get_stock_item_details(**args)
		self.assertTrue(out["qty"])
		self.assertNotIn("value", out)

		frappe.set_user(accounts_manager)
		self.assertIn("value", get_stock_item_details(**args))
		frappe.set_user("Administrator")

		with change_settings("Stock Settings", {"restrict_stock_valuation_to_role": "Stock Manager"}):
			frappe.set_user(accounts_manager)
			self.assertNotIn("value", get_stock_item_details(**args))
			frappe.set_user("Administrator")


def get_user_with_roles(email, *roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc({
			"doctype": "User",
			"email": email,
			"first_name": email,
			"send_welcome_email": 0,
		}).insert(ignore_permissions=True)

	frappe.get_doc("User", email).add_roles(*roles)
	return email
