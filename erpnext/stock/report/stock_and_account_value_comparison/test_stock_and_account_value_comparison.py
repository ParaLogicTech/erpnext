import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.report.stock_and_account_value_comparison.stock_and_account_value_comparison import execute
from erpnext.tests.utils import make_restricted_user


class TestStockAndAccountValueComparison(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_stock_and_account_value_comparison")
		self.addCleanup(frappe.db.rollback, save_point="before_test_stock_and_account_value_comparison")

	def test_valuation_permission(self):
		filters = frappe._dict({"company": "_Test Company", "to_date": "2013-12-31"})
		make_restricted_user(self, ["Stock User"])
		execute(filters)

		frappe.db.set_single_value("Stock Settings", "restrict_stock_valuation_to_role", "Stock Manager")
		self.assertRaises(frappe.PermissionError, execute, filters)
