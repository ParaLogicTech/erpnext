import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.account_group_mapping.account_group_mapping import execute
from erpnext.accounts.report.test_financial_statements import (
	COMPANY,
	COST_CENTER,
	INCOME_ACCOUNT,
	make_cost_center_entries,
)
from erpnext.tests.utils import make_restricted_user


class TestAccountGroupMapping(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_account_group_mapping")
		self.addCleanup(frappe.db.rollback, save_point="before_test_account_group_mapping")

	def test_user_permissions(self):
		make_cost_center_entries()

		def get_income_credit():
			data = execute(frappe._dict({
				"company": COMPANY,
				"report_type": "Profit and Loss",
				"from_date": "2045-06-01",
				"to_date": "2045-06-30",
			}))[1]
			return next(row.credit for row in data if row.account == INCOME_ACCOUNT)

		self.assertEqual(get_income_credit(), 1100)

		# Totals leave out the cost centers the user isn't permitted
		make_restricted_user(self, ["Accounts User"], "Cost Center", COST_CENTER)
		self.assertEqual(get_income_credit(), 100)
