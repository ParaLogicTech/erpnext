# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.tests.utils import get_user_without_roles
from erpnext.utilities.doctype.rename_tool.rename_tool import get_doctypes


class TestRenameTool(IntegrationTestCase):
	def test_get_doctypes_permission(self):
		self.assertTrue(get_doctypes())

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_doctypes)
