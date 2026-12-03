# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.doctype.transaction_type.transaction_type import get_transaction_type_details
from erpnext.tests.utils import get_user_without_roles


class TestTransactionType(FrappeTestCase):
	def test_details_are_for_desk_users(self):
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_transaction_type_details, {"doctype": "Sales Invoice"}, [])
