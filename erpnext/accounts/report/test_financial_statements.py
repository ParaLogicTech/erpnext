import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.report.profit_and_loss_statement.profit_and_loss_statement import (
	execute as execute_profit_and_loss,
)
from erpnext.tests.utils import make_restricted_user

COMPANY = "_Test Company"
COST_CENTER = "_Test Cost Center - _TC"
OTHER_COST_CENTER = "_Test Cost Center 2 - _TC"
INCOME_ACCOUNT = "Test Restricted Income - _TC"
BANK = "_Test Bank - _TC"
FISCAL_YEAR = "_Test Fiscal Year 2045"
POSTING_DATE = "2045-06-15"


def make_cost_center_entries():
	"""Income of 100 in COST_CENTER and 1000 in OTHER_COST_CENTER, on an account no other test uses"""
	if not frappe.db.exists("Account", INCOME_ACCOUNT):
		frappe.get_doc({
			"doctype": "Account",
			"account_name": "Test Restricted Income",
			"parent_account": "Direct Income - _TC",
			"company": COMPANY,
		}).insert()

	make_journal_entry(BANK, INCOME_ACCOUNT, 100, cost_center=COST_CENTER, posting_date=POSTING_DATE, submit=True)
	make_journal_entry(BANK, INCOME_ACCOUNT, 1000, cost_center=OTHER_COST_CENTER, posting_date=POSTING_DATE, submit=True)


class TestFinancialStatements(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_financial_statements")
		self.addCleanup(frappe.db.rollback, save_point="before_test_financial_statements")

	def test_user_permissions(self):
		make_cost_center_entries()
		filters = frappe._dict({
			"company": COMPANY,
			"from_fiscal_year": FISCAL_YEAR,
			"to_fiscal_year": FISCAL_YEAR,
			"periodicity": "Yearly",
		})

		def get_income():
			data = execute_profit_and_loss(frappe._dict(filters))[1]
			return next(row["total"] for row in data if row.get("account") == INCOME_ACCOUNT)

		self.assertEqual(get_income(), 1100)

		# Totals leave out the cost centers the user isn't permitted
		make_restricted_user(self, ["Accounts Manager"], "Cost Center", COST_CENTER)
		self.assertEqual(get_income(), 100)
