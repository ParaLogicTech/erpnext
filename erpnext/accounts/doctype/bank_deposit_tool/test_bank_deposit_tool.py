# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry

COMPANY = "_Test Company"
UNDEPOSITED_ACCOUNT = "_Test Cash - _TC"
BANK_ACCOUNT = "_Test Bank - _TC"
INCOME_ACCOUNT = "Sales - _TC"
ADJUSTMENT_ACCOUNT = "Write Off - _TC"
COST_CENTER = "_Test Cost Center - _TC"


class TestBankDepositTool(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_bank_deposit_tool")
		self.addCleanup(frappe.db.rollback, save_point="before_test_bank_deposit_tool")

		self.payment_entry = make_receive_payment_entry(500)
		self.journal_entry = make_journal_entry(UNDEPOSITED_ACCOUNT, INCOME_ACCOUNT, 300, save=False)
		self.journal_entry.mode_of_payment = "Cash"
		self.journal_entry.insert()
		self.journal_entry.submit()

	def test_get_undeposited_entries(self):
		tool = make_deposit_tool()
		load_undeposited_entries(tool)

		rows = get_rows(tool, self.payment_entry.name, self.journal_entry.name)
		self.assertEqual(rows[self.payment_entry.name].voucher_type, "Payment Entry")
		self.assertEqual(rows[self.payment_entry.name].amount, 500)
		self.assertEqual(rows[self.payment_entry.name].party, "_Test Customer")
		self.assertEqual(rows[self.payment_entry.name].mode_of_payment, "Cash")
		self.assertEqual(rows[self.journal_entry.name].voucher_type, "Journal Entry")
		self.assertEqual(rows[self.journal_entry.name].amount, 300)
		self.assertTrue(rows[self.journal_entry.name].voucher_detail_dn)
		self.assertEqual(tool.company, COMPANY)
		self.assertEqual(tool.currency, "INR")

		tool = make_deposit_tool(limit=1)
		load_undeposited_entries(tool)
		self.assertEqual(len(tool.undeposited_entries), 1)

		for dates in ({"from_date": add_days(nowdate(), 1)}, {"to_date": add_days(nowdate(), -1)}):
			tool = make_deposit_tool(**dates)
			load_undeposited_entries(tool)
			self.assertFalse(get_rows(tool, self.payment_entry.name, self.journal_entry.name, allow_missing=True))

	def test_mode_of_payment_filter(self):
		# A Limit of 0 means no limit
		for limit in (1000, 0):
			tool = make_deposit_tool(mode_of_payment="Cash", limit=limit)
			load_undeposited_entries(tool)
			rows = get_rows(tool, self.payment_entry.name, self.journal_entry.name, allow_missing=True)
			self.assertEqual(set(rows), {self.payment_entry.name, self.journal_entry.name})

		tool = make_deposit_tool(mode_of_payment="Check")
		load_undeposited_entries(tool)
		self.assertFalse(get_rows(tool, self.payment_entry.name, self.journal_entry.name, allow_missing=True))

	def test_submit_deposit_entry(self):
		tool = make_deposit_tool(actual_deposit_amount=800)
		load_undeposited_entries(tool)
		rows = get_rows(tool, self.payment_entry.name, self.journal_entry.name)

		deposit_entry = tool.submit_deposit_entry([d.name for d in rows.values()])
		deposit_entry = frappe.get_doc("Journal Entry", deposit_entry)
		self.assertEqual(deposit_entry.voucher_type, "Deposit Entry")
		self.assertEqual(deposit_entry.cheque_no, "DEP-001")
		self.assertEqual(
			sorted((d.account, d.debit, d.credit, d.deposit_against) for d in deposit_entry.accounts),
			sorted([
				(BANK_ACCOUNT, 800, 0, None),
				(UNDEPOSITED_ACCOUNT, 0, 500, self.payment_entry.name),
				(UNDEPOSITED_ACCOUNT, 0, 300, self.journal_entry.name),
			]),
		)

		# Deposited entries are marked and no longer listed
		self.assertEqual(str(frappe.db.get_value("Payment Entry", self.payment_entry.name, "deposit_date")), nowdate())
		self.assertFalse(get_rows(tool, self.payment_entry.name, self.journal_entry.name, allow_missing=True))

		# Depositing again isn't allowed
		self.assertRaises(frappe.ValidationError, frappe.copy_doc(deposit_entry).insert)

		# Cancelling the deposit lists them again
		deposit_entry.cancel()
		self.assertIsNone(frappe.db.get_value("Payment Entry", self.payment_entry.name, "deposit_date"))
		load_undeposited_entries(tool)
		self.assertEqual(len(get_rows(tool, self.payment_entry.name, self.journal_entry.name)), 2)

	def test_deposit_with_adjustment(self):
		tool = make_deposit_tool(actual_deposit_amount=490)
		load_undeposited_entries(tool)
		row = get_rows(tool, self.payment_entry.name)[self.payment_entry.name]

		# The deposit must match the selected entries less adjustments
		self.assertRaises(frappe.ValidationError, tool.make_deposit_entry, [row.name])

		tool.append("adjustment_entries", {"account": ADJUSTMENT_ACCOUNT, "adjustment_amount": 10, "cost_center": COST_CENTER})
		je = tool.make_deposit_entry(frappe.as_json([row.name]))
		self.assertEqual(
			sorted((d.account, d.debit_in_account_currency, d.credit_in_account_currency) for d in je.accounts),
			sorted([(BANK_ACCOUNT, 490, 0), (UNDEPOSITED_ACCOUNT, 0, 500), (ADJUSTMENT_ACCOUNT, 10, 0)]),
		)

		# The draft has no exchange rates until it's saved, so its company currency totals are set then
		je.insert()
		self.assertEqual((je.total_debit, je.total_credit), (500, 500))

	def test_deposit_validations(self):
		def assert_invalid(tool, row_names=None):
			self.assertRaises(frappe.ValidationError, tool.make_deposit_entry, row_names or [])

		assert_invalid(make_deposit_tool(undeposited_account="Debtors - _TC"))
		assert_invalid(make_deposit_tool(deposit_date=add_days(nowdate(), 1)))
		assert_invalid(make_deposit_tool(deposit_to_account=UNDEPOSITED_ACCOUNT))
		assert_invalid(make_deposit_tool(deposit_to_account="_Test Bank USD - _TC"))
		assert_invalid(make_deposit_tool(deposit_to_account=INCOME_ACCOUNT))
		assert_invalid(make_deposit_tool(deposit_to_account=None))

		# Nothing selected
		assert_invalid(make_deposit_tool())

		# Payable adjustments need a supplier, others can't have one
		tool = make_deposit_tool()
		tool.append("adjustment_entries", {"account": "Creditors - _TC", "adjustment_amount": 10})
		assert_invalid(tool)
		tool = make_deposit_tool()
		tool.append("adjustment_entries", {"account": ADJUSTMENT_ACCOUNT, "adjustment_amount": 10, "supplier": "_Test Supplier"})
		assert_invalid(tool)

		# A row that isn't in the tool, a cancelled voucher, and a cheque dated after the deposit
		tool = make_deposit_tool(actual_deposit_amount=500)
		load_undeposited_entries(tool)
		row = get_rows(tool, self.payment_entry.name)[self.payment_entry.name]
		assert_invalid(tool, ["not-a-row"])

		row.reference_date = add_days(nowdate(), 1)
		assert_invalid(tool, [row.name])
		row.reference_date = nowdate()

		self.payment_entry.cancel()
		assert_invalid(tool, [row.name])


def make_receive_payment_entry(amount, mode_of_payment="Cash"):
	pe = frappe.new_doc("Payment Entry")
	pe.update({
		"payment_type": "Receive",
		"company": COMPANY,
		"posting_date": nowdate(),
		"mode_of_payment": mode_of_payment,
		"party_type": "Customer",
		"party": "_Test Customer",
		"paid_from": "Debtors - _TC",
		"paid_to": UNDEPOSITED_ACCOUNT,
		"paid_amount": amount,
		"received_amount": amount,
		"source_exchange_rate": 1,
		"target_exchange_rate": 1,
		"reference_no": "1",
		"reference_date": nowdate(),
	})
	pe.insert()
	pe.submit()
	return pe


def make_deposit_tool(**args):
	# Built from a dict with its name, as the Desk sends it, so that its rows have a parent
	return frappe.get_doc({
		"doctype": "Bank Deposit Tool",
		"name": "Bank Deposit Tool",
		"undeposited_account": UNDEPOSITED_ACCOUNT,
		"deposit_to_account": BANK_ACCOUNT,
		"deposit_date": nowdate(),
		"deposit_no": "DEP-001",
		"company": COMPANY,
		"undeposited_entries": [],
		"adjustment_entries": [],
		**args,
	})


def load_undeposited_entries(tool):
	tool.get_undeposited_entries()
	# The Desk names new rows before sending them back, and rows are selected by name
	for i, d in enumerate(tool.undeposited_entries):
		d.name = f"new-bank-deposit-undeposited-entry-{i + 1}"


def get_rows(tool, *voucher_nos, allow_missing=False):
	rows = {d.voucher_no: d for d in tool.undeposited_entries if d.voucher_no in voucher_nos}
	if not allow_missing:
		assert set(rows) == set(voucher_nos), f"Missing undeposited entries: {set(voucher_nos) - set(rows)}"
	return rows
