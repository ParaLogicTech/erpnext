# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from erpnext.accounts.report.customer_ledger_summary.customer_ledger_summary import execute
from erpnext.accounts.report.customer_payment_ageing.test_customer_payment_ageing import (
	BRANCH,
	COST_OF_GOODS,
	DISCOUNT,
	OTHER_BRANCH,
	RESERVES,
	SALES,
	VAT,
	WRITE_OFF,
	make_invoice,
	make_journal_entry,
	make_payment,
	party_row,
)
from erpnext.accounts.report.supplier_ledger_summary.supplier_ledger_summary import execute as execute_supplier
from erpnext.tests.utils import apply_branch_user_permissions, make_branch_dimension, make_restricted_user

CUSTOMER = "_Test Ledger Summary Customer"
OTHER_CUSTOMER = "_Test Ledger Summary Customer 2"
FROM_DATE = "2026-11-01"
TO_DATE = "2026-11-20"


class TestCustomerLedgerSummary(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_branch_dimension(cls, (BRANCH, OTHER_BRANCH))
		for customer in (CUSTOMER, OTHER_CUSTOMER):
			if not frappe.db.exists("Customer", customer):
				frappe.get_doc({
					"doctype": "Customer", "customer_name": customer, "customer_group": "_Test Customer Group",
					"territory": "_Test Territory",
				}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_ledger_summary")
		self.addCleanup(frappe.db.rollback, save_point="before_test_ledger_summary")

	def test_deductions(self):
		# Before the period: opening, its deduction isn't the period's
		si = make_invoice(500, "2026-10-15", customer=CUSTOMER)
		make_payment(si, 480, "2026-10-20", deduction=20)

		si = make_invoice(1000, "2026-11-01", customer=CUSTOMER)
		make_payment(si, 950, "2026-11-05", deductions=[(WRITE_OFF, 30), (VAT, 20)])

		# A journal entry's adjustments are split by party, not by the invoices it's against
		si = make_invoice(1000, "2026-11-02", customer=CUSTOMER)
		make_journal_entry("2026-11-06", [
			party_row(si, credit=1000), {"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "debit": 200},
			{"account": "_Test Bank - _TC", "debit": 760}, {"account": WRITE_OFF, "debit": 40},
		])

		# Without adjustment accounts
		si = make_invoice(300, "2026-11-02", customer=CUSTOMER)
		make_journal_entry("2026-11-07", [
			party_row(si, credit=300), {"account": "_Test Bank - _TC", "debit": 250}, {"account": RESERVES, "debit": 50},
		])

		# After the period
		si = make_invoice(200, "2026-11-02", customer=CUSTOMER)
		make_payment(si, 190, "2026-11-25", deduction=10)

		columns, data = run_report(show_deduction_details=1)
		self.assertEqual(get_values(data), [
			# opening, invoiced, paid, deductions, closing, deductions by account
			(CUSTOMER, 0, 2700, 2210, 90, 400, {WRITE_OFF: 70, VAT: 20}),
		])
		self.assertEqual([c["label"] for c in columns if c.get("is_adjustment")], [VAT, WRITE_OFF])
		self.assertFalse([c for c in run_report()[0] if c.get("is_adjustment")])

	def test_sale_by_journal_entry(self):
		# A sale and its purchase booked in one entry are no payment: no deductions for the customer or the supplier
		make_journal_entry("2026-11-05", [
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "debit": 1000},
			{"account": "Creditors - _TC", "party_type": "Supplier", "party": "_Test Supplier", "credit": 800},
			{"account": SALES, "credit": 1000}, {"account": COST_OF_GOODS, "debit": 800},
		])
		self.assertEqual(get_values(run_report()[1]), [(CUSTOMER, 0, 1000, 0, 0, 1000, {})])

		data = execute_supplier({"company": "_Test Company", "from_date": FROM_DATE, "to_date": TO_DATE, "party": "_Test Supplier"})[1]
		self.assertEqual([(d.invoiced_amount, d.total_deductions) for d in data], [(800, 0)])

	def test_customer_and_supplier_of_the_same_name(self):
		if not frappe.db.exists("Supplier", CUSTOMER):
			frappe.get_doc({"doctype": "Supplier", "supplier_name": CUSTOMER, "supplier_group": "_Test Supplier Group"}).insert()

		# Received from the party as a customer and as a supplier, with bank charges: the customer takes its share only
		make_journal_entry("2026-11-05", [
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "credit": 1000},
			{"account": "Creditors - _TC", "party_type": "Supplier", "party": CUSTOMER, "credit": 500},
			{"account": "_Test Bank - _TC", "debit": 1350}, {"account": WRITE_OFF, "debit": 150},
		])
		self.assertEqual(get_values(run_report()[1]), [(CUSTOMER, 0, 0, 900, 100, -1000, {WRITE_OFF: 100})])

	def test_several_parties(self):
		si = make_invoice(600, "2026-11-01", customer=CUSTOMER)
		other = make_invoice(400, "2026-11-01", customer=OTHER_CUSTOMER)
		make_journal_entry("2026-11-05", [
			party_row(si, credit=600), party_row(other, credit=400),
			{"account": "_Test Bank - _TC", "debit": 950}, {"account": WRITE_OFF, "debit": 50},
		])

		# Several parties, adjustment accounts and other accounts, like a payroll entry: skipped
		si = make_invoice(100, "2026-11-01", customer=CUSTOMER)
		other = make_invoice(100, "2026-11-01", customer=OTHER_CUSTOMER)
		make_journal_entry("2026-11-06", [
			party_row(si, credit=100), party_row(other, credit=100), {"account": "_Test Bank - _TC", "debit": 140},
			{"account": WRITE_OFF, "debit": 30}, {"account": DISCOUNT, "debit": 20}, {"account": RESERVES, "debit": 10},
		])

		self.assertEqual(get_values(run_report()[1]), [(CUSTOMER, 0, 700, 670, 30, 0, {WRITE_OFF: 30})])
		self.assertCountEqual(get_values(run_report(party=None)[1], (CUSTOMER, OTHER_CUSTOMER)), [
			(CUSTOMER, 0, 700, 670, 30, 0, {WRITE_OFF: 30}),
			(OTHER_CUSTOMER, 0, 500, 480, 20, 0, {WRITE_OFF: 20}),
		])

	def test_cost_center(self):
		frappe.db.set_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account", 1)
		self.addCleanup(frappe.clear_document_cache, "Accounts Settings", "Accounts Settings")
		si = make_invoice(1000, "2026-11-01", customer=CUSTOMER, cost_center="_Test Cost Center - _TC")
		make_payment(si, 950, "2026-11-05", deduction=50)
		other = make_invoice(500, "2026-11-01", customer=CUSTOMER, cost_center="_Test Cost Center 2 - _TC")
		make_payment(other, 480, "2026-11-05", deduction=20)

		# Payments against an invoice of the cost center
		self.assertEqual(get_values(run_report(cost_center="_Test Cost Center - _TC")[1]), [
			(CUSTOMER, 0, 1000, 950, 50, 0, {WRITE_OFF: 50}),
		])
		self.assertEqual(get_values(run_report(cost_center="_Test Cost Center 2 - _TC")[1]), [
			(CUSTOMER, 0, 500, 480, 20, 0, {WRITE_OFF: 20}),
		])
		self.assertEqual(get_values(run_report()[1]), [(CUSTOMER, 0, 1500, 1430, 70, 0, {WRITE_OFF: 70})])

	def test_user_permissions(self):
		frappe.db.set_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account", 1)
		self.addCleanup(frappe.clear_document_cache, "Accounts Settings", "Accounts Settings")
		si = make_invoice(1000, "2026-11-01", customer=CUSTOMER, cost_center="_Test Cost Center - _TC")
		other = make_invoice(100, "2026-11-01", customer=CUSTOMER, cost_center="_Test Cost Center 2 - _TC")
		# Payments follow their invoice, whatever their own cost center, as in Accounts Receivable
		make_payment(si, 300, "2026-11-05", references=[(si, 300)], cost_center="_Test Cost Center 2 - _TC")
		make_payment(other, 40, "2026-11-05", references=[(other, 40)], cost_center="_Test Cost Center - _TC")
		self.assertEqual(get_values(run_report()[1]), [(CUSTOMER, 0, 1100, 340, 0, 760, {})])

		make_restricted_user(self, ["Accounts Manager"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertEqual(get_values(run_report()[1]), [(CUSTOMER, 0, 100, 40, 0, 60, {})])

		# The Cost Center filter does the same
		frappe.set_user("Administrator")
		self.assertEqual(get_values(run_report(cost_center="_Test Cost Center 2 - _TC")[1]), [
			(CUSTOMER, 0, 100, 40, 0, 60, {}),
		])

	def test_branch_filter_follows_invoice(self):
		si = make_invoice(1000, "2026-11-01", customer=CUSTOMER, branch=BRANCH)
		other = make_invoice(100, "2026-11-01", customer=CUSTOMER, branch=OTHER_BRANCH)
		# A receipt against both invoices, from the branch, with 50 left unallocated without a branch
		receipt = make_journal_entry("2026-11-05", [
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "credit": 300,
				"reference_type": "Sales Invoice", "reference_name": si.name, "branch": BRANCH},
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "credit": 40,
				"reference_type": "Sales Invoice", "reference_name": other.name, "branch": BRANCH},
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "credit": 50},
			{"account": "_Test Bank - _TC", "debit": 390, "branch": BRANCH},
		])
		self.assertEqual(get_values(run_report()[1]), [(CUSTOMER, 0, 1100, 390, 0, 710, {})])

		# Payments follow their invoice; the unallocated amount counts under neither branch
		self.assertEqual(get_values(run_report(branch=BRANCH)[1]), [(CUSTOMER, 0, 1000, 300, 0, 700, {})])
		self.assertEqual(get_values(run_report(branch=OTHER_BRANCH)[1]), [(CUSTOMER, 0, 100, 40, 0, 60, {})])

		# A refund of part of it, from a branch, follows the unallocated amount
		make_journal_entry("2026-11-06", [
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "debit": 20,
				"reference_type": "Journal Entry", "reference_name": receipt.name, "branch": OTHER_BRANCH},
			{"account": "_Test Bank - _TC", "credit": 20, "branch": OTHER_BRANCH},
		])
		self.assertEqual(get_values(run_report(branch=OTHER_BRANCH)[1]), [(CUSTOMER, 0, 100, 40, 0, 60, {})])
		self.assertEqual(get_values(run_report()[1]), [(CUSTOMER, 0, 1120, 390, 0, 730, {})])

	def test_branch_user_permissions(self):
		apply_branch_user_permissions(self)
		si = make_invoice(1000, "2026-11-01", customer=CUSTOMER, branch=BRANCH)
		other = make_invoice(100, "2026-11-01", customer=CUSTOMER, branch=OTHER_BRANCH)
		make_payment(si, 300, "2026-11-05", references=[(si, 300)], branch=OTHER_BRANCH)
		make_payment(other, 40, "2026-11-05", references=[(other, 40)], branch=BRANCH)

		make_restricted_user(self, ["Accounts Manager"], "Branch", OTHER_BRANCH)
		self.assertEqual(get_values(run_report()[1]), [(CUSTOMER, 0, 100, 40, 0, 60, {})])

		# The Branch filter does the same
		frappe.set_user("Administrator")
		self.assertEqual(get_values(run_report(branch=OTHER_BRANCH)[1]), [(CUSTOMER, 0, 100, 40, 0, 60, {})])

	def test_account_currency(self):
		si = make_invoice(100, "2026-11-01", customer="_Test Customer USD", currency="USD", conversion_rate=50,
			debit_to="_Test Receivable USD - _TC")
		make_payment(si, 95, "2026-11-05", deductions=[(WRITE_OFF, 250)], bank_account="_Test Bank USD - _TC", exchange_rate=50)

		data = run_report(party="_Test Customer USD")[1]
		self.assertEqual(get_values(data), [("_Test Customer USD", 0, 100, 95, 5, 0, {WRITE_OFF: 5})])
		self.assertEqual(data[0].currency, "USD")

	def test_supplier_deductions(self):
		from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice

		pi = make_purchase_invoice(qty=1, rate=500, posting_date="2026-11-01")
		# A discount received is a deduction, bank charges are not
		make_payment(pi, 490, "2026-11-05", deductions=[(DISCOUNT, -10)])
		pi_2 = make_purchase_invoice(qty=1, rate=500, posting_date="2026-11-01")
		make_payment(pi_2, 510, "2026-11-05", deductions=[(WRITE_OFF, 10)])

		columns, data = execute_supplier({
			"company": "_Test Company", "from_date": FROM_DATE, "to_date": TO_DATE, "party": pi.supplier,
			"show_deduction_details": 1,
		})
		row = data[0]
		self.assertEqual((row.party, row.total_deductions, row["adj_" + frappe.scrub(DISCOUNT)]), (pi.supplier, 10, 10))
		self.assertEqual(flt(row.invoiced_amount - row.paid_amount - row.total_deductions), flt(row.closing_balance - row.opening_balance))
		self.assertEqual([c["label"] for c in columns if c.get("is_adjustment")], [DISCOUNT])


def run_report(**filters):
	return execute({"company": "_Test Company", "from_date": FROM_DATE, "to_date": TO_DATE, "party": CUSTOMER, **filters})


def get_values(data, parties=None):
	"""Opening, invoiced, paid, deductions and closing amounts and deductions by account of the parties' rows"""
	return [(
		d.party, flt(d.opening_balance, 6), flt(d.invoiced_amount, 6), flt(d.paid_amount, 6), flt(d.total_deductions, 6),
		flt(d.closing_balance, 6),
		{account: flt(d["adj_" + frappe.scrub(account)], 6) for account in (WRITE_OFF, DISCOUNT, VAT) if d.get("adj_" + frappe.scrub(account))},
	) for d in data if not parties or d.party in parties]
