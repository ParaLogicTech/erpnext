import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.report.cash_flow.cash_flow import execute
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

FIXED_ASSET_ACCOUNT = "_Test Fixed Asset - _TC"
DEPRECIATION_ACCOUNT = "Depreciation - _TC"
ACCUMULATED_DEPRECIATION_ACCOUNT = "Accumulated Depreciation - _TC"
EQUITY_ACCOUNT = "Capital Stock - _TC"

ROW_LABELS = (
	"Profit for the year",
	"Depreciation",
	"Net Cash from Operations",
	"Net Change in Fixed Asset",
	"Net Cash from Investing",
	"Net Change in Equity",
	"Net Cash from Financing",
	"Net Change in Cash",
)


class TestCashFlow(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_cash_flow")
		self.addCleanup(frappe.db.rollback, save_point="before_test_cash_flow")

	def get_values(self, key="total"):
		filters = frappe._dict({
			"company": COMPANY,
			"from_fiscal_year": FISCAL_YEAR,
			"to_fiscal_year": FISCAL_YEAR,
			"periodicity": "Monthly",
		})
		data = execute(filters)[1]
		rows = {row.get("account_name"): row for row in data if row}
		return {label: rows.get(label, {}).get(key, 0) for label in ROW_LABELS}

	def get_changes(self, before, after):
		"""Values each row gained between two runs, so entries other tests left in the year don't matter"""
		return {label: after[label] - before[label] for label in ROW_LABELS}

	def make_entries(self):
		make_cost_center_entries()
		make_journal_entry(DEPRECIATION_ACCOUNT, ACCUMULATED_DEPRECIATION_ACCOUNT, 50, posting_date=POSTING_DATE, submit=True)
		make_journal_entry(FIXED_ASSET_ACCOUNT, BANK, 500, cost_center=OTHER_COST_CENTER, posting_date=POSTING_DATE, submit=True)
		make_journal_entry(BANK, EQUITY_ACCOUNT, 300, posting_date="2045-08-10", submit=True)

	def test_sections(self):
		before = self.get_values()
		self.make_entries()

		self.assertEqual(self.get_changes(before, self.get_values()), {
			# Income 1100 less depreciation 50
			"Profit for the year": 1050,
			# Depreciation is added back: it isn't cash
			"Depreciation": 50,
			"Net Cash from Operations": 1100,
			"Net Change in Fixed Asset": -500,
			"Net Cash from Investing": -500,
			"Net Change in Equity": 300,
			"Net Cash from Financing": 300,
			# What the bank account gained
			"Net Change in Cash": 900,
		})

	def test_periods(self):
		before_june, before_august = self.get_values("jun_2045"), self.get_values("aug_2045")
		self.make_entries()

		june = self.get_changes(before_june, self.get_values("jun_2045"))
		self.assertEqual(june["Net Change in Fixed Asset"], -500)
		self.assertEqual(june["Net Change in Equity"], 0)
		self.assertEqual(june["Net Change in Cash"], 600)

		august = self.get_changes(before_august, self.get_values("aug_2045"))
		self.assertEqual(august["Net Change in Equity"], 300)
		self.assertEqual(august["Net Change in Cash"], 300)

	def test_user_permissions(self):
		user = make_restricted_user(self, ["Accounts Manager"], "Cost Center", COST_CENTER)
		before = self.get_values()

		frappe.set_user("Administrator")
		self.make_entries()
		frappe.set_user(user)

		# The income in the other cost center is left out. Balance sheet entries don't record a cost center, so
		# the user sees all of them
		changes = self.get_changes(before, self.get_values())
		self.assertEqual(changes["Profit for the year"], 50)
		self.assertEqual(changes["Net Cash from Operations"], 100)

	def test_requires_gl_entry_read(self):
		make_restricted_user(self, ["Purchase User"])
		self.assertRaises(frappe.PermissionError, self.get_values)
