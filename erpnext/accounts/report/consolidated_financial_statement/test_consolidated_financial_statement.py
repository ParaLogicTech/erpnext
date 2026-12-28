import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.consolidated_financial_statement.consolidated_financial_statement import execute
from erpnext.accounts.report.test_financial_statements import FISCAL_YEAR, POSTING_DATE
from erpnext.tests.utils import make_restricted_user

# _Test Company 3 is the group company of _Test Company 4, which is the group company of _Test Company 5
GROUP_COMPANY = "_Test Company 3"
COMPANIES = {"_Test Company 3": "_TC3", "_Test Company 4": "_TC4", "_Test Company 5": "_TC5"}


def make_entry(company, debit_account, credit_account, amount):
	abbr = COMPANIES[company]
	cost_center = f"Main - {abbr}"
	jv = frappe.get_doc({
		"doctype": "Journal Entry",
		"company": company,
		"posting_date": POSTING_DATE,
		"accounts": [
			{"account": f"{debit_account} - {abbr}", "cost_center": cost_center, "debit_in_account_currency": amount},
			{"account": f"{credit_account} - {abbr}", "cost_center": cost_center, "credit_in_account_currency": amount},
		],
	})
	jv.insert()
	jv.submit()


def make_entries():
	make_entry("_Test Company 3", "Cash", "Sales", 100)
	make_entry("_Test Company 4", "Cash", "Sales", 200)
	make_entry("_Test Company 5", "Cash", "Sales", 400)
	make_entry("_Test Company 5", "Cost of Goods Sold", "Cash", 50)


class TestConsolidatedFinancialStatement(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_consolidated_financial_statement")
		self.addCleanup(frappe.db.rollback, save_point="before_test_consolidated_financial_statement")

	def get_rows(self, report, **filters):
		filters = frappe._dict({
			"company": GROUP_COMPANY,
			"from_fiscal_year": FISCAL_YEAR,
			"to_fiscal_year": FISCAL_YEAR,
			"report": report,
			"presentation_currency": "INR",
			**filters,
		})
		data = execute(filters)[1]
		return {row.get("account") or row.get("account_name"): row for row in data if row}

	def get_changes(self, before, after, account):
		"""Values the row gained per company between two runs, so entries other tests left in the year don't matter"""
		return {company: after[account][company] - before.get(account, {}).get(company, 0) for company in COMPANIES}

	def test_profit_and_loss(self):
		before = self.get_rows("Profit and Loss Statement")
		make_entries()
		after = self.get_rows("Profit and Loss Statement")

		# Each company's column shows its own entries
		self.assertEqual(self.get_changes(before, after, "Sales"), {
			"_Test Company 3": 100, "_Test Company 4": 200, "_Test Company 5": 400,
		})
		self.assertEqual(self.get_changes(before, after, "Cost of Goods Sold"), {
			"_Test Company 3": 0, "_Test Company 4": 0, "_Test Company 5": 50,
		})
		self.assertEqual(after["Sales"]["total"] - before.get("Sales", {}).get("total", 0), 700)

		self.assertEqual(self.get_changes(before, after, "Profit for the year"), {"_Test Company 3": 100, "_Test Company 4": 200, "_Test Company 5": 350})

	def test_accumulated_in_group_company(self):
		before = self.get_rows("Profit and Loss Statement", accumulated_in_group_company=1)
		make_entries()
		after = self.get_rows("Profit and Loss Statement", accumulated_in_group_company=1)

		# A group company's column adds up its subsidiaries
		self.assertEqual(self.get_changes(before, after, "Sales"), {
			"_Test Company 3": 700, "_Test Company 4": 600, "_Test Company 5": 400,
		})

	def test_balance_sheet(self):
		before = self.get_rows("Balance Sheet")
		make_entries()
		after = self.get_rows("Balance Sheet")

		self.assertEqual(self.get_changes(before, after, "Cash"), {
			"_Test Company 3": 100, "_Test Company 4": 200, "_Test Company 5": 350,
		})

	def test_cash_flow(self):
		before = self.get_rows("Cash Flow")
		make_entries()
		after = self.get_rows("Cash Flow")

		self.assertEqual(self.get_changes(before, after, "Profit for the year"), {
			"_Test Company 3": 100, "_Test Company 4": 200, "_Test Company 5": 350,
		})

	def test_user_permissions(self):
		user = make_restricted_user(self, ["Accounts Manager"], "Company", "_Test Company 4")
		before = self.get_rows("Profit and Loss Statement")

		frappe.set_user("Administrator")
		make_entries()
		frappe.set_user(user)

		# Only the permitted company's entries count, and its subsidiary's, since Company is a tree
		after = self.get_rows("Profit and Loss Statement")
		self.assertEqual(self.get_changes(before, after, "Sales"), {
			"_Test Company 3": 0, "_Test Company 4": 200, "_Test Company 5": 400,
		})

	def test_requires_gl_entry_read(self):
		make_restricted_user(self, ["Purchase User"])
		self.assertRaises(frappe.PermissionError, self.get_rows, "Profit and Loss Statement")
