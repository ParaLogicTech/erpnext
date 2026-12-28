import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.test_financial_statements import (
	COMPANY,
	COST_CENTER,
	FISCAL_YEAR,
	INCOME_ACCOUNT,
	make_cost_center_entries,
)
from erpnext.accounts.report.trial_balance.trial_balance import execute
from erpnext.tests.utils import make_restricted_user


class TestTrialBalance(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_trial_balance")
		self.addCleanup(frappe.db.rollback, save_point="before_test_trial_balance")

	def test_user_permissions(self):
		make_cost_center_entries()

		def get_income_row():
			data = execute(frappe._dict({
				"company": COMPANY,
				"fiscal_year": FISCAL_YEAR,
				"from_date": "2045-07-01",
				"to_date": "2045-12-31",
			}))[1]
			return next(row for row in data if row.get("account") == INCOME_ACCOUNT)

		self.assertEqual(get_income_row()["opening_credit"], 1100)

		# Opening balances leave out the cost centers the user isn't permitted
		make_restricted_user(self, ["Accounts Manager"], "Cost Center", COST_CENTER)
		self.assertEqual(get_income_row()["opening_credit"], 100)
