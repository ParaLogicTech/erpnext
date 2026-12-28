# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import flt

from erpnext.accounts.report.customer_payment_ageing.customer_payment_ageing import execute
from erpnext.accounts.report.supplier_payment_ageing.supplier_payment_ageing import execute as execute_supplier
from erpnext.tests.utils import apply_branch_user_permissions, make_branch_dimension, make_restricted_user

test_dependencies = ["Project"]

CUSTOMER = "_Test Payment Ageing Customer"
OTHER_CUSTOMER = "_Test Customer 1"
WRITE_OFF = "_Test Write Off - _TC"
DISCOUNT = "_Test Account Discount - _TC"
VAT = "_Test Account VAT - _TC"
RESERVES = "_Test Account Reserves and Surplus - _TC"
EXCHANGE_GAIN_LOSS = "_Test Exchange Gain/Loss - _TC"
SALES = "Sales - _TC"
COST_OF_GOODS = "_Test Account Cost for Goods Sold - _TC"
# Deduction columns' fieldnames and their accounts
ADJUSTMENT_ACCOUNTS = {"adj_" + frappe.scrub(account): account for account in (
	WRITE_OFF, DISCOUNT, VAT, EXCHANGE_GAIN_LOSS, SALES, COST_OF_GOODS,
)}
FROM_DATE = "2026-11-01"
TO_DATE = "2026-11-20"
BRANCH = "_Test Report Branch"
OTHER_BRANCH = "_Test Report Branch 2"


