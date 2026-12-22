# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

from itertools import pairwise

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import formatdate, getdate

from erpnext.accounts.dashboard_chart_source.account_balance_timeline.account_balance_timeline import (
	AccountBalanceTimeline,
	get,
	get_dates_from_timegrain,
)
from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.tests.utils import get_user_without_roles

# No other GL Entries are this far ahead
ASSET = "_Test ABT Asset - _TC"
INCOME = "_Test ABT Income - _TC"
EXPENSE = "_Test ABT Expense - _TC"


class TestAccountBalanceTimeline(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for account_name, parent_account in [
			("_Test ABT Asset", "Current Assets - _TC"),
			("_Test ABT Income", "Direct Income - _TC"),
			("_Test ABT Expense", "Indirect Expenses - _TC"),
		]:
			if not frappe.db.exists("Account", f"{account_name} - _TC"):
				frappe.get_doc({
					"doctype": "Account", "account_name": account_name, "parent_account": parent_account, "company": "_Test Company",
				}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_account_balance_timeline")
		self.addCleanup(frappe.db.rollback, save_point="before_test_account_balance_timeline")

		post(ASSET, INCOME, 500, "2032-12-15")
		post(ASSET, INCOME, 100, "2033-01-10")
		post(EXPENSE, ASSET, 30, "2033-02-10")
		post(ASSET, INCOME, 200, "2033-02-20")
		post(INCOME, ASSET, 50, "2033-03-05")
		post(ASSET, INCOME, 1000, "2033-04-05")

	def test_account(self):
		result = run_chart(account=ASSET)
		self.assertEqual(result["labels"], ["January 2033", "February 2033", "March 2033"])
		self.assertEqual((result["fieldtype"], result["options"]), ("Currency", "INR"))
		self.assertEqual(result["datasets"], [{"name": ASSET, "values": [100, 170, -50]}])

		# Balances carried from before the period
		self.assertEqual(run_chart(account=ASSET, accumulated_values=1)["datasets"][0]["values"], [600, 770, 720])
		# Credit balances show as positive
		self.assertEqual(run_chart(account=INCOME)["datasets"][0]["values"], [100, 200, -50])
		# A group account with its children
		self.assertEqual(run_chart(account="Current Assets - _TC", company="_Test Company")["datasets"][0]["values"], [100, 170, -50])

	def test_grouping(self):
		datasets = run_chart(company="_Test Company", group_by="Root Type", add_pnl_dataset=1)["datasets"]
		self.assertEqual(datasets, [
			{"name": "Asset", "values": [100, 170, -50]},
			{"name": "Income", "values": [100, 200, -50]},
			{"name": "Expense", "values": [0, 30, 0]},
			{"name": "Profit/Loss", "values": [100, 170, -50]},
		])

		datasets = run_chart(root_type="Income, Expense, ", group_by="Account")["datasets"]
		self.assertCountEqual(datasets, [
			{"name": INCOME, "values": [100, 200, -50]},
			{"name": EXPENSE, "values": [0, 30, 0]},
		])

	def test_dataset_names(self):
		for filters, name in [
			({"account_type": "Bank", "company": "_Test Company 1"}, "Bank Accounts Balance"),
			({"root_type": "Income"}, "Income Accounts Balance"),
			({"root_type": "Income, Expense"}, "_Test ABT Chart"),
		]:
			self.assertEqual(run_chart(**filters)["datasets"][0]["name"], name, filters)

	def test_dates(self):
		self.assertEqual(get_dates_from_timegrain("2033-01-01", "2033-01-03", "Daily"), [getdate(f"2033-01-0{d}") for d in (1, 2, 3)])
		weeks = get_dates_from_timegrain("2033-01-01", "2033-01-31", "Weekly")
		self.assertEqual({(b - a).days for a, b in pairwise(weeks)}, {7})
		self.assertGreaterEqual(weeks[-1], getdate("2033-01-31"))
		self.assertEqual(get_dates_from_timegrain("2033-01-01", "2033-12-31", "Quarterly")[-1], getdate("2033-12-31"))
		self.assertEqual(get_dates_from_timegrain("2033-01-01", "2034-12-31", "Yearly"), [getdate("2033-12-31"), getdate("2034-12-31")])

		result = run_chart(account=ASSET, time_interval="Quarterly", from_date="2033-01-01", to_date="2033-06-30")
		self.assertEqual(result["labels"], [formatdate("2033-03-31"), formatdate("2033-06-30")])
		self.assertEqual(result["datasets"][0]["values"], [220, 1000])

		# Dates from the chart's range, or else back from today
		chart = make_chart(account=ASSET, timespan="Select Date Range", from_date="2033-02-01", to_date="2033-02-28")
		self.assertEqual(AccountBalanceTimeline(None, chart, None, None).run()["datasets"][0]["values"], [170])
		timeline = AccountBalanceTimeline(None, make_chart(account=ASSET, timespan="Last Year"), None, None)
		timeline.validate_filters()
		self.assertEqual((timeline.to_date, timeline.from_date), (getdate(), getdate(frappe.utils.add_to_date(getdate(), years=-1))))

	def test_validations_and_cache(self):
		self.assertRaises(frappe.ValidationError, run_chart, account="_Test ABT No Account - _TC")
		self.assertRaises(frappe.ValidationError, run_chart)

		# Without the cache, through the whitelisted method
		chart = make_chart(account=ASSET, timespan="Select Date Range", from_date="2033-01-01", to_date="2033-01-31")
		self.assertEqual(get(chart=chart, no_cache=1)["datasets"][0]["values"], [100])

	def test_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get, chart=make_chart(account=ASSET), no_cache=1)


def post(debit_account, credit_account, amount, posting_date):
	make_journal_entry(debit_account, credit_account, amount, posting_date=posting_date, submit=True)


def make_chart(timespan="Select Date Range", time_interval="Monthly", from_date=None, to_date=None, **filters):
	return frappe.as_json({
		"chart_name": "_Test ABT Chart", "timespan": timespan, "time_interval": time_interval,
		"from_date": from_date, "to_date": to_date, "filters_json": frappe.as_json(filters),
	})


def run_chart(from_date="2033-01-01", to_date="2033-03-31", time_interval="Monthly", **filters):
	return AccountBalanceTimeline(None, make_chart(time_interval=time_interval, **filters), from_date, to_date).run()
