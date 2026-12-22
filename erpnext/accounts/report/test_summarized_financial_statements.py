# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, formatdate, getdate

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.report.financial_ratios.financial_ratios import execute as execute_ratios
from erpnext.accounts.report.statement_of_changes_in_equity.statement_of_changes_in_equity import (
	execute as execute_changes_in_equity,
)
from erpnext.accounts.report.summarized_balance_sheet.summarized_balance_sheet import execute as execute_balance_sheet
from erpnext.accounts.report.summarized_cash_flow.summarized_cash_flow import execute as execute_cash_flow
from erpnext.accounts.report.summarized_financial_statements import SummarizedFinancialReport
from erpnext.accounts.report.summarized_profit_and_loss.summarized_profit_and_loss import (
	execute as execute_profit_and_loss,
)
from erpnext.accounts.utils import FiscalYearError
from erpnext.tests.utils import make_restricted_user

COMPANY = "_Test Company"
# No other GL Entries are this far ahead
# Formulas can't use keys starting with an underscore, so these names don't start with one
REPORT_DATE = "2034-03-20"
OTHER_COST_CENTER = "_Test Cost Center 2 - _TC"

SALES = "Test SFS Sales - _TC"
RENT = "Test SFS Rent - _TC"
BANK = "Test SFS Bank - _TC"
LOAN = "Test SFS Loan - _TC"
CAPITAL = "Test SFS Capital - _TC"
RESERVE = "Test SFS Reserve - _TC"


