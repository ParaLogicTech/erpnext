import frappe
from frappe.tests.utils import FrappeTestCase, change_settings

from erpnext.stock.utils import has_valuation_read_permission
from erpnext.tests.utils import get_user_without_roles


class TestStockUtils(FrappeTestCase):
	def test_valuation_read_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertTrue(has_valuation_read_permission())

		# No valuation role set: every desk user, but no portal (website) user
		with change_settings("Stock Settings", {"restrict_stock_valuation_to_role": None}):
			frappe.set_user(get_user_without_roles())
			self.assertFalse(has_valuation_read_permission())
			frappe.set_user("Administrator")
