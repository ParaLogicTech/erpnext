import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock import get_warehouse_account_map
from erpnext.stock.report.stock_and_account_value_comparison.stock_and_account_value_comparison import execute
from erpnext.tests.utils import insert_record, make_restricted_user


class TestStockAndAccountValueComparison(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_stock_and_account_value_comparison")
		self.addCleanup(frappe.db.rollback, save_point="before_test_stock_and_account_value_comparison")

	def test_valuation_permission(self):
		filters = frappe._dict({"company": "_Test Company", "to_date": "2013-12-31"})
		make_restricted_user(self, ["Stock User"])
		execute(filters)

		frappe.db.set_single_value("Stock Settings", "restrict_stock_valuation_to_role", "Stock Manager")
		self.assertRaises(frappe.PermissionError, execute, filters)

	def test_warehouse_permissions(self):
		# For the restricted user, half of this transfer would show a difference against the whole voucher's GL
		make_voucher([("_Test Warehouse - _TC", -100), ("_Test Warehouse 1 - _TC", 100)])
		allowed = make_voucher([("_Test Warehouse 1 - _TC", 50)])
		hidden = make_voucher([("_Test Warehouse - _TC", 50)])
		self.assertEqual(get_differences(), {allowed: 50, hidden: 50})

		make_restricted_user(self, ["Stock User"], "Warehouse", "_Test Warehouse 1 - _TC")
		self.assertEqual(get_differences(), {allowed: 50})

	def test_cost_center_permissions(self):
		allowed = make_voucher([("_Test Warehouse - _TC", 50)], gl_entries=[("_Test Cost Center - _TC", 40)])
		hidden = make_voucher([("_Test Warehouse - _TC", 50)], gl_entries=[("_Test Cost Center 2 - _TC", 40)])
		self.assertEqual(get_differences(), {allowed: 10, hidden: 10})

		make_restricted_user(self, ["Stock User"], "Cost Center", "_Test Cost Center - _TC")
		self.assertEqual(get_differences(), {allowed: 10})

	def test_rounded_account_value(self):
		# Only the company currency amounts are rounded when saved
		voucher_no = make_voucher([("_Test Warehouse - _TC", 40)], gl_entries=[("_Test Cost Center - _TC", 40)])
		frappe.db.set_value("GL Entry", {"voucher_no": voucher_no}, "debit_in_account_currency", 40.006)
		self.assertEqual(get_differences(), {})


def make_voucher(stock_entries, gl_entries=()):
	voucher_no = frappe.generate_hash(length=10)
	for warehouse, value in stock_entries:
		insert_record(
			"Stock Ledger Entry",
			company="_Test Company",
			item_code="_Test Item",
			warehouse=warehouse,
			posting_date="2045-06-15",
			posting_time="10:00",
			voucher_type="Stock Entry",
			voucher_no=voucher_no,
			stock_value_difference=value,
			docstatus=1,
		)

	account = get_warehouse_account_map("_Test Company")[stock_entries[0][0]].account
	for cost_center, value in gl_entries:
		insert_record(
			"GL Entry",
			company="_Test Company",
			account=account,
			cost_center=cost_center,
			posting_date="2045-06-15",
			voucher_type="Stock Entry",
			voucher_no=voucher_no,
			debit=value,
			credit=0,
			debit_in_account_currency=value,
			credit_in_account_currency=0,
		)

	return voucher_no


def get_differences():
	data = execute(frappe._dict({"company": "_Test Company", "from_date": "2045-06-01", "to_date": "2045-06-30"}))[1]
	return {d.voucher_no: d.difference_value for d in data}