class TestSummarizedFinancialStatements(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		clear_account_group_cache()
		cls.addClassCleanup(clear_account_group_cache)

		for account_name, parent_account in [
			("Test SFS Sales", "Direct Income - _TC"),
			("Test SFS Rent", "Indirect Expenses - _TC"),
			("Test SFS Bank", "Bank Accounts - _TC"),
			("Test SFS Loan", "Loans (Liabilities) - _TC"),
			("Test SFS Capital", "Equity - _TC"),
			("Test SFS Reserve", "Equity - _TC"),
		]:
			if not frappe.db.exists("Account", f"{account_name} - _TC"):
				frappe.get_doc({
					"doctype": "Account", "account_name": account_name, "parent_account": parent_account, "company": COMPANY,
				}).insert()

		make_group("Test SFS Revenue", "Profit and Loss", "Income", [account_row(SALES)])
		make_group("Test SFS Expenses", "Profit and Loss", "Expense", [account_row(RENT)])
		make_group("Test SFS P&L", "Profit and Loss", "Income", [
			{"row_type": "Section Break", "section_name": "Revenue"},
			group_row("Test SFS Revenue"),
			{"row_type": "Section Total", "section_name": "Gross Revenue", "options": "Section Total"},
			group_row("Test SFS Expenses"),
			{"row_type": "Section Total", "section_name": "Net Profit"},
			{"row_type": "Formula", "section_name": "Margin", "value_type": "Percent",
				"options": "running_grand_total / groups['Test SFS Revenue'] * 100 if groups['Test SFS Revenue'] else 0"},
			{"row_type": "Formula", "section_name": "Double Sales", "options": "variables['double_sales']", "hidden": 1},
			{"row_type": "Profit and Loss", "section_name": "Company Profit"},
		], group_level="Report Root", variables=[{"variable_name": "double_sales", "expression": "groups['Test SFS Revenue'] * 2"}])

		make_group("Test SFS Assets", "Balance Sheet", "Asset", [account_row(BANK)])
		make_group("Test SFS Liabilities", "Balance Sheet", "Liability", [account_row(LOAN)])
		make_group("Test SFS Equity", "Balance Sheet", "Equity", [account_row(CAPITAL)])
		make_group("Test SFS Reserves", "Balance Sheet", "Equity", [account_row(RESERVE)])
		make_group("Test SFS Balance Sheet", "Balance Sheet", "Asset", [
			group_row("Test SFS Assets"),
			{"row_type": "Section Total", "section_name": "Total Assets", "options": "Test SFS Assets"},
			{"row_type": "Section Break", "section_name": "Equity and Liabilities"},
			group_row("Test SFS Liabilities"),
			group_row("Test SFS Equity"),
			group_row("Test SFS Reserves"),
			# A Profit and Loss Report Root brings in the profit
			group_row("Test SFS P&L"),
			{"row_type": "Section Total", "section_name": "Total Equity and Liabilities", "reverse_sign": 1,
				"options": "Test SFS Liabilities\nTest SFS Equity\nTest SFS Reserves\nTest SFS P&L"},
		], group_level="Report Root")

		make_group("Test SFS Cash Flow", "Cash Flow", "Asset", [
			{"row_type": "Formula", "section_name": "Opening Cash", "options": "get_group_opening_balance('Test SFS Assets')"},
			group_row("Test SFS Liabilities"),
			{"row_type": "Formula", "section_name": "Cash Additions", "options": "get_fixed_asset_additions('Test SFS Assets')"},
			{"row_type": "Formula", "section_name": "Cash Disposals", "options": "get_fixed_asset_disposals('Test SFS Assets')"},
			{"row_type": "Formula", "section_name": "Closing Cash", "options": "get_group_closing_balance('Test SFS Assets')"},
		], group_level="Report Root")

		make_group("Test SFS Ratios", "Ratios", "Asset", [
			account_row(SALES),
			account_row(BANK),
			{"row_type": "Formula", "section_name": "Bank to Sales", "value_type": "Float",
				"options": "accounts['Test SFS Bank - _TC'] / accounts['Test SFS Sales - _TC']"},
		], group_level="Report Root")

		make_group("Test SFS Changes in Equity", "Statement of Changes in Equity", "Equity", [
			account_row(CAPITAL),
			group_row("Test SFS Reserves"),
			{"row_type": "Formula", "section_name": "Balance at {from_date}", "options": "opening_balance"},
			{"row_type": "Formula", "section_name": "Profit", "options": "profit"},
			{"row_type": "Formula", "section_name": "Contributions", "options": "contributions"},
			{"row_type": "Formula", "section_name": "Balance at {to_date}", "options": "closing_balance"},
		], group_level="Report Root")

		post(BANK, CAPITAL, 10000, "2033-01-20")
		post(BANK, SALES, 500, "2033-03-05")
		post(RENT, BANK, 200, "2033-11-10")
		post(BANK, SALES, 1000, "2034-01-15")
		post(BANK, LOAN, 3000, "2034-01-15")
		post(BANK, CAPITAL, 2000, "2034-02-01")
		# A reserve transfer
		post(CAPITAL, RESERVE, 500, "2034-02-10")
		post(BANK, SALES, 400, "2034-03-10", cost_center=OTHER_COST_CENTER)
		post(RENT, BANK, 100, "2034-03-10", cost_center=OTHER_COST_CENTER)
		# After the Report Date
		post(BANK, SALES, 999, "2034-03-25")

	def setUp(self):
		frappe.db.savepoint("before_test_summarized_statements")
		self.addCleanup(frappe.db.rollback, save_point="before_test_summarized_statements")

	def test_profit_and_loss(self):
		columns, data = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1})
		self.assertEqual([c["fieldname"] for c in columns], [
			"account_display", "mtd_actual_display", "mtd_prev_year_display", "ytd_actual_display", "ytd_prev_year_display",
		])
		self.assertEqual(get_values(data, "mtd_actual", "ytd_actual", "ytd_prev_year"), [
			("Revenue", None, None, None),
			("Test SFS Revenue", 400, 1400, 500),
			("Gross Revenue", 400, 1400, 500),
			("Test SFS Expenses", 100, 100, 0),
			("Net Profit", 300, 1300, 500),
			("Margin", 75, 1300 / 1400 * 100, 100),
			("Company Profit", 300, 1300, 500),
		])

		# Hidden rows and their values
		data = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1, "show_hidden": 1})[1]
		self.assertIn(("Double Sales", 800, 2800, 1000), get_values(data, "mtd_actual", "ytd_actual", "ytd_prev_year"))

		# A sub group gets a total row
		data = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1, "account_group": "Test SFS Revenue"})[1]
		self.assertEqual(get_values(data, "ytd_actual"), [(SALES, 1400), ("Total", 1400)])

	def test_profit_and_loss_filters_and_tree(self):
		data = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1, "cost_center": OTHER_COST_CENTER})[1]
		self.assertIn(("Net Profit", 300, 300), get_values(data, "mtd_actual", "ytd_actual"))

		data = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1, "tree_view": 1})[1]
		rows = [(d.account_display, d.indent, d.ytd_actual_display) for d in data]
		self.assertIn((SALES, 1, 1400), rows)
		self.assertIn((RENT, 1, 100), rows)

		# Rows per dimension
		data = execute_profit_and_loss({
			"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1, "dimension_fields": '["cost_center"]',
		})[1]
		dimension_rows = [(d.account_display, d.cost_center, d.ytd_actual_display) for d in data if d.is_dimension_row]
		self.assertIn(("_Test Cost Center", "_Test Cost Center - _TC", 1000), dimension_rows)
		self.assertIn(("_Test Cost Center 2", OTHER_COST_CENTER, 400), dimension_rows)

		self.assertRaises(frappe.ValidationError, execute_profit_and_loss, {"company": COMPANY, "format": "Dimension YTD", "dimension_field": "not_a_dimension"})
		self.assertRaises(frappe.ValidationError, execute_profit_and_loss, {"company": COMPANY, "dimension_fields": '["not_a_dimension"]'})

	def test_monthly_and_dimension_formats(self):
		columns, data = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1, "format": "Monthly"})
		self.assertEqual([c["fieldname"] for c in columns][1:], [
			"month_1_2034_actual_display", "month_2_2034_actual_display", "month_3_2034_actual_display", "ytd_actual_display",
		])
		self.assertEqual(columns[3]["label"], "20 Mar 34 Actual")
		self.assertIn(("Test SFS Revenue", 1000, 0, 400, 1400), get_values(
			data, "month_1_2034_actual", "month_2_2034_actual", "month_3_2034_actual", "ytd_actual",
		))

		columns, data = execute_profit_and_loss({
			"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1, "format": "Dimension YTD", "dimension_field": "cost_center",
		})
		main = SummarizedFinancialReport.get_dimension_key("ytd_actual", "_Test Cost Center - _TC")
		other = SummarizedFinancialReport.get_dimension_key("ytd_actual", OTHER_COST_CENTER)
		self.assertEqual([c["fieldname"] for c in columns][1:4], [f"{main}_display", f"{other}_display", "ytd_actual_display"])
		self.assertIn(("Test SFS Revenue", 1000, 400, 1400), get_values(data, main, other, "ytd_actual"))
		self.assertIn(("Company Profit", 1000, 300, 1300), get_values(data, main, other, "ytd_actual"))

	def test_budget(self):
		budget = frappe.get_doc({
			"doctype": "Budget",
			"company": COMPANY,
			"budget_against": "Cost Center",
			"cost_center": "_Test Cost Center - _TC",
			"fiscal_year": "_Test Fiscal Year 2034",
			"accounts": [{"account": RENT, "budget_amount": 36500}],
		})
		budget.insert()
		budget.submit()

		data = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE})[1]
		# The year's budget by days: 20 days of March, 79 days of the year
		self.assertIn(("Test SFS Expenses", 2000, 7900), get_values(data, "mtd_budget", "ytd_budget"))
		self.assertIn(("Company Profit", -2000, -7900), get_values(data, "mtd_budget", "ytd_budget"))

	def test_balance_sheet(self):
		columns, data = execute_balance_sheet({"company": COMPANY, "report_date": REPORT_DATE})
		self.assertEqual(columns[1]["label"], f"Actual ({formatdate(REPORT_DATE)})")
		self.assertEqual(get_values(data, "actual", "prev_year", "prev_closing"), [
			("Test SFS Assets", 16600, 10500, 10300),
			("Total Assets", 16600, 10500, 10300),
			("Equity and Liabilities", None, None, None),
			("Test SFS Liabilities", 3000, 0, 0),
			("Test SFS Equity", 11500, 10000, 10000),
			("Test SFS Reserves", 500, 0, 0),
			("Test SFS P&L", 1600, 500, 300),
			# Reverse Sign shows the credit balance as positive
			("Total Equity and Liabilities", 16600, 10500, 10300),
		])
		self.assertEqual(data[4].group_level, "Sub Group")

	def test_cash_flow(self):
		columns, data = execute_cash_flow({"company": COMPANY, "report_date": REPORT_DATE})
		self.assertEqual(columns[1]["fieldname"], "ytd_actual_display")
		self.assertEqual(get_values(data, "ytd_actual"), [
			("Opening Cash", 10300),
			("Test SFS Liabilities", 3000),
			("Cash Additions", 6300),
			("Cash Disposals", 0),
			("Closing Cash", 16600),
		])

	def test_fiscal_year(self):
		# Test fiscal years are calendar years: an October to September one is patched in
		with patch("erpnext.accounts.report.summarized_financial_statements.get_fiscal_year", side_effect=october_fiscal_year):
			data = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1})[1]
			# November's rent is in the year to date, March 2033's sales in the previous one
			self.assertIn(("Test SFS Expenses", 100, 300, 0), get_values(data, "mtd_actual", "ytd_actual", "ytd_prev_year"))
			self.assertIn(("Company Profit", 300, 1100, 500), get_values(data, "mtd_actual", "ytd_actual", "ytd_prev_year"))

			columns = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1, "format": "Monthly"})[0]
			self.assertEqual([c["fieldname"] for c in columns][1:3], ["month_10_2033_actual_display", "month_11_2033_actual_display"])

			# The previous year closed on 30 September 2033, before November's rent
			data = execute_balance_sheet({"company": COMPANY, "report_date": REPORT_DATE})[1]
			self.assertIn(("Test SFS P&L", 1600, 500, 500), get_values(data, "actual", "prev_year", "prev_closing"))

		# Without an active fiscal year, the calendar year
		with patch("erpnext.accounts.report.summarized_financial_statements.get_fiscal_year", side_effect=FiscalYearError):
			data = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1})[1]
		self.assertIn(("Test SFS Expenses", 100, 100, 0), get_values(data, "mtd_actual", "ytd_actual", "ytd_prev_year"))

	def test_ratios(self):
		columns, data = execute_ratios({"company": COMPANY, "report_date": REPORT_DATE})
		self.assertEqual(columns[1]["label"], "M.T.D 20 Mar 2034")
		self.assertEqual(get_values(data, "mtd_actual", "ytd_actual"), [
			(SALES, 400, 1400),
			(BANK, 16600, 16600),
			("Bank to Sales", 16600 / 400, 16600 / 1400),
		])

	def test_changes_in_equity(self):
		columns, data = execute_changes_in_equity({"company": COMPANY, "report_date": REPORT_DATE})
		capital = "test_sfs_capital__tc"
		self.assertEqual([c["fieldname"] for c in columns], ["account_display", f"{capital}_display", "test_sfs_reserves_display", "total_display", *[c["fieldname"] for c in columns[4:]]])

		rows = {d.account_display: d for d in data}
		opening, closing = rows["Balance at 1 January 2034"], rows["Balance at 20 March 2034"]
		self.assertEqual((opening[capital], closing[capital]), (10000, 11500))
		# The profit goes to the last line, as no line holds the P&L accounts
		self.assertEqual((rows["Profit"][capital], rows["Profit"].test_sfs_reserves), (0, 1300))
		# The opening includes other tests' profits on the shared company, so the difference can carry float noise
		self.assertEqual(flt(closing.test_sfs_reserves - opening.test_sfs_reserves, 2), 1800)
		# The reserve transfer isn't a contribution
		self.assertEqual((rows["Contributions"][capital], rows["Contributions"].test_sfs_reserves), (2000, 0))
		self.assertEqual(rows["Profit"].total_display, 1300)

		# Account rows show their period movement
		self.assertEqual((rows[CAPITAL][capital], rows["Test SFS Reserves"].test_sfs_reserves), (1500, 500))

		# Without a company, the default company's root group is used
		with patch("erpnext.accounts.report.summarized_financial_statements.get_default_company", return_value=COMPANY):
			self.assertEqual(execute_changes_in_equity({"report_date": REPORT_DATE})[0], columns)

	def test_invalid_formulas(self):
		group = frappe.get_doc("Account Group", "Test SFS Ratios")
		group.append("rows", {"row_type": "Formula", "section_name": "Broken", "options": "accounts['missing']"})
		group.append("rows", {"row_type": "Section Total", "section_name": "Bad Total", "options": "Test SFS Missing"})
		group.append("variables", {"variable_name": "broken", "expression": "1 / 0"})
		group.save()
		clear_account_group_cache()
		self.addCleanup(clear_account_group_cache)

		frappe.clear_messages()
		with patch("erpnext.accounts.report.summarized_financial_statements._", side_effect=lambda message, *args, **kwargs: message) as translate:
			execute_ratios({"company": COMPANY, "report_date": REPORT_DATE})

		messages = str(frappe.get_message_log())
		self.assertIn("Error evaluating formula", messages)
		self.assertIn("Error evaluating variable", messages)
		self.assertIn("Invalid Section Total reference", messages)
		translate.assert_any_call("Error evaluating formula {0} on Row #{1}: {2}")
		translate.assert_any_call("Error evaluating variable {0}: {1}")

	def test_asset_additions_by_dimension(self):
		group = frappe.get_doc("Account Group", "Test SFS Cash Flow")
		group.append("rows", {
			"row_type": "Formula",
			"section_name": "Additions Without Cost Center",
			# Balance Sheet GL Entries have no cost center
			"options": "get_asset_additions_and_disposals('Test SFS Assets', filters.year_start_date, filters.report_date, 'cost_center', '')['additions']",
		})
		group.save()
		clear_account_group_cache()
		self.addCleanup(clear_account_group_cache)

		frappe.clear_messages()
		data = execute_cash_flow({"company": COMPANY, "report_date": REPORT_DATE})[1]
		self.assertNotIn("Error evaluating formula", str(frappe.get_message_log()))
		self.assertIn(("Additions Without Cost Center", 6300), get_values(data, "ytd_actual"))

	def test_missing_root(self):
		frappe.db.set_value("Account Group", "Test SFS Cash Flow", "group_level", "Sub Group")
		clear_account_group_cache()
		self.addCleanup(clear_account_group_cache)
		with self.assertRaises(frappe.ValidationError) as error:
			execute_cash_flow({"company": COMPANY, "report_date": REPORT_DATE})
		self.assertIn("Please configure Root Level", str(error.exception))

		self.assertEqual(SummarizedFinancialReport.get_dimension_label("cost_center", None), "No Cost Center")

	def test_user_permissions(self):
		# Only the other cost center's entries count, as if it were the filter
		make_restricted_user(self, ["Accounts Manager"], "Cost Center", OTHER_COST_CENTER)
		data = execute_profit_and_loss({"company": COMPANY, "report_date": REPORT_DATE, "hide_budget": 1})[1]
		self.assertIn(("Net Profit", 300, 300), get_values(data, "mtd_actual", "ytd_actual"))

		data = execute_changes_in_equity({"company": COMPANY, "report_date": REPORT_DATE})[1]
		self.assertEqual({d.account_display: d for d in data}["Profit"].test_sfs_reserves, 300)


