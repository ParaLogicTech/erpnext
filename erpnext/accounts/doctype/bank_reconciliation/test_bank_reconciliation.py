# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, nowdate

from erpnext.accounts.doctype.bank_reconciliation.bank_reconciliation import (
	get_last_clearance_date,
	get_last_clearance_date_for_form,
	get_opening_balance,
	get_opening_balance_for_form,
)
from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
from erpnext.tests.utils import get_user_without_roles

COMPANY = "_Test Company"
BANK_GL_ACCOUNT = "_Test Bank - _TC"
INCOME_ACCOUNT = "Sales - _TC"


class TestBankReconciliation(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_bank_reconciliation")
		self.addCleanup(frappe.db.rollback, save_point="before_test_bank_reconciliation")

		self.bank_account = make_bank_account(BANK_GL_ACCOUNT)
		self.payment_entry = make_receive_payment_entry(BANK_GL_ACCOUNT, 500)
		self.journal_entry = make_journal_entry(BANK_GL_ACCOUNT, INCOME_ACCOUNT, 300, submit=True)

	def test_update_clearance(self):
		tool = make_reconciliation_tool(self.bank_account)
		tool.set_payment_entries()
		self.assertEqual(tool.account, BANK_GL_ACCOUNT)
		self.assertEqual(tool.company, COMPANY)

		rows = get_rows(tool, self.payment_entry.name, self.journal_entry.name)
		self.assertEqual(rows[self.payment_entry.name].amount, 500)
		self.assertEqual(rows[self.payment_entry.name].party_name, "_Test Customer")
		self.assertEqual(rows[self.journal_entry.name].amount, 300)
		cleared_before = tool.cleared_incoming_hidden

		for d in rows.values():
			d.clearance_date = nowdate()
		# The voucher comments are translated before the date is put in
		with patch("erpnext.accounts.doctype.bank_reconciliation.bank_reconciliation._", side_effect=lambda message, *args, **kwargs: message) as translate:
			tool.update_clearance()
		translate.assert_any_call("Set Clearance Date to {0}")

		self.assertEqual(getdate(frappe.db.get_value("Payment Entry", self.payment_entry.name, "clearance_date")), getdate())
		self.assertTrue(frappe.db.exists("Comment", {
			"reference_doctype": "Payment Entry",
			"reference_name": self.payment_entry.name,
			"content": ("like", "Set Clearance Date to %"),
		}))
		self.assertEqual(
			getdate(frappe.db.get_value("Journal Entry Account", rows[self.journal_entry.name].voucher_detail_dn, "clearance_date")),
			getdate(),
		)

		# Cleared entries leave the list and count in the summary
		self.assertFalse(get_rows(tool, self.payment_entry.name, self.journal_entry.name, allow_missing=True))
		self.assertEqual(tool.cleared_incoming_hidden - cleared_before, 800)
		self.assertEqual(get_last_clearance_date(self.bank_account), getdate())

		# With Allow Corrections they're listed again and can be uncleared
		tool.allow_corrections = 1
		tool.set_payment_entries()
		rows = get_rows(tool, self.payment_entry.name, self.journal_entry.name)
		rows[self.payment_entry.name].clearance_date = None
		tool.update_clearance()
		self.assertIsNone(frappe.db.get_value("Payment Entry", self.payment_entry.name, "clearance_date"))

	def test_clearance_validations(self):
		tool = make_reconciliation_tool(self.bank_account)
		self.assertRaises(frappe.ValidationError, tool.update_clearance)

		tool.set_payment_entries()
		row = get_rows(tool, self.payment_entry.name)[self.payment_entry.name]

		def assert_invalid(clearance_date):
			row.clearance_date = clearance_date
			self.assertRaises(frappe.ValidationError, tool.update_clearance)

		assert_invalid(add_days(nowdate(), 1))

		# Outside the dates of the reconciliation
		tool.to_date = add_days(nowdate(), -1)
		assert_invalid(nowdate())
		tool.to_date = nowdate()
		tool.from_date = nowdate()
		assert_invalid(add_days(nowdate(), -1))
		tool.from_date = add_days(nowdate(), -1)

		# Before the cheque date
		row.cheque_date = nowdate()
		assert_invalid(add_days(nowdate(), -1))

		# Already cleared on another date
		row.clearance_date = nowdate()
		tool.update_clearance()
		tool.allow_corrections = 1
		tool.set_payment_entries()
		tool.allow_corrections = 0
		row = get_rows(tool, self.payment_entry.name)[self.payment_entry.name]
		assert_invalid(add_days(nowdate(), -1))

		# Cancelled voucher
		self.journal_entry.cancel()
		tool = make_reconciliation_tool(self.bank_account)
		tool.append("payment_entries", {"voucher_type": "Journal Entry", "voucher_no": self.journal_entry.name, "amount": 300})
		self.assertRaises(frappe.ValidationError, tool.update_clearance)

		# Bank Account that isn't the company's
		frappe.db.set_value("Bank Account", self.bank_account, "is_company_account", 0)
		self.assertRaises(frappe.ValidationError, make_reconciliation_tool(self.bank_account).set_payment_entries)

	def test_clearance_through_suspense_account(self):
		suspense_account = make_suspense_account()
		bank_account = make_bank_account(BANK_GL_ACCOUNT, suspense_account=suspense_account, account_name="_Test Suspense Bank")
		two_days_ago = add_days(nowdate(), -2)
		yesterday = add_days(nowdate(), -1)
		payment_entry = make_receive_payment_entry(suspense_account, 400, posting_date=two_days_ago)

		tool = make_reconciliation_tool(bank_account, from_date=two_days_ago)
		tool.set_payment_entries()
		row = get_rows(tool, payment_entry.name)[payment_entry.name]
		row.clearance_date = yesterday
		tool.update_clearance()

		# A Bank Clearance Entry moves the amount from the suspense account to the bank account
		clearance_entry = get_clearance_entry(payment_entry.name)
		self.assertEqual(
			sorted((d.account, d.debit, d.credit, d.is_reversal) for d in clearance_entry.accounts),
			sorted([(BANK_GL_ACCOUNT, 400, 0, 0), (suspense_account, 0, 400, 0)]),
		)

		# Correcting the clearance date reverses it and clears again
		tool.allow_corrections = 1
		tool.set_payment_entries()
		row = get_rows(tool, payment_entry.name)[payment_entry.name]
		row.clearance_date = nowdate()
		tool.update_clearance()

		entries = frappe.get_all("Journal Entry Account", filters={
			"clear_against": payment_entry.name,
			"account": BANK_GL_ACCOUNT,
			"docstatus": 1,
		}, fields=["debit", "credit", "is_reversal", "clearance_date"], order_by="creation")
		self.assertEqual(
			[(d.debit, d.credit, d.is_reversal, str(d.clearance_date)) for d in entries],
			[(400, 0, 0, yesterday), (0, 400, 1, yesterday), (400, 0, 0, nowdate())],
		)

	def test_opening_balance_from_cleared_entries(self):
		paid_invoice = make_purchase_invoice(is_paid=1, cash_bank_account=BANK_GL_ACCOUNT, rate=100, qty=1, do_not_save=True)
		paid_invoice.mode_of_payment = "Cash"
		paid_invoice.paid_amount = 100
		paid_invoice.insert()
		paid_invoice.submit()

		tomorrow = add_days(nowdate(), 1)
		opening_before = get_opening_balance(self.bank_account, tomorrow)

		tool = make_reconciliation_tool(self.bank_account)
		tool.set_payment_entries()
		rows = get_rows(tool, self.payment_entry.name, self.journal_entry.name, paid_invoice.name)
		self.assertEqual(rows[paid_invoice.name].amount, -100)
		for d in rows.values():
			d.clearance_date = nowdate()
		tool.update_clearance()

		# Without a suspense account, the opening balance is the sum of cleared entries: in 500 + 300, out 100
		self.assertEqual(get_opening_balance(self.bank_account, tomorrow) - opening_before, 700)
		self.assertEqual(get_opening_balance(None, tomorrow), 0)

	def test_update_clearance_permission(self):
		bank_reconciliation = frappe.get_doc("Bank Reconciliation")
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, bank_reconciliation.update_clearance)

	def test_bank_account_permission(self):
		tool = make_reconciliation_tool(self.bank_account)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, tool.set_payment_entries)
		self.assertRaises(frappe.PermissionError, get_opening_balance_for_form, self.bank_account, nowdate())
		self.assertRaises(frappe.PermissionError, get_last_clearance_date_for_form, self.bank_account)


