# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.setup.doctype.email_digest.email_digest import get_digest_msg
from erpnext.tests.utils import get_user_without_roles


class TestEmailDigest(FrappeTestCase):
	def test_get_digest_msg_needs_read_permission(self):
		digest = frappe.get_doc({
			"doctype": "Email Digest",
			"__newname": "_Test Email Digest",
			"company": "_Test Company",
			"frequency": "Daily",
			"recipient_list": "test@example.com",
		}).insert()

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_digest_msg, digest.name)
		frappe.set_user("Administrator")
