# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.payment_order.payment_order import make_payment_records
from erpnext.tests.utils import get_user_without_roles


class TestPaymentOrder(IntegrationTestCase):
	def test_make_payment_records_permission(self):
		payment_order = frappe.get_doc({
			"doctype": "Payment Order",
			"company": "_Test Company",
			"payment_order_type": "Payment Entry",
		}).insert(ignore_mandatory=True)

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, make_payment_records, payment_order.name, "_Test Supplier")