class TestCustomerPaymentAgeing(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_branch_dimension(cls, (BRANCH, OTHER_BRANCH))
		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc({
				"doctype": "Customer",
				"customer_name": CUSTOMER,
				"customer_group": "_Test Customer Group",
				"territory": "_Test Territory",
				"account_manager": "_Test Sales Person 2",
			}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_payment_ageing")
		self.addCleanup(frappe.db.rollback, save_point="before_test_payment_ageing")

	def test_payments_against_invoices(self):
		si = make_invoice(1000, "2026-09-01", due_date="2026-10-01")
		make_payment(si, 1000, "2026-11-10")
		advance = make_advance(300, "2026-11-12")

		columns, data, _message, chart = run_report()
		self.assertEqual([get_values(d) for d in data], [
			(si.name, 1000, 0, 1000, 70, 0, 0, 1000),
			(None, 300, 0, 300, 0, 0, 0, 0),
		])
		row = data[0]
		self.assertEqual((row.invoice_date, row.due_date, row.party, row.account_manager, row.customer_group), (
			frappe.utils.getdate("2026-09-01"), frappe.utils.getdate("2026-10-01"), CUSTOMER, "_Test Sales Person 2", "_Test Customer Group",
		))
		self.assertEqual(data[1].voucher_no, advance.name)

		fieldnames = [c["fieldname"] for c in columns]
		self.assertEqual([c["label"] for c in columns if c.get("ageing_column")], ["0-30", "31-60", "61-90", "91-Above"])
		self.assertIn("account_manager", fieldnames)
		self.assertNotIn("supplier_group", fieldnames)
		self.assertNotIn("allocated_percentage", fieldnames)
		self.assertEqual(chart["data"]["labels"], ["0-30", "31-60", "61-90", "91-Above"])
		self.assertEqual(chart["data"]["datasets"][0]["values"], [0, 0, 1000, 0])
		self.assertEqual(chart["options"], "INR")

		# By due date
		data = run_report(ageing_based_on="Due Date")[1]
		self.assertEqual(get_values(data[0])[4:], (40, 0, 1000, 0))

		# Allocated payments only
		data = run_report(exclude_unallocated=1)[1]
		self.assertEqual([d.against_voucher for d in data], [si.name])

	def test_deductions(self):
		si = make_invoice(1000, "2026-11-01")
		make_payment(si, 950, "2026-11-05", deduction=50)

		columns, data = run_report(show_deduction_details=1)[:2]
		row = data[0]
		self.assertEqual((row.payment_amount, row.total_deductions, row.cleared_amount), (950, 50, 1000))
		fieldname = "adj_" + frappe.scrub("_Test Write Off - _TC")
		self.assertEqual(row[fieldname], 50)
		self.assertIn(fieldname, [c["fieldname"] for c in columns])

	def test_sales_person(self):
		si = make_invoice(1000, "2026-11-01", sales_team={"_Test Sales Person": 60, "_Test Sales Person 1": 40})
		other = make_invoice(500, "2026-11-01")
		make_payment(si, 1000, "2026-11-05")
		make_payment(other, 500, "2026-11-05")

		columns, data = run_report(sales_person="_Test Sales Person")[:2]
		self.assertEqual([d.against_voucher for d in data], [si.name])
		# The sales person's share of the payment
		self.assertEqual((data[0].allocated_percentage, data[0].allocated_payment_amount), (60, 600))
		self.assertIn("allocated_payment_amount", [c["fieldname"] for c in columns])

	def test_filters_and_grouping(self):
		si = make_invoice(1000, "2026-11-01", project="_Test Project")
		make_payment(si, 1000, "2026-11-05")

		for filters in [
			{"customer_group": "_Test Customer Group"},
			{"territory": "_Test Territory"},
			{"account_manager": "_Test Sales Person 2"},
			{"account": "Debtors - _TC"},
			{"cost_center": "_Test Cost Center - _TC"},
			{"project": "_Test Project"},
		]:
			self.assertEqual(len(run_report(**filters)[1]), 1, filters)

		for filters in [
			{"customer_group": "_Test Customer Group 1"},
			{"from_date": "2026-11-06"},
			{"branch": "_Test Branch"},
		]:
			self.assertEqual(run_report(**filters)[1], [], filters)

		self.assertRaises(frappe.ValidationError, run_report, from_date=TO_DATE, to_date=FROM_DATE)

		# Without dates, a project's payments whatever their dates; anything else needs From Date
		no_dates = {"from_date": None, "to_date": None}
		self.assertEqual(len(run_report(project="_Test Project", **no_dates)[1]), 1)
		self.assertRaises(frappe.ValidationError, run_report, **no_dates)

		data = run_report(group_by="Group by Customer", group_by_2="Group by Territory")[1]
		total = data[0].totals
		self.assertEqual((total["voucher_no"], total["payment_amount"]), ("'Total'", 1000))
		customer = data[0].rows[0]
		totals = customer.totals
		self.assertEqual((totals["voucher_no"], totals["party"], totals["account_manager"], totals["territory"]), (
			f"'Customer: {CUSTOMER}'", CUSTOMER, "_Test Sales Person 2", "_Test Territory",
		))
		# Rows show the invoice's territory, the customer's total the customer's
		self.assertEqual(customer.rows[0].group_value, si.territory)

	def test_supplier_payments(self):
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
		from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice

		pi = make_purchase_invoice(qty=1, rate=500, posting_date="2026-10-01", do_not_save=1)
		pi.bill_no = "_TEST-PA-BILL"
		pi.bill_date = "2026-09-20"
		pi.insert()
		pi.submit()
		pe = get_payment_entry("Purchase Invoice", pi.name, bank_account="_Test Bank - _TC")
		pe.posting_date = "2026-11-05"
		pe.reference_no = "_TEST-PA"
		pe.reference_date = pe.posting_date
		pe.insert()
		pe.submit()

		columns, data = execute_supplier({
			"company": "_Test Company", "supplier": pi.supplier, "from_date": FROM_DATE, "to_date": TO_DATE,
			"ageing_range": "30, 60", "ageing_based_on": "Supplier Invoice Date",
		})[:2]
		rows = [d for d in data if d.against_voucher == pi.name]
		self.assertEqual([(d.payment_amount, d.bill_no, d.age, d.range1, d.range2, d.range3) for d in rows], [(500, "_TEST-PA-BILL", 46, 0, 500, 0)])
		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("bill_no", fieldnames)
		self.assertNotIn("territory", fieldnames)

	def test_user_permissions(self):
		# Party entries only have a cost center with "Allow Cost Center in Entry of Balance Sheet Account"
		frappe.db.set_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account", 1)
		si = make_invoice(1000, "2026-09-01", cost_center="_Test Cost Center 2 - _TC")
		# Both from the other cost center: the payment goes by its invoice, the advance by itself
		payment = make_payment(si, 1000, "2026-11-10", cost_center="_Test Cost Center - _TC")
		make_advance(300, "2026-11-12", cost_center="_Test Cost Center - _TC")
		# A Sales Order has no entries, so an advance against one goes by itself
		order_advance = make_order_advance(200, "2026-11-15", cost_center="_Test Cost Center 2 - _TC")
		self.assertEqual(len(run_report()[1]), 3)

		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertCountEqual([d.voucher_no for d in run_report()[1]], [payment.name, order_advance.name])

	def test_branch_filter_follows_invoice(self):
		si = make_invoice(1000, "2026-09-01", branch=BRANCH)
		# From the other branch: the payment goes by its invoice, the advance by itself
		payment = make_payment(si, 600, "2026-11-10", references=[(si, 600)], branch=OTHER_BRANCH)
		advance = make_advance(300, "2026-11-12", branch=OTHER_BRANCH)
		# Unallocated without a branch: under neither
		make_advance(100, "2026-11-13")

		for branch, vouchers in [(BRANCH, [payment.name]), (OTHER_BRANCH, [advance.name])]:
			self.assertEqual([d.voucher_no for d in run_report(branch=branch)[1]], vouchers, branch)

	def test_branch_user_permissions(self):
		apply_branch_user_permissions(self)
		si = make_invoice(1000, "2026-09-01", branch=OTHER_BRANCH)
		payment = make_payment(si, 1000, "2026-11-10", branch=BRANCH)
		make_advance(300, "2026-11-12", branch=BRANCH)
		advance = make_advance(200, "2026-11-15", branch=OTHER_BRANCH)

		make_restricted_user(self, ["Accounts User"], "Branch", OTHER_BRANCH)
		self.assertCountEqual([d.voucher_no for d in run_report()[1]], [payment.name, advance.name])

	def test_deductions_on_several_accounts(self):
		si = make_invoice(1000, "2026-11-01")
		pe = make_payment(si, 900, "2026-11-05", deductions=[
			(WRITE_OFF, 30), (WRITE_OFF, 20), (DISCOUNT, 30), (VAT, 20),
		])
		self.assertEqual(get_deduction_values(run_report(show_deduction_details=1)[1], pe.name), [
			(si.name, 900, 100, 1000, {WRITE_OFF: 50, DISCOUNT: 30, VAT: 20}),
		])

		# A credit to income is no deduction: it isn't taken off the payment
		si = make_invoice(1000, "2026-11-01")
		pe = make_payment(si, 960, "2026-11-05", deductions=[(WRITE_OFF, 50), ("Sales - _TC", -10)])
		self.assertEqual(get_deduction_values(run_report()[1], pe.name), [(si.name, 950, 50, 1000, {WRITE_OFF: 50})])

	def test_journal_entry_adjustments(self):
		si = make_invoice(1000, "2026-11-01")
		jv = make_journal_entry("2026-11-05", [
			party_row(si, credit=1000), {"account": "_Test Bank - _TC", "debit": 880},
			{"account": WRITE_OFF, "debit": 100}, {"account": VAT, "debit": 20},
		])
		self.assertEqual(get_deduction_values(run_report()[1], jv.name), [(si.name, 880, 120, 1000, {WRITE_OFF: 100, VAT: 20})])

		# Income credited is skipped
		si = make_invoice(1000, "2026-11-01")
		jv = make_journal_entry("2026-11-05", [
			party_row(si, credit=1000), {"account": "_Test Bank - _TC", "debit": 1010}, {"account": "Sales - _TC", "credit": 10},
		])
		self.assertEqual(get_deduction_values(run_report()[1], jv.name), [(si.name, 1000, 0, 1000, {})])

	def test_journal_entry_without_adjustments(self):
		si = make_invoice(1000, "2026-11-01")
		plain = make_journal_entry("2026-11-05", [party_row(si, credit=600), {"account": "_Test Bank - _TC", "debit": 600}])
		# Lines on other accounts are no deductions
		other = make_journal_entry("2026-11-06", [
			party_row(si, credit=400), {"account": "_Test Bank - _TC", "debit": 300}, {"account": RESERVES, "debit": 100},
		])

		columns, data = run_report(show_deduction_details=1)[:2]
		self.assertEqual(get_deduction_values(data, plain.name), [(si.name, 600, 0, 600, {})])
		self.assertEqual(get_deduction_values(data, other.name), [(si.name, 400, 0, 400, {})])
		self.assertFalse([c for c in columns if c.get("is_adjustment")])

	def test_deductions_split_by_allocation(self):
		si = make_invoice(600, "2026-11-01")
		si_2 = make_invoice(400, "2026-11-02")
		pe = make_payment(si, 950, "2026-11-05", deductions=[(WRITE_OFF, 50)], references=[(si, 600), (si_2, 400)])
		self.assertCountEqual(get_deduction_values(run_report()[1], pe.name), [
			(si.name, 570, 30, 600, {WRITE_OFF: 30}),
			(si_2.name, 380, 20, 400, {WRITE_OFF: 20}),
		])

	def test_deductions_of_other_parties(self):
		# A journal entry for several customers splits its adjustments over all of them, also when filtered by one
		si = make_invoice(600, "2026-11-01")
		other = make_invoice(400, "2026-11-01", customer=OTHER_CUSTOMER)
		jv = make_journal_entry("2026-11-05", [
			party_row(si, credit=600), party_row(other, credit=400),
			{"account": "_Test Bank - _TC", "debit": 950}, {"account": WRITE_OFF, "debit": 50},
		])
		self.assertEqual(get_deduction_values(run_report()[1], jv.name), [(si.name, 570, 30, 600, {WRITE_OFF: 30})])
		self.assertCountEqual(get_deduction_values(run_report(customer=None)[1], jv.name), [
			(si.name, 570, 30, 600, {WRITE_OFF: 30}),
			(other.name, 380, 20, 400, {WRITE_OFF: 20}),
		])

		# Several parties, adjustment accounts and other accounts, like a payroll entry: skipped
		si = make_invoice(600, "2026-11-01")
		other = make_invoice(400, "2026-11-01", customer=OTHER_CUSTOMER)
		jv = make_journal_entry("2026-11-06", [
			party_row(si, credit=600), party_row(other, credit=400), {"account": "_Test Bank - _TC", "debit": 900},
			{"account": WRITE_OFF, "debit": 50}, {"account": DISCOUNT, "debit": 30},
			{"account": RESERVES, "debit": 20},
		])
		self.assertEqual(get_deduction_values(run_report()[1], jv.name), [(si.name, 600, 0, 600, {})])

	def test_project_of_payment_entry(self):
		# Its receivable entry has none: an advance for the project, and a payment for it against an invoice without one
		advance = make_advance(500, "2026-11-06", project="_Test Project")
		si = make_invoice(1000, "2026-11-01")
		pe = make_payment(si, 1000, "2026-11-07")
		pe.db_set("project", "_Test Project")
		make_advance(200, "2026-11-08")

		data = run_report(project="_Test Project")[1]
		self.assertCountEqual([(d.voucher_no, d.project) for d in data], [
			(advance.name, "_Test Project"),
			(pe.name, "_Test Project"),
		])

	def test_project_without_party(self):
		# Another customer's payment against the project's invoice
		si = make_invoice(1000, "2026-11-01", project="_Test Project", customer=OTHER_CUSTOMER)
		pe = make_payment(si, 1000, "2026-11-05")
		advance = make_advance(500, "2026-11-06", project="_Test Project")
		make_advance(200, "2026-11-08")

		data = run_report(project="_Test Project", customer=None)[1]
		self.assertCountEqual([d.voucher_no for d in data if d.get("voucher_no")], [pe.name, advance.name])

	@change_settings("Accounts Settings", {"allow_project_in_entry_of_bs_account": 1})
	def test_project_rows_match_unfiltered(self):
		# The setting keeps the journal entry's project on its receivable entry
		si = make_invoice(1000, "2026-11-01", project="_Test Project")
		payment = make_payment(si, 400, "2026-11-05", references=[(si, 400)])
		order_advance = make_order_advance(300, "2026-11-06", "_Test Cost Center - _TC")
		frappe.db.set_value("Sales Order", order_advance.references[0].reference_name, "project", "_Test Project")
		advance = make_advance(200, "2026-11-07", project="_Test Project")
		jv = make_journal_entry("2026-11-08", [
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "credit": 100, "project": "_Test Project"},
			{"account": "_Test Bank - _TC", "debit": 100},
		])
		make_payment(make_invoice(500, "2026-11-02"), 500, "2026-11-09")

		rows = [d for d in run_report(project="_Test Project")[1] if d.get("voucher_no")]
		self.assertCountEqual([d.voucher_no for d in rows], [payment.name, order_advance.name, advance.name, jv.name])

		unfiltered = [d for d in run_report()[1] if d.get("voucher_no") and d.project == "_Test Project"]
		# Each run has its own deduction columns
		rows, unfiltered = [
			[{k: v for k, v in d.items() if not k.startswith("adj_") or v} for d in data]
			for data in (rows, unfiltered)
		]
		self.assertEqual(rows, unfiltered)

	def test_partial_and_unallocated_payments(self):
		si = make_invoice(1000, "2026-11-01")
		# 600 to the invoice and 300 unallocated, with a deduction of 30
		pe = make_payment(si, 870, "2026-11-05", deductions=[(WRITE_OFF, 30)], references=[(si, 600)])
		self.assertEqual(pe.unallocated_amount, 300)
		self.assertCountEqual(get_deduction_values(run_report()[1], pe.name), [
			(si.name, 580, 20, 600, {WRITE_OFF: 20}),
			(None, 290, 10, 300, {WRITE_OFF: 10}),
		])
		self.assertEqual(get_deduction_values(run_report(exclude_unallocated=1)[1], pe.name), [
			(si.name, 580, 20, 600, {WRITE_OFF: 20}),
		])

		advance = make_advance(490, "2026-11-06", deductions=[(WRITE_OFF, 10)])
		self.assertEqual(get_deduction_values(run_report()[1], advance.name), [(None, 490, 10, 500, {WRITE_OFF: 10})])

	def test_deductions_in_account_currency(self):
		def make_usd_payment(exchange_rate, deductions=None):
			si = make_invoice(100, "2026-11-01", customer="_Test Customer USD", currency="USD", conversion_rate=50,
				debit_to="_Test Receivable USD - _TC")
			received = 100 - sum(amount for _account, amount in deductions or []) / exchange_rate
			return si, make_payment(si, received, "2026-11-05", deductions=deductions, bank_account="_Test Bank USD - _TC",
				exchange_rate=exchange_rate)

		si, pe = make_usd_payment(50, deductions=[(WRITE_OFF, 250)])
		# By the customer the report is in their account's currency
		self.assertEqual(get_deduction_values(run_report(customer="_Test Customer USD")[1], pe.name), [
			(si.name, 95, 5, 100, {WRITE_OFF: 5}),
		])
		self.assertEqual(get_deduction_values(run_report(customer=None)[1], pe.name), [
			(si.name, 4750, 250, 5000, {WRITE_OFF: 250}),
		])

		# Paid at another exchange rate than the invoice's: an exchange loss is a deduction, a gain isn't
		si, loss = make_usd_payment(45)
		self.assertEqual([(d.account, d.amount) for d in loss.deductions], [(EXCHANGE_GAIN_LOSS, 500)])
		si_2, gain = make_usd_payment(55)
		self.assertEqual([(d.account, d.amount) for d in gain.deductions], [(EXCHANGE_GAIN_LOSS, -500)])

		data = run_report(customer="_Test Customer USD")[1]
		self.assertEqual(get_deduction_values(data, loss.name), [(si.name, 90, 10, 100, {EXCHANGE_GAIN_LOSS: 10})])
		self.assertEqual(get_deduction_values(data, gain.name), [(si_2.name, 100, 0, 100, {})])
		data = run_report(customer=None)[1]
		self.assertEqual(get_deduction_values(data, loss.name), [(si.name, 4500, 500, 5000, {EXCHANGE_GAIN_LOSS: 500})])
		self.assertEqual(get_deduction_values(data, gain.name), [(si_2.name, 5000, 0, 5000, {})])

	def test_returns(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		si = make_invoice(1000, "2026-11-01")
		credit_note = create_sales_invoice(customer=CUSTOMER, qty=-1, rate=200, posting_date="2026-11-02", is_return=1, return_against=si.name)
		pe = make_payment(si, 780, "2026-11-05", deductions=[(WRITE_OFF, 20)])

		data = run_report()[1]
		self.assertEqual(get_deduction_values(data, pe.name), [(si.name, 780, 20, 800, {WRITE_OFF: 20})])
		self.assertEqual(get_deduction_values(data, credit_note.name), [])

		# A refund against a credit note: its bank charges are no deduction, as for a payment to a supplier
		credit_note = create_sales_invoice(customer=CUSTOMER, qty=-1, rate=300, posting_date="2026-11-02", is_return=1)
		refund = make_payment(credit_note, 310, "2026-11-06", deductions=[(WRITE_OFF, 10)])
		self.assertEqual(get_deduction_values(run_report()[1], refund.name), [(credit_note.name, -300, 0, -300, {})])

	def test_deductions_go_to_amounts_paid(self):
		# Moving a balance onto the invoice with a discount: only the discount is a deduction
		si = make_invoice(1000, "2026-11-01")
		jv = make_journal_entry("2026-11-05", [
			party_row(si, credit=1000), {"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "debit": 900},
			{"account": DISCOUNT, "debit": 100},
		])
		self.assertEqual(get_deduction_values(run_report()[1], jv.name), [(si.name, 900, 100, 1000, {DISCOUNT: 100})])

		# A deduction larger than the amount paid is capped at it
		si = make_invoice(1000, "2026-11-01")
		jv = make_journal_entry("2026-11-06", [
			party_row(si, credit=50), {"account": WRITE_OFF, "debit": 1000}, {"account": "_Test Bank - _TC", "credit": 950},
		])
		self.assertEqual(get_deduction_values(run_report()[1], jv.name), [(si.name, 0, 50, 50, {WRITE_OFF: 50})])

	def test_journal_entry_for_customers_and_suppliers(self):
		from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice

		# A sale and its purchase reversed in one entry: each party's own amount is reversed, no more
		si = make_invoice(1000, "2026-11-01")
		pi = make_purchase_invoice(qty=1, rate=800, posting_date="2026-11-01")
		reversal = make_journal_entry("2026-11-05", [
			party_row(si, credit=1000), party_row(pi, debit=800), {"account": SALES, "debit": 1000}, {"account": COST_OF_GOODS, "credit": 800},
		])
		# A customer's advance paying a supplier, with an expense: the expense is no deduction from the supplier
		pi_2 = make_purchase_invoice(qty=1, rate=500, posting_date="2026-11-01")
		contra = make_journal_entry("2026-11-06", [
			party_row(pi_2, debit=500), {"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "credit": 600},
			{"account": WRITE_OFF, "debit": 100},
		])

		data = run_report()[1]
		self.assertEqual(get_deduction_values(data, reversal.name), [(si.name, 0, 1000, 1000, {SALES: 1000})])
		self.assertEqual(get_deduction_values(data, contra.name), [(None, 500, 100, 600, {WRITE_OFF: 100})])

		data = execute_supplier({
			"company": "_Test Company", "supplier": pi.supplier, "from_date": FROM_DATE, "to_date": TO_DATE,
			"ageing_range": "30, 60", "ageing_based_on": "Posting Date",
		})[1]
		self.assertEqual(get_deduction_values(data, reversal.name), [(pi.name, 0, 800, 800, {COST_OF_GOODS: 800})])
		self.assertEqual(get_deduction_values(data, contra.name), [(pi_2.name, 500, 0, 500, {})])

	def test_netted_write_off(self):
		# Invoice remainders and another customer's credit balance written off together, in one net line
		si = make_invoice(1000, "2026-11-01")
		jv = make_journal_entry("2026-11-05", [
			party_row(si, credit=10), {"account": "Debtors - _TC", "party_type": "Customer", "party": OTHER_CUSTOMER, "debit": 100},
			{"account": WRITE_OFF, "credit": 90},
		])
		self.assertEqual(get_deduction_values(run_report()[1], jv.name), [(si.name, 0, 10, 10, {WRITE_OFF: 10})])

	def test_tax_collected_with_payments(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		vat_included = [{"account_head": VAT, "rate": 5, "included_in_paid_amount": 1}]

		# VAT received with the payment is paid by the customer: the invoice reverses it to the customer's account
		si = make_invoice(1000, "2026-11-01")
		included = make_payment(si, 1050, "2026-11-05", taxes=vat_included)
		si_2 = make_invoice(1000, "2026-11-01")
		on_top = make_payment(si_2, 1000, "2026-11-05", taxes=[{"account_head": VAT, "rate": 5}])
		self.assertEqual((included.taxes[0].tax_amount, on_top.taxes[0].tax_amount), (50, 50))

		# Split between the invoice and the advance like the payment
		si_3 = make_invoice(1000, "2026-11-01")
		split = make_payment(si_3, 945, "2026-11-06", taxes=vat_included, references=[(si_3, 600)])
		self.assertEqual(split.unallocated_amount, 300)

		# With a deduction
		si_4 = make_invoice(1020, "2026-11-01")
		deducted = make_payment(si_4, 1050, "2026-11-07", taxes=vat_included, deductions=[(WRITE_OFF, 20)])

		# A refund pays the VAT back
		credit_note = create_sales_invoice(customer=CUSTOMER, qty=-1, rate=300, posting_date="2026-11-02", is_return=1)
		refund = make_payment(credit_note, 315, "2026-11-08", taxes=vat_included)

		data = run_report()[1]
		self.assertEqual(get_deduction_values(data, included.name), [(si.name, 1050, 0, 1050, {})])
		self.assertEqual(get_deduction_values(data, on_top.name), [(si_2.name, 1050, 0, 1050, {})])
		self.assertCountEqual(get_deduction_values(data, split.name), [(si_3.name, 630, 0, 630, {}), (None, 315, 0, 315, {})])
		self.assertEqual(get_deduction_values(data, deducted.name), [(si_4.name, 1050, 20, 1070, {WRITE_OFF: 20})])
		self.assertEqual(get_deduction_values(data, refund.name), [(credit_note.name, -315, 0, -315, {})])

		# The share of the tax doesn't depend on the rows shown
		self.assertEqual(get_deduction_values(run_report(exclude_unallocated=1)[1], split.name), [(si_3.name, 630, 0, 630, {})])

	def test_supplier_deductions(self):
		from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice

		pi = make_purchase_invoice(qty=1, rate=500, posting_date="2026-11-01")
		# A discount received is a deduction, bank charges are not
		pe = make_payment(pi, 490, "2026-11-05", deductions=[(DISCOUNT, -10)])
		pi_2 = make_purchase_invoice(qty=1, rate=500, posting_date="2026-11-01")
		charges = make_payment(pi_2, 510, "2026-11-05", deductions=[(WRITE_OFF, 10)])

		data = execute_supplier({
			"company": "_Test Company", "supplier": pi.supplier, "from_date": FROM_DATE, "to_date": TO_DATE,
			"ageing_range": "30, 60", "ageing_based_on": "Posting Date", "show_deduction_details": 1,
		})[1]
		self.assertEqual(get_deduction_values(data, pe.name), [(pi.name, 490, 10, 500, {DISCOUNT: 10})])
		self.assertEqual(get_deduction_values(data, charges.name), [(pi_2.name, 500, 0, 500, {})])


def make_invoice(rate, posting_date, due_date=None, sales_team=None, project=None, customer=CUSTOMER, **args):
	from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

	si = create_sales_invoice(customer=customer, rate=rate, qty=1, posting_date=posting_date, do_not_save=1, **args)
	if args.get("cost_center"):
		si.cost_center = args["cost_center"]
	if args.get("branch"):
		si.branch = args["branch"]
	if due_date:
		si.due_date = due_date
		si.payment_schedule = []
	if project:
		si.project = project
		si.cost_center = "_Test Cost Center - _TC"
	for sales_person, percentage in (sales_team or {}).items():
		si.append("sales_team", {"sales_person": sales_person, "allocated_percentage": percentage})
	si.insert()
	si.submit()
	return si


def make_payment(invoice, amount, posting_date, deduction=0, deductions=None, references=None,
		bank_account="_Test Bank - _TC", exchange_rate=None, cost_center=None, branch=None, taxes=None):
	"""Pays `amount` from the bank against the invoice, or `references` [(invoice, allocated amount)]"""
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	pe = get_payment_entry(invoice.doctype, invoice.name, bank_account=bank_account)
	pe.posting_date = posting_date
	pe.reference_no = f"_TEST-PA-{invoice.name}"
	pe.reference_date = posting_date
	pe.paid_amount = pe.received_amount = amount
	if cost_center:
		pe.cost_center = cost_center
	if branch:
		pe.branch = branch
	if exchange_rate:
		pe.source_exchange_rate = pe.target_exchange_rate = exchange_rate
	if references:
		pe.set("references", [])
		for doc, allocated_amount in references:
			pe.append("references", {
				"reference_doctype": doc.doctype, "reference_name": doc.name, "allocated_amount": allocated_amount,
			})
	if deduction:
		deductions = [(WRITE_OFF, deduction)]
	for account, deduction_amount in deductions or []:
		pe.append("deductions", {"account": account, "cost_center": "_Test Cost Center - _TC", "amount": deduction_amount})
	for tax in taxes or []:
		pe.append("taxes", {"charge_type": "On Paid Amount", "description": tax["account_head"], "add_deduct_tax": "Add", **tax})
	pe.insert()
	if exchange_rate:
		pe.set_exchange_gain_loss(exchange_gain_loss_account=EXCHANGE_GAIN_LOSS)
		pe.save()
	pe.submit()
	return pe


def make_order_advance(amount, posting_date, cost_center):
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
	from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

	so = make_sales_order(customer=CUSTOMER, rate=amount, qty=1)
	pe = get_payment_entry("Sales Order", so.name, bank_account="_Test Bank - _TC")
	pe.posting_date = pe.reference_date = posting_date
	pe.reference_no = "_TEST-PA-ORDER-ADVANCE"
	pe.cost_center = cost_center
	pe.insert()
	pe.submit()
	return pe


def make_advance(amount, posting_date, deductions=None, cost_center=None, branch=None, project=None):
	pe = frappe.get_doc({
		"doctype": "Payment Entry",
		"payment_type": "Receive",
		"company": "_Test Company",
		"posting_date": posting_date,
		"party_type": "Customer",
		"party": CUSTOMER,
		"paid_from": "Debtors - _TC",
		"paid_to": "_Test Bank - _TC",
		"paid_amount": amount,
		"received_amount": amount,
		"reference_no": "_TEST-PA-ADVANCE",
		"reference_date": posting_date,
		"cost_center": cost_center,
		"branch": branch,
		"project": project,
	})
	for account, deduction_amount in deductions or []:
		pe.append("deductions", {"account": account, "cost_center": "_Test Cost Center - _TC", "amount": deduction_amount})
	pe.insert()
	pe.submit()
	return pe


def make_journal_entry(posting_date, rows):
	jv = frappe.get_doc({"doctype": "Journal Entry", "company": "_Test Company", "posting_date": posting_date})
	for row in rows:
		jv.append("accounts", {
			"account": row["account"],
			"party_type": row.get("party_type"),
			"party": row.get("party"),
			"reference_type": row.get("reference_type"),
			"reference_name": row.get("reference_name"),
			"debit_in_account_currency": row.get("debit", 0),
			"credit_in_account_currency": row.get("credit", 0),
			"cost_center": "_Test Cost Center - _TC",
			"branch": row.get("branch"),
			"project": row.get("project"),
		})
	jv.insert()
	jv.submit()
	return jv


def party_row(invoice, debit=0, credit=0):
	if invoice.doctype == "Purchase Invoice":
		account, party_type, party = invoice.credit_to, "Supplier", invoice.supplier
	else:
		account, party_type, party = invoice.debit_to, "Customer", invoice.customer

	return {
		"account": account, "party_type": party_type, "party": party,
		"reference_type": invoice.doctype, "reference_name": invoice.name, "debit": debit, "credit": credit,
	}


def run_report(**filters):
	return execute({
		"company": "_Test Company", "customer": CUSTOMER, "from_date": FROM_DATE, "to_date": TO_DATE,
		"ageing_range": "30, 60, 90", "ageing_based_on": "Posting Date", **filters,
	})


def get_values(row):
	return (row.against_voucher, row.payment_amount, row.total_deductions, row.cleared_amount, row.age, row.range1, row.range2, row.range3)


def get_deduction_values(data, voucher_no):
	"""Payment, deductions, cleared amount and deductions by account of the voucher's rows"""
	return [(
		d.against_voucher, flt(d.payment_amount, 6), flt(d.total_deductions, 6), flt(d.cleared_amount, 6),
		{ADJUSTMENT_ACCOUNTS.get(key, key): flt(value, 6) for key, value in d.items() if key.startswith("adj_") and value},
	) for d in data if d.voucher_no == voucher_no]
