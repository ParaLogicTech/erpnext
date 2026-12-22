import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.report.profitability_analysis.profitability_analysis import execute
from erpnext.accounts.report.test_financial_statements import (
	BANK,
	COMPANY,
	COST_CENTER,
	FISCAL_YEAR,
	OTHER_COST_CENTER,
	POSTING_DATE,
	make_cost_center_entries,
)
from erpnext.tests.utils import make_restricted_user

EXPENSE_ACCOUNT = "_Test Account Cost for Goods Sold - _TC"
ROOT_COST_CENTER = "_Test Company - _TC"
PROJECT = "_Test Profitability Project"


class TestProfitabilityAnalysis(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_profitability_analysis")
		self.addCleanup(frappe.db.rollback, save_point="before_test_profitability_analysis")

	def get_rows(self, **filters):
		filters = frappe._dict({
			"company": COMPANY,
			"fiscal_year": FISCAL_YEAR,
			"from_date": "2045-06-01",
			"to_date": "2045-06-30",
			"show_zero_values": 1,
			**filters,
		})
		data = execute(filters)[1]
		return {row["account"]: row for row in data if row.get("account")}

	def get_changes(self, before, after):
		"""Values each row gained between two runs, so entries other tests left in the period don't matter"""
		return {
			account: {key: after[account][key] - before.get(account, {}).get(key, 0) for key in ("income", "expense", "gross_profit_loss")}
			for account in after
		}

	def test_values_by_cost_center(self):
		before = self.get_rows()

		make_cost_center_entries()
		make_journal_entry(EXPENSE_ACCOUNT, BANK, 30, cost_center=COST_CENTER, posting_date=POSTING_DATE, submit=True)
		# Outside the date range
		make_journal_entry(BANK, "Sales - _TC", 5000, cost_center=COST_CENTER, posting_date="2045-07-01", submit=True)

		changes = self.get_changes(before, self.get_rows())
		self.assertEqual(changes[COST_CENTER], {"income": 100, "expense": 30, "gross_profit_loss": 70})
		self.assertEqual(changes[OTHER_COST_CENTER], {"income": 1000, "expense": 0, "gross_profit_loss": 1000})

		# The parent cost center and the total add up their children
		self.assertEqual(changes[ROOT_COST_CENTER], {"income": 1100, "expense": 30, "gross_profit_loss": 1070})
		self.assertEqual(changes["'Total'"], {"income": 1100, "expense": 30, "gross_profit_loss": 1070})

	def test_values_by_project(self):
		if not frappe.db.exists("Project", PROJECT):
			frappe.get_doc({"doctype": "Project", "project_name": PROJECT, "company": COMPANY}).insert()

		before = self.get_rows(based_on="Project")
		make_journal_entry(BANK, "Sales - _TC", 400, posting_date=POSTING_DATE, project=PROJECT, submit=True)
		make_journal_entry(EXPENSE_ACCOUNT, BANK, 150, posting_date=POSTING_DATE, project=PROJECT, submit=True)
		# No project: not in the report
		make_journal_entry(BANK, "Sales - _TC", 900, posting_date=POSTING_DATE, submit=True)

		changes = self.get_changes(before, self.get_rows(based_on="Project"))
		self.assertEqual(changes[PROJECT], {"income": 400, "expense": 150, "gross_profit_loss": 250})
		self.assertEqual(changes["'Total'"], {"income": 400, "expense": 150, "gross_profit_loss": 250})

	def test_zero_rows_hidden(self):
		make_cost_center_entries()
		rows = self.get_rows(show_zero_values=0)
		self.assertIn(COST_CENTER, rows)
		self.assertNotIn("_Test Write Off Cost Center - _TC", rows)

		self.assertIn("_Test Write Off Cost Center - _TC", self.get_rows(show_zero_values=1))

	def test_invalid_based_on(self):
		self.assertRaises(frappe.ValidationError, self.get_rows, based_on="Customer")

	def test_user_permissions(self):
		make_cost_center_entries()
		admin_rows = self.get_rows()

		# Only the permitted cost center counts, in the parent and the total too
		make_restricted_user(self, ["Accounts Manager"], "Cost Center", COST_CENTER)
		rows = self.get_rows()
		self.assertEqual(rows[ROOT_COST_CENTER]["income"], admin_rows[COST_CENTER]["income"])
		self.assertEqual(rows["'Total'"]["income"], admin_rows[COST_CENTER]["income"])
		self.assertEqual(rows[OTHER_COST_CENTER]["income"], 0)

	def test_requires_gl_entry_read(self):
		make_restricted_user(self, ["Purchase User"])
		self.assertRaises(frappe.PermissionError, self.get_rows)