def clear_account_group_cache():
	frappe.local.cache.pop("account_group_docs", None)


def make_group(group_name, report_type, root_type, rows, group_level="Sub Group", variables=None):
	if frappe.db.exists("Account Group", group_name):
		return frappe.get_doc("Account Group", group_name)

	return frappe.get_doc({
		"doctype": "Account Group",
		"group_name": group_name,
		"company": COMPANY,
		"report_type": report_type,
		"root_type": root_type,
		"group_level": group_level,
		"rows": rows,
		"variables": variables or [],
	}).insert()


def account_row(account):
	return {"row_type": "Account", "account": account}


def group_row(account_group):
	return {"row_type": "Account Group", "account_group": account_group}


def post(debit_account, credit_account, amount, posting_date, cost_center=None):
	return make_journal_entry(debit_account, credit_account, amount, cost_center=cost_center, posting_date=posting_date, submit=True)


def october_fiscal_year(date, **kwargs):
	date = getdate(date)
	start_year = date.year if date.month >= 10 else date.year - 1
	return "Test SFS Fiscal Year", getdate(f"{start_year}-10-01"), getdate(f"{start_year + 1}-09-30")


def get_values(data, *fieldnames):
	return [(d.account_display, *[d.get(f"{f}_display") for f in fieldnames]) for d in data]
