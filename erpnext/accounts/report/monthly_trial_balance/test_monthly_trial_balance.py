# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.report.monthly_trial_balance.monthly_trial_balance import execute
from erpnext.accounts.report.trial_balance.trial_balance import execute as execute_trial_balance

# No other GL Entries are this far ahead
test_dependencies = ["Project"]

YEAR = "_Test Fiscal Year 2033"
ASSET = "_Test MTB Asset - _TC"
INCOME = "_Test MTB Income - _TC"
OTHER_COST_CENTER = "_Test Cost Center 2 - _TC"


class TestMonthlyTrialBalance(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for account_name, parent_account in [("_Test MTB Asset", "Current Assets - _TC"), ("_Test MTB Income", "Direct Income - _TC")]:
			if not frappe.db.exists("Account", f"{account_name} - _TC"):
				frappe.get_doc({
					"doctype": "Account", "account_name": account_name, "parent_account": parent_account, "company": "_Test Company",
				}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_monthly_trial_balance")
		self.addCleanup(frappe.db.rollback, save_point="before_test_monthly_trial_balance")

		post(ASSET, INCOME, 500, "2032-12-15")
		post(ASSET, INCOME, 100, "2033-01-10")
		post(ASSET, INCOME, 200, "2033-02-20", cost_center=OTHER_COST_CENTER)
		post(INCOME, ASSET, 50, "2033-02-25", project="_Test Project")
		post(ASSET, INCOME, 1000, "2033-04-05")

	def test_monthly_movements(self):
		columns, data = run_report()
		self.assertEqual([c["fieldname"] for c in columns], [
			"account_number", "account_name", "opening_balance", "jan_2033", "feb_2033", "mar_2033", "closing_balance", "currency",
		])

		rows = get_rows(data)
		self.assertEqual(get_values(rows[ASSET]), (500, 300, 50, 100, 150, 0, 750))
		# Profit and loss before the fiscal year isn't brought forward
		self.assertEqual(get_values(rows[INCOME]), (0, 50, 300, -100, -150, 0, -250))
		self.assertEqual((rows[ASSET]["account_name"], rows[ASSET]["currency"], rows[ASSET]["has_value"]), ("_Test MTB Asset", "INR", True))

		# Group accounts only show in the tree
		self.assertNotIn("Current Assets - _TC", rows)
		total = data[-1]
		self.assertEqual(total["account_name"], "Total")
		accounts = [d for d in data if d.get("account")]
		for field in ("opening_balance", "jan_2033", "feb_2033", "closing_balance"):
			self.assertAlmostEqual(total[field], sum(d[field] for d in accounts), 2, field)

		# An opening entry in the period counts as opening, not as a movement
		jv = make_journal_entry(ASSET, "Capital Stock - _TC", 70, posting_date="2033-01-05", save=False)
		jv.is_opening = "Yes"
		jv.insert()
		jv.submit()
		self.assertEqual(get_values(get_rows(run_report()[1])[ASSET]), (570, 300, 50, 100, 150, 0, 820))

		rows = get_rows(run_report(show_unclosed_fy_pl_balances=1)[1])
		self.assertEqual(get_values(rows[INCOME])[0::6], (-500, -750))

	def test_tree(self):
		columns, data = run_report(show_tree=1)
		self.assertEqual(columns[0]["fieldname"], "account_display")
		rows = get_rows(data)
		# Group accounts show without values
		group = rows["Current Assets - _TC"]
		self.assertNotIn("closing_balance", group)
		self.assertEqual(rows[ASSET]["indent"], group["indent"] + 1)

	def test_dimensions(self):
		columns, data = run_report(dimension_fields=["cost_center"])
		self.assertIn(("cost_center", "Link", "Cost Center"), [(c["fieldname"], c["fieldtype"], c.get("options")) for c in columns])

		# Balance sheet entries have no cost center
		self.assertEqual([(d["cost_center"], get_values(d)) for d in data if d.get("account") == ASSET], [
			("", (500, 300, 50, 100, 150, 0, 750)),
		])
		self.assertEqual([(d["cost_center"], get_values(d)) for d in data if d.get("account") == INCOME], [
			("_Test Cost Center - _TC", (0, 50, 100, -100, 50, 0, -50)),
			(OTHER_COST_CENTER, (0, 0, 200, 0, -200, 0, -200)),
		])

		totals = {d["cost_center"]: d for d in data if d.get("account_name") == "Dimension Total"}
		self.assertEqual(totals[OTHER_COST_CENTER]["feb_2033"], -200)
		self.assertEqual(data[-1]["account_name"], "Total")

		self.assertRaises(frappe.ValidationError, run_report, dimension_fields=["_test_not_a_dimension"])

	def test_filters(self):
		for filters, expected in [
			({"cost_center": OTHER_COST_CENTER}, (0, 0, 200, 0, -200, 0, -200)),
			({"project": "_Test Project"}, (0, 50, 0, 0, 50, 0, 50)),
		]:
			self.assertEqual(get_values(get_rows(run_report(**filters)[1])[INCOME]), expected, filters)

		rows = get_rows(run_report(from_date="2033-02-01", to_date="2033-02-28")[1])
		self.assertEqual(get_values(rows[ASSET]), (600, 200, 50, 150, 750))

		# Dates outside the fiscal year are taken as its start and end
		columns = run_report(from_date="2032-12-01", to_date="2034-01-31")[0]
		self.assertEqual(len([c for c in columns if c["fieldname"].endswith("_2033")]), 12)

		self.assertRaises(frappe.ValidationError, run_report, fiscal_year=None)
		self.assertRaises(frappe.ValidationError, run_report, fiscal_year="_Test Not A Fiscal Year")
		self.assertRaises(frappe.ValidationError, run_report, from_date="2033-03-01", to_date="2033-02-01")

	def test_postprocess_hooks(self):
		# Each report calls its own hook
		for method, hook in [(run_report, "update_monthly_trial_balance_report"), (run_trial_balance, "update_trial_balance_report")]:
			with patch("frappe.utils.call_hook_method") as call_hook_method:
				columns, data = method()[:2]
			self.assertEqual([call.args for call in call_hook_method.call_args_list], [(hook,)])
			self.assertIs(call_hook_method.call_args.kwargs["data"], data)
			self.assertIs(call_hook_method.call_args.kwargs["columns"], columns)

	def test_no_accounts(self):
		company = frappe.get_doc({"doctype": "Company", "company_name": "_Test MTB Company", "abbr": "_MTB", "default_currency": "INR"})
		company.db_insert()
		self.assertEqual(run_report(company=company.name)[1], None)


def post(debit_account, credit_account, amount, posting_date, cost_center=None, project=None):
	make_journal_entry(debit_account, credit_account, amount, cost_center=cost_center, posting_date=posting_date, project=project, submit=True)


def run_report(**filters):
	return execute(frappe._dict({
		"company": "_Test Company", "fiscal_year": YEAR, "from_date": "2033-01-01", "to_date": "2033-03-31",
		"include_period_closing_entry": 1, **filters,
	}))


def run_trial_balance():
	return execute_trial_balance(frappe._dict({
		"company": "_Test Company", "fiscal_year": YEAR, "from_date": "2033-01-01", "to_date": "2033-03-31", "include_period_closing_entry": 1,
	}))


def get_rows(data):
	return {d["account"]: d for d in data if d.get("account")}


def get_values(row):
	periods = [k for k in row if k.endswith("_2033")]
	return tuple(row[k] for k in ["opening_balance", "debit", "credit", *periods, "closing_balance"])
