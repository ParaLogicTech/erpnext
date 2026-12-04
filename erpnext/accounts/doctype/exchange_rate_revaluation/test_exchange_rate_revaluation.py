# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, nowdate

import erpnext
from erpnext.accounts.doctype.exchange_rate_revaluation.exchange_rate_revaluation import get_account_details
from erpnext.accounts.utils import get_balance_on


class TestExchangeRateRevaluation(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = erpnext.get_default_company()
		cls.company_currency = erpnext.get_company_currency(cls.company)
		# The default company differs between test runs, so the accounts are made here
		cls.currency = "EUR" if cls.company_currency != "EUR" else "USD"

		cls.receivable = make_account("_Test Revaluation Receivable", cls.company, "Asset", "Receivable", cls.currency)
		cls.payable = make_account("_Test Revaluation Payable", cls.company, "Liability", "Payable", cls.currency)
		cls.bank = make_account("_Test Revaluation Bank", cls.company, "Asset", "Bank", cls.currency)
		cls.cash = make_account("_Test Revaluation Cash", cls.company, "Asset", "Cash", cls.company_currency)
		cls.gain_loss_account = make_account("_Test Unrealized Gain Loss", cls.company, "Expense", "", cls.company_currency)
		cls.customer = make_party("Customer", "_Test Revaluation Customer")
		cls.supplier = make_party("Supplier", "_Test Revaluation Supplier")

	def setUp(self):
		frappe.db.savepoint("before_test_revaluation")
		self.addCleanup(frappe.db.rollback, save_point="before_test_revaluation")
		self.addCleanup(frappe.clear_document_cache, "Company", self.company)
		frappe.db.set_value("Company", self.company, "unrealized_exchange_gain_loss_account", self.gain_loss_account)

	def test_accounts_data(self):
		self.make_entry(self.receivable, 100, 1.1, "Customer", self.customer)
		self.make_entry(self.payable, -50, 1.1, "Supplier", self.supplier)
		# Already at the new rate, so there's nothing to revalue
		self.make_entry(self.bank, 200, 1.2)
		set_exchange_rate(self.currency, self.company_currency, 1.2, nowdate())

		revaluation = self.new_revaluation(nowdate())
		rows = {d["account"]: d for d in revaluation.get_accounts_data() if d["account"] in self.own_accounts}
		self.assertEqual(set(rows), {self.receivable, self.payable})

		self.assertEqual(get_row_values(rows[self.receivable]), ("Customer", self.customer, 100, 110, 1.1, 1.2, 120))
		self.assertEqual(get_row_values(rows[self.payable]), ("Supplier", self.supplier, -50, -55, 1.1, 1.2, -60))

		revaluation.company = None
		self.assertRaisesRegex(frappe.ValidationError, "Please select Company and Posting Date", revaluation.get_accounts_data)

	def test_balances_up_to_posting_date(self):
		posting_date = add_days(nowdate(), -5)
		self.make_entry(self.receivable, 100, 1.1, "Customer", self.customer, posting_date=add_days(nowdate(), -10))
		self.make_entry(self.receivable, 300, 1.15, "Customer", self.customer, posting_date=add_days(nowdate(), -2))
		set_exchange_rate(self.currency, self.company_currency, 1.2, posting_date)

		revaluation = self.new_revaluation(posting_date)
		row = next(d for d in revaluation.get_accounts_data() if d["account"] == self.receivable)
		self.assertEqual((row["balance_in_account_currency"], row["balance_in_base_currency"]), (100, 110))

		details = get_account_details(self.receivable, self.company, posting_date, "Customer", self.customer)
		self.assertEqual((details["balance_in_account_currency"], details["balance_in_base_currency"]), (100, 110))

	def test_journal_entry(self):
		self.make_entry(self.receivable, 100, 1.1, "Customer", self.customer)
		self.make_entry(self.payable, -50, 1.1, "Supplier", self.supplier)
		set_exchange_rate(self.currency, self.company_currency, 1.2, nowdate())

		revaluation = self.new_revaluation(nowdate())
		revaluation.set("accounts", [d for d in revaluation.get_accounts_data() if d["account"] in self.own_accounts])
		revaluation.insert()
		self.assertEqual(sorted((d.account, d.gain_loss) for d in revaluation.accounts), sorted([
			(self.receivable, 10), (self.payable, -5),
		]))
		self.assertEqual(revaluation.total_gain_loss, 5)
		revaluation.submit()

		journal_entry = frappe.get_doc(revaluation.make_jv_entry())
		self.assertEqual(journal_entry.voucher_type, "Exchange Rate Revaluation")
		self.assertEqual(sorted(
			(d.account, d.party, d.debit_in_account_currency, d.credit_in_account_currency, d.exchange_rate)
			for d in journal_entry.accounts
		), sorted([
			# Each balance is reversed at the old rate and booked again at the new one
			(self.receivable, self.customer, 100, 0, 1.2),
			(self.receivable, self.customer, 0, 100, 1.1),
			(self.payable, self.supplier, 0, 50, 1.2),
			(self.payable, self.supplier, 50, 0, 1.1),
			(self.gain_loss_account, None, 0, 5, 1),
		]))
		self.assertTrue(all(d.reference_name == revaluation.name for d in journal_entry.accounts))

		# The entry is returned unsaved for the user to finish, and the gain or loss row needs a cost center
		journal_entry.cost_center = frappe.get_cached_value("Company", self.company, "cost_center")
		journal_entry.submit()
		self.assertEqual(get_balance_on(self.receivable, party_type="Customer", party=self.customer, in_account_currency=False), 120)
		self.assertEqual(get_balance_on(self.payable, party_type="Supplier", party=self.supplier, in_account_currency=False), -60)

		frappe.db.set_value("Company", self.company, "unrealized_exchange_gain_loss_account", None)
		frappe.clear_document_cache("Company", self.company)
		self.assertRaisesRegex(frappe.ValidationError, "Please set Unrealized Exchange Gain/Loss Account", revaluation.make_jv_entry)

	def test_balance_left_only_in_base_currency(self):
		# Invoiced at one rate and paid at another, which leaves nothing in the account's currency
		self.make_entry(self.receivable, 100, 1.1, "Customer", self.customer)
		self.make_entry(self.receivable, -100, 1.2, "Customer", self.customer)
		set_exchange_rate(self.currency, self.company_currency, 1.2, nowdate())

		revaluation = self.new_revaluation(nowdate())
		revaluation.set("accounts", [d for d in revaluation.get_accounts_data() if d["account"] == self.receivable])
		revaluation.insert()
		self.assertEqual(
			[(d.balance_in_account_currency, d.balance_in_base_currency, d.gain_loss) for d in revaluation.accounts],
			[(0, -10, 10)],
		)
		revaluation.submit()

		journal_entry = frappe.get_doc(revaluation.make_jv_entry())
		journal_entry.cost_center = frappe.get_cached_value("Company", self.company, "cost_center")
		journal_entry.submit()
		self.assertEqual(sorted(
			(d.account, d.debit_in_account_currency, d.credit_in_account_currency, d.debit, d.credit)
			for d in journal_entry.accounts
		), sorted([
			(self.receivable, 0, 0, 10, 0),
			(self.gain_loss_account, 0, 10, 0, 10),
		]))
		self.assertEqual(get_balance_on(self.receivable, party_type="Customer", party=self.customer, in_account_currency=False), 0)

	def test_no_gain_or_loss(self):
		self.make_entry(self.receivable, 100, 1.2, "Customer", self.customer)
		set_exchange_rate(self.currency, self.company_currency, 1.2, nowdate())

		revaluation = self.new_revaluation(nowdate())
		revaluation.append("accounts", get_account_details(self.receivable, self.company, nowdate(), "Customer", self.customer)
			| {"account": self.receivable, "party_type": "Customer", "party": self.customer})
		revaluation.insert()
		self.assertEqual(revaluation.total_gain_loss, 0)
		self.assertIsNone(revaluation.make_jv_entry())

	def test_account_details(self):
		self.make_entry(self.receivable, 100, 1.1, "Customer", self.customer)
		set_exchange_rate(self.currency, self.company_currency, 1.2, nowdate())

		self.assertRaisesRegex(frappe.ValidationError, "Party Type and Party is mandatory for Receivable account",
			get_account_details, self.receivable, self.company, nowdate())

		details = get_account_details(self.receivable, self.company, nowdate(), "Customer", self.customer)
		self.assertEqual(details, {
			"account_currency": self.currency,
			"balance_in_base_currency": 110,
			"balance_in_account_currency": 100,
			"current_exchange_rate": 1.1,
			"new_exchange_rate": 1.2,
			"new_balance_in_base_currency": 120,
		})

		self.assertEqual(get_account_details(self.bank, self.company, nowdate()), {})

	@property
	def own_accounts(self):
		return (self.receivable, self.payable, self.bank, self.cash)

	def new_revaluation(self, posting_date):
		return frappe.get_doc({
			"doctype": "Exchange Rate Revaluation",
			"company": self.company,
			"posting_date": posting_date,
		})

	def make_entry(self, account, amount, exchange_rate, party_type=None, party=None, posting_date=None):
		"""Moves amount (in the account's currency) between account and cash, at exchange_rate"""
		base_amount = flt(abs(amount) * exchange_rate, 2)
		side, other_side = ("debit", "credit") if amount > 0 else ("credit", "debit")

		journal_entry = frappe.get_doc({
			"doctype": "Journal Entry",
			"company": self.company,
			"posting_date": posting_date or nowdate(),
			"multi_currency": 1,
			"accounts": [
				{
					"account": account,
					"party_type": party_type,
					"party": party,
					"exchange_rate": exchange_rate,
					f"{side}_in_account_currency": abs(amount),
				},
				{
					"account": self.cash,
					"exchange_rate": 1,
					f"{other_side}_in_account_currency": base_amount,
				},
			],
		})
		journal_entry.submit()

		return journal_entry


def get_row_values(row):
	return tuple(
		flt(row[k], 4) if isinstance(row[k], float) else row[k]
		for k in (
			"party_type",
			"party",
			"balance_in_account_currency",
			"balance_in_base_currency",
			"current_exchange_rate",
			"new_exchange_rate",
			"new_balance_in_base_currency",
		)
	)


def make_account(account_name, company, root_type, account_type, currency):
	account = frappe.db.get_value("Account", {"company": company, "account_name": account_name})
	if account:
		return account

	return frappe.get_doc({
		"doctype": "Account",
		"account_name": account_name,
		"company": company,
		"parent_account": frappe.db.get_value("Account", {
			"company": company,
			"root_type": root_type,
			"is_group": 1,
			"parent_account": ("is", "set"),
		}),
		"account_type": account_type,
		"account_currency": currency,
	}).insert().name


def make_party(party_type, name):
	if frappe.db.exists(party_type, name):
		return name

	group_field, group_doctype = {
		"Customer": ("customer_group", "Customer Group"),
		"Supplier": ("supplier_group", "Supplier Group"),
	}[party_type]

	party = frappe.get_doc({
		"doctype": party_type,
		f"{frappe.scrub(party_type)}_name": name,
		group_field: frappe.db.get_value(group_doctype, {"is_group": 0}),
	})
	if party_type == "Customer":
		party.territory = frappe.db.get_value("Territory", {"is_group": 0})

	return party.insert().name


def set_exchange_rate(from_currency, to_currency, exchange_rate, date):
	frappe.db.delete("Currency Exchange", {"from_currency": from_currency, "to_currency": to_currency, "date": date})
	frappe.get_doc({
		"doctype": "Currency Exchange",
		"from_currency": from_currency,
		"to_currency": to_currency,
		"exchange_rate": exchange_rate,
		"date": date,
		"for_buying": 1,
		"for_selling": 1,
	}).insert()
