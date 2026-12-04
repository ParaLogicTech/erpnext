import frappe
from frappe.tests.utils import FrappeTestCase, change_settings

from erpnext.stock.dashboard.item_dashboard import get_data
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.utils import get_user_with_roles


class TestItemDashboard(FrappeTestCase):
	def test_valuation_rate_needs_valuation_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=5, basic_rate=100)
		args = {"item_code": "_Test Item", "warehouse": "_Test Warehouse - _TC"}

		self.assertTrue(get_data(**args)[0].get("valuation_rate"))

		stock_user = get_user_with_roles("test_dashboard_stock_user@example.com", "Stock User")
		with change_settings("Stock Settings", {"restrict_stock_valuation_to_role": "Stock Manager"}):
			frappe.set_user(stock_user)
			rows = get_data(**args)
			self.assertTrue(rows[0].get("actual_qty"))
			self.assertNotIn("valuation_rate", rows[0])
			self.assertRaises(frappe.ValidationError, get_data, sort_by="valuation_rate", **args)
			frappe.set_user("Administrator")
