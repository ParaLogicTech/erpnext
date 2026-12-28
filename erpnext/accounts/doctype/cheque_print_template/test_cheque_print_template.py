# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.cheque_print_template.cheque_print_template import (
	create_or_update_cheque_print_format,
)
from erpnext.tests.utils import get_user_without_roles


class TestChequePrintTemplate(IntegrationTestCase):
	def test_create_or_update_cheque_print_format(self):
		template = frappe.get_doc({
			"doctype": "Cheque Print Template",
			"bank_name": "_Test Cheque Bank",
		}).insert()

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, create_or_update_cheque_print_format, template.name)
		frappe.set_user("Administrator")

		create_or_update_cheque_print_format(template.name)

		self.assertEqual(frappe.db.get_value("Print Format", template.name, "doc_type"), "Payment Entry")
		self.assertTrue(frappe.db.get_value("Cheque Print Template", template.name, "has_print_format"))