def make_bank_account(gl_account, suspense_account=None, account_name="_Test Reconciliation Bank"):
	if not frappe.db.exists("Bank", "_Test Reconciliation Bank"):
		frappe.get_doc({"doctype": "Bank", "bank_name": "_Test Reconciliation Bank"}).insert()

	return frappe.get_doc({
		"doctype": "Bank Account",
		"account_name": account_name,
		"bank": "_Test Reconciliation Bank",
		"account": gl_account,
		"suspense_account": suspense_account,
		"is_company_account": 1,
		"company": COMPANY,
	}).insert().name


def make_suspense_account():
	return frappe.get_doc({
		"doctype": "Account",
		"account_name": "_Test Bank Suspense",
		"parent_account": "Bank Accounts - _TC",
		"account_type": "Bank",
		"company": COMPANY,
	}).insert().name


def make_receive_payment_entry(paid_to, amount, posting_date=None):
	posting_date = posting_date or nowdate()
	pe = frappe.new_doc("Payment Entry")
	pe.update({
		"payment_type": "Receive",
		"company": COMPANY,
		"posting_date": posting_date,
		"party_type": "Customer",
		"party": "_Test Customer",
		"paid_from": "Debtors - _TC",
		"paid_to": paid_to,
		"paid_amount": amount,
		"received_amount": amount,
		"source_exchange_rate": 1,
		"target_exchange_rate": 1,
		"reference_no": "1",
		"reference_date": posting_date,
	})
	pe.insert()
	pe.submit()
	return pe


def make_reconciliation_tool(bank_account, **args):
	# Built from a dict with its name, as the Desk sends it, so that its rows have a parent
	return frappe.get_doc({
		"doctype": "Bank Reconciliation",
		"name": "Bank Reconciliation",
		"bank_account": bank_account,
		"company": COMPANY,
		"from_date": add_days(nowdate(), -1),
		"to_date": nowdate(),
		"payment_entries": [],
		**args,
	})


def get_rows(tool, *voucher_nos, allow_missing=False):
	rows = {d.voucher_no: d for d in tool.payment_entries if d.voucher_no in voucher_nos}
	if not allow_missing:
		assert set(rows) == set(voucher_nos), f"Missing entries: {set(voucher_nos) - set(rows)}"
	return rows


def get_clearance_entry(voucher_no):
	name = frappe.db.get_value("Journal Entry Account", {"clear_against": voucher_no, "docstatus": 1}, "parent")
	return frappe.get_doc("Journal Entry", name)
