# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase


class TestItemMovementClass(IntegrationTestCase):
	def test_system_classes_are_fixed(self):
		self.assertRaisesRegex(frappe.ValidationError, "can't be renamed",
			frappe.rename_doc, "Item Movement Class", "New", "_Test Recent")
		self.assertRaisesRegex(frappe.ValidationError, "can't be deleted",
			frappe.delete_doc, "Item Movement Class", "New")
