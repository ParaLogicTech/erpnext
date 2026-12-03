import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.tests.utils import get_user_without_roles
from erpnext.utilities import check_page_permission


class TestUtilities(FrappeTestCase):
	def test_page_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		check_page_permission("sales-funnel")

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, check_page_permission, "sales-funnel")
