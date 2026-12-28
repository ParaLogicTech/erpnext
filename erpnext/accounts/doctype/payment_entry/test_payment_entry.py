# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_days, flt, nowdate

from erpnext.accounts.doctype.bank_account.bank_account import get_party_bank_account
from erpnext.accounts.doctype.bank_account.test_bank_account import make_test_bank_account
from erpnext.accounts.doctype.journal_entry.journal_entry import get_payment_entry_against_order
from erpnext.accounts.doctype.payment_entry.payment_entry import (
	InvalidPaymentEntry,
	get_outstanding_reference_documents,
	get_party_details,
	get_payment_entry,
	get_payment_entry_for_form,
	get_reference_details,
)
from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import (
	make_purchase_invoice,
	make_purchase_invoice_against_cost_center,
)
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import (
	create_sales_invoice,
	create_sales_invoice_against_cost_center,
)
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
from erpnext.hr.doctype.expense_claim.test_expense_claim import make_expense_claim
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.tests.utils import get_user_without_roles

test_dependencies = ["Item"]


class TestPaymentEntry(IntegrationTestCase):
	def test_payment_entry_against_order(self):
		so = make_sales_order()
		pe = get_payment_entry("Sales Order", so.name, bank_account="_Test Cash - _TC")
		pe.paid_from = "Debtors - _TC"
		pe.insert()
		pe.submit()

		expected_gle = dict((d[0], d) for d in [
			["Debtors - _TC", 0, 1000, so.name],
			["_Test Cash - _TC", 1000.0, 0, None],
		])

		self.validate_gl_entries(pe.name, expected_gle)

		so_advance_paid = frappe.db.get_value("Sales Order", so.name, "advance_paid")
		self.assertEqual(so_advance_paid, 1000)

		pe.cancel()

		self.assertFalse(self.get_gle(pe.name))

		so_advance_paid = frappe.db.get_value("Sales Order", so.name, "advance_paid")
		self.assertEqual(so_advance_paid, 0)

	def test_payment_entry_for_blocked_supplier_payments(self):
		supplier = frappe.get_doc("Supplier", "_Test Supplier")
		supplier.on_hold = 1
		supplier.hold_type = "Payments"
		supplier.save()

		pi = make_purchase_invoice()

		self.assertRaises(
			frappe.ValidationError, get_payment_entry, dt="Purchase Invoice", dn=pi.name,
			bank_account="_Test Bank - _TC")

		supplier.on_hold = 0
		supplier.save()

	def test_payment_entry_for_blocked_supplier_payments_today_date(self):
		supplier = frappe.get_doc("Supplier", "_Test Supplier")
		supplier.on_hold = 1
		supplier.hold_type = "Payments"
		supplier.release_date = nowdate()
		supplier.save()

		pi = make_purchase_invoice()

		self.assertRaises(
			frappe.ValidationError, get_payment_entry, dt="Purchase Invoice", dn=pi.name,
			bank_account="_Test Bank - _TC")

		supplier.on_hold = 0
		supplier.save()

	def test_payment_entry_for_blocked_supplier_payments_past_date(self):
		# A hold whose release date has passed no longer blocks payments
		supplier = frappe.get_doc("Supplier", "_Test Supplier")
		supplier.on_hold = 1
		supplier.hold_type = "Payments"
		supplier.release_date = "2018-03-01"
		supplier.save()

		pi = make_purchase_invoice()
		pe = get_payment_entry("Purchase Invoice", pi.name, bank_account="_Test Bank - _TC")
		self.assertEqual(pe.references[0].reference_name, pi.name)

		supplier.on_hold = 0
		supplier.save()

	def test_payment_entry_builder_permissions(self):
		so = make_sales_order()

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_payment_entry_for_form, "Sales Order", so.name)
		self.assertRaises(frappe.PermissionError, get_payment_entry_against_order, "Sales Order", so.name)
		frappe.set_user("Administrator")

		# Users who make payments can pay an order they can't open, but only a DocType that can be paid
		frappe.set_user(get_payments_user())
		self.assertFalse(frappe.has_permission("Sales Order", "read"))
		pe = get_payment_entry("Sales Order", so.name, bank_account="_Test Cash - _TC")
		self.assertEqual(pe.references[0].reference_name, so.name)
		self.assertRaises(frappe.ValidationError, get_payment_entry, "Item", "_Test Item")
		frappe.set_user("Administrator")

	def test_payment_lookups_need_payment_entry_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		filters = {
			"party_type": "Customer",
			"party": "_Test Customer",
			"party_account": "Debtors - _TC",
			"company": "_Test Company",
		}
		payments_user = get_payments_user()

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_outstanding_reference_documents, filters)

		# Users who make payments see what a party owes without reading the party's invoices
		frappe.set_user(payments_user)
		self.assertFalse(frappe.has_permission("Sales Invoice", "read"))
		get_outstanding_reference_documents(filters)

	def test_bank_accounts_must_be_the_company_and_party_accounts(self):
		company_account = make_test_bank_account("_Test PE Company Bank", company="_Test Company",
			gl_account="_Test Bank - _TC")
		supplier_account = make_test_bank_account("_Test PE Supplier Bank", party_type="Supplier", party="_Test Supplier")

		pe = frappe.new_doc("Payment Entry")
		pe.update({
			"company": "_Test Company",
			"party_type": "Supplier",
			"party": "_Test Supplier",
			"bank_account": company_account,
			"party_bank_account": supplier_account,
		})
		pe.validate_company_and_party_bank_accounts()

		pe.company = "_Test Company 1"
		self.assertRaises(frappe.ValidationError, pe.validate_company_and_party_bank_accounts)
		pe.company = "_Test Company"

		pe.bank_account = supplier_account
		self.assertRaises(frappe.ValidationError, pe.validate_company_and_party_bank_accounts)
		pe.bank_account = company_account

		pe.party_bank_account = company_account
		self.assertRaises(frappe.ValidationError, pe.validate_company_and_party_bank_accounts)

		# A party's default bank account is only used for entries of the account's company
		frappe.db.set_value("Supplier", "_Test Supplier", "default_bank_account", company_account)
		self.addCleanup(frappe.db.set_value, "Supplier", "_Test Supplier", "default_bank_account", None)
		self.assertEqual(get_party_bank_account("Supplier", "_Test Supplier", "_Test Company"), company_account)
		self.assertIsNone(get_party_bank_account("Supplier", "_Test Supplier", "_Test Company 1"))

	def test_payment_entry_against_si_usd_to_usd(self):
		si = create_sales_invoice(customer="_Test Customer USD", debit_to="_Test Receivable USD - _TC",
			currency="USD", conversion_rate=50)
		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank USD - _TC")
		pe.reference_no = "1"
		pe.reference_date = "2016-01-01"
		# the receivable and the bank are both in USD, so they take the same rate
		pe.source_exchange_rate = 50
		pe.target_exchange_rate = 50
		pe.insert()
		pe.submit()

		expected_gle = dict((d[0], d) for d in [
			["_Test Receivable USD - _TC", 0, 5000, si.name],
			["_Test Bank USD - _TC", 5000.0, 0, None],
		])

		self.validate_gl_entries(pe.name, expected_gle)

		outstanding_amount = flt(frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"))
		self.assertEqual(outstanding_amount, 0)

		pe.cancel()
		self.assertFalse(self.get_gle(pe.name))

		outstanding_amount = flt(frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"))
		self.assertEqual(outstanding_amount, 100)

	def test_payment_entry_against_pi(self):
		pi = make_purchase_invoice(supplier="_Test Supplier USD", debit_to="_Test Payable USD - _TC",
			currency="USD", conversion_rate=50)
		pe = get_payment_entry("Purchase Invoice", pi.name, bank_account="_Test Bank USD - _TC")
		pe.reference_no = "1"
		pe.reference_date = "2016-01-01"
		# the payable and the bank are both in USD, so they take the same rate
		pe.source_exchange_rate = 50
		pe.target_exchange_rate = 50
		pe.insert()
		pe.submit()

		expected_gle = dict((d[0], d) for d in [
			["_Test Payable USD - _TC", 12500, 0, pi.name],
			["_Test Bank USD - _TC", 0, 12500, None],
		])

		self.validate_gl_entries(pe.name, expected_gle)

		outstanding_amount = flt(frappe.db.get_value("Sales Invoice", pi.name, "outstanding_amount"))
		self.assertEqual(outstanding_amount, 0)

	def test_payment_entry_against_payment_terms(self):
		si = create_sales_invoice(do_not_save=1, qty=1, rate=200)
		create_payment_terms_template()
		si.payment_terms_template = "Test Receivable Template"

		si.append("taxes", {
			"charge_type": "On Net Total",
			"account_head": "_Test Account Service Tax - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"description": "Service Tax",
			"rate": 18,
		})
		si.save()

		si.submit()

		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Cash - _TC")
		pe.submit()
		si.load_from_db()

		self.assertEqual(pe.references[0].payment_term, "Basic Amount Receivable")
		self.assertEqual(pe.references[1].payment_term, "Tax Receivable")
		self.assertEqual(si.payment_schedule[0].paid_amount, 200.0)
		self.assertEqual(si.payment_schedule[1].paid_amount, 36.0)

	def test_payment_against_sales_invoice_to_check_status(self):
		si = create_sales_invoice(customer="_Test Customer USD", debit_to="_Test Receivable USD - _TC",
			currency="USD", conversion_rate=50)

		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank USD - _TC")
		pe.reference_no = "1"
		pe.reference_date = "2016-01-01"
		# the receivable and the bank are both in USD, so they take the same rate
		pe.source_exchange_rate = 50
		pe.target_exchange_rate = 50
		pe.insert()
		pe.submit()

		outstanding_amount, status = frappe.db.get_value("Sales Invoice", si.name, ["outstanding_amount", "status"])
		self.assertEqual(flt(outstanding_amount), 0)
		self.assertEqual(status, "Paid")

		pe.cancel()

		outstanding_amount, status = frappe.db.get_value("Sales Invoice", si.name, ["outstanding_amount", "status"])
		self.assertEqual(flt(outstanding_amount), 100)
		self.assertEqual(status, "Unpaid")

	def test_payment_against_purchase_invoice_to_check_status(self):
		pi = make_purchase_invoice(supplier="_Test Supplier USD", debit_to="_Test Payable USD - _TC",
			currency="USD", conversion_rate=50)

		pe = get_payment_entry("Purchase Invoice", pi.name, bank_account="_Test Bank USD - _TC")
		pe.reference_no = "1"
		pe.reference_date = "2016-01-01"
		# the payable and the bank are both in USD, so they take the same rate
		pe.source_exchange_rate = 50
		pe.target_exchange_rate = 50
		pe.insert()
		pe.submit()

		outstanding_amount, status = frappe.db.get_value("Purchase Invoice", pi.name, ["outstanding_amount", "status"])
		self.assertEqual(flt(outstanding_amount), 0)
		self.assertEqual(status, "Paid")

		pe.cancel()

		outstanding_amount, status = frappe.db.get_value("Purchase Invoice", pi.name, ["outstanding_amount", "status"])
		self.assertEqual(flt(outstanding_amount), 250)
		self.assertEqual(status, "Unpaid")

	def test_payment_entry_against_ec(self):

		payable = frappe.get_cached_value("Company", "_Test Company", "default_payable_account")
		ec = make_expense_claim(payable, 300, 300, "_Test Company", "Travel Expenses - _TC")
		pe = get_payment_entry("Expense Claim", ec.name, bank_account="_Test Bank USD - _TC", bank_amount=300)
		pe.reference_no = "1"
		pe.reference_date = "2016-01-01"
		pe.source_exchange_rate = 1
		pe.paid_to = payable
		pe.insert()
		pe.submit()

		expected_gle = dict((d[0], d) for d in [
			[payable, 300, 0, ec.name],
			["_Test Bank USD - _TC", 0, 300, None],
		])

		self.validate_gl_entries(pe.name, expected_gle)

		outstanding_amount = flt(frappe.db.get_value("Expense Claim", ec.name, "total_sanctioned_amount")) - \
			flt(frappe.db.get_value("Expense Claim", ec.name, "total_amount_reimbursed"))
		self.assertEqual(outstanding_amount, 0)

	def test_payment_entry_against_si_usd_to_inr(self):
		si = create_sales_invoice(customer="_Test Customer USD", debit_to="_Test Receivable USD - _TC",
			currency="USD", conversion_rate=50)
		# 20 USD of the invoice paid with 900 INR, a rate of 45 against the invoice's 50
		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank - _TC", bank_amount=900)
		pe.reference_no = "1"
		pe.reference_date = "2016-01-01"
		pe.paid_amount = 20
		pe.source_exchange_rate = 45
		pe.references[0].allocated_amount = 20
		pe.insert()

		self.assertEqual(pe.difference_amount, 100)

		pe.set_exchange_gain_loss(exchange_gain_loss_account="_Test Exchange Gain/Loss - _TC")
		pe.save()
		pe.submit()

		expected_gle = dict((d[0], d) for d in [
			["_Test Receivable USD - _TC", 0, 1000, si.name],
			["_Test Bank - _TC", 900, 0, None],
			["_Test Exchange Gain/Loss - _TC", 100.0, 0, None],
		])

		self.validate_gl_entries(pe.name, expected_gle)

		outstanding_amount = flt(frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"))
		self.assertEqual(outstanding_amount, 80)

	def test_payment_entry_retrieves_last_exchange_rate(self):
		from erpnext.setup.doctype.currency_exchange.test_currency_exchange import save_new_records, test_records

		save_new_records(test_records)

		pe = frappe.new_doc("Payment Entry")
		pe.payment_type = "Pay"
		pe.company = "_Test Company"
		pe.posting_date = "2016-01-10"
		pe.paid_from = "_Test Bank USD - _TC"
		pe.paid_to = "_Test Bank - _TC"
		pe.paid_amount = 100
		pe.received_amount = 100
		pe.reference_no = "3"
		pe.reference_date = "2016-01-10"
		pe.party_type = "Supplier"
		pe.party = "_Test Supplier USD"

		pe.setup_party_account_field()
		pe.set_missing_values()
		pe.set_exchange_rate()
		pe.set_amounts()

		self.assertEqual(
			pe.source_exchange_rate, 65.1,
			"{0} is not equal to {1}".format(pe.source_exchange_rate, 65.1),
		)

	def test_internal_transfer_usd_to_inr(self):
		pe = frappe.new_doc("Payment Entry")
		pe.payment_type = "Internal Transfer"
		pe.company = "_Test Company"
		pe.paid_from = "_Test Bank USD - _TC"
		pe.paid_to = "_Test Bank - _TC"
		pe.paid_amount = 100
		pe.source_exchange_rate = 50
		pe.received_amount = 4500
		pe.reference_no = "2"
		pe.reference_date = nowdate()

		pe.setup_party_account_field()
		pe.set_missing_values()
		pe.set_exchange_rate()
		pe.set_amounts()

		self.assertEqual(pe.difference_amount, 500)

		pe.append("deductions", {
			"account": "_Test Exchange Gain/Loss - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"amount": 500,
		})

		pe.insert()
		pe.submit()

		expected_gle = dict((d[0], d) for d in [
			["_Test Bank USD - _TC", 0, 5000, None],
			["_Test Bank - _TC", 4500, 0, None],
			["_Test Exchange Gain/Loss - _TC", 500.0, 0, None],
		])

		self.validate_gl_entries(pe.name, expected_gle)

	def test_payment_against_negative_sales_invoice(self):
		pe1 = frappe.new_doc("Payment Entry")
		pe1.payment_type = "Pay"
		pe1.company = "_Test Company"
		pe1.party_type = "Customer"
		pe1.party = "_Test Customer"
		pe1.paid_from = "_Test Cash - _TC"
		pe1.paid_amount = 100
		pe1.received_amount = 100

		self.assertRaises(InvalidPaymentEntry, pe1.validate)

		si1 = create_sales_invoice()

		# create full payment entry against si1
		pe2 = get_payment_entry("Sales Invoice", si1.name, bank_account="_Test Cash - _TC")
		pe2.insert()
		pe2.submit()

		# create return entry against si1
		create_sales_invoice(is_return=1, return_against=si1.name, qty=-1)
		si1_outstanding = frappe.db.get_value("Sales Invoice", si1.name, "outstanding_amount")
		self.assertEqual(si1_outstanding, -100)

		# pay more than outstanding against si1
		pe3 = get_payment_entry("Sales Invoice", si1.name, bank_account="_Test Cash - _TC")
		pe3.paid_amount = pe3.received_amount = 300
		self.assertRaises(InvalidPaymentEntry, pe3.validate)

		# pay negative outstanding against si1
		pe3.paid_to = "Debtors - _TC"
		pe3.paid_amount = pe3.received_amount = 100

		pe3.insert()
		pe3.submit()

		expected_gle = dict((d[0], d) for d in [
			["Debtors - _TC", 100, 0, si1.name],
			["_Test Cash - _TC", 0, 100, None],
		])

		self.validate_gl_entries(pe3.name, expected_gle)

		outstanding_amount = flt(frappe.db.get_value("Sales Invoice", si1.name, "outstanding_amount"))
		self.assertEqual(outstanding_amount, 0)

		pe3.cancel()
		self.assertFalse(self.get_gle(pe3.name))

		outstanding_amount = flt(frappe.db.get_value("Sales Invoice", si1.name, "outstanding_amount"))
		self.assertEqual(outstanding_amount, -100)

	def validate_gl_entries(self, voucher_no, expected_gle):
		gl_entries = self.get_gle(voucher_no)

		self.assertTrue(gl_entries)

		for gle in gl_entries:
			self.assertEqual(expected_gle[gle.account][0], gle.account)
			self.assertEqual(expected_gle[gle.account][1], gle.debit)
			self.assertEqual(expected_gle[gle.account][2], gle.credit)
			self.assertEqual(expected_gle[gle.account][3], gle.against_voucher)

	def get_gle(self, voucher_no):
		return frappe.db.sql("""select account, debit, credit, against_voucher
			from `tabGL Entry` where voucher_type='Payment Entry' and voucher_no=%s
			order by account asc""", voucher_no, as_dict=1)

	def test_payment_entry_write_off_difference(self):
		si = create_sales_invoice()
		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Cash - _TC")
		pe.reference_no = "1"
		pe.reference_date = "2016-01-01"
		pe.received_amount = pe.paid_amount = 110
		pe.insert()

		self.assertEqual(pe.unallocated_amount, 10)

		pe.received_amount = pe.paid_amount = 95
		pe.append("deductions", {
			"account": "_Test Write Off - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"amount": 5,
		})
		pe.save()

		self.assertEqual(pe.unallocated_amount, 0)
		self.assertEqual(pe.difference_amount, 0)

		pe.submit()

		expected_gle = dict((d[0], d) for d in [
			["Debtors - _TC", 0, 100, si.name],
			["_Test Cash - _TC", 95, 0, None],
			["_Test Write Off - _TC", 5, 0, None],
		])

		self.validate_gl_entries(pe.name, expected_gle)

	def test_unallocated_amount_at_another_exchange_rate(self):
		# invoice of 100 USD at 50, paid with 120 USD at 62.9
		si = create_sales_invoice(customer="_Test Customer USD", debit_to="_Test Receivable USD - _TC",
			currency="USD", conversion_rate=50)
		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank USD - _TC")
		pe.reference_no = "1"
		pe.reference_date = "2016-01-01"
		pe.source_exchange_rate = 62.9
		pe.target_exchange_rate = 62.9
		pe.paid_amount = pe.received_amount = 120
		pe.set_amounts()

		# the overpayment in USD, not the exchange difference
		self.assertEqual(pe.total_allocated_amount, 100)
		self.assertEqual(pe.unallocated_amount, 20)
		self.assertEqual(pe.difference_amount, -1290)

		pe.set_exchange_gain_loss(exchange_gain_loss_account="_Test Exchange Gain/Loss - _TC")
		self.assertEqual(pe.difference_amount, 0)
		pe.save()
		pe.submit()

		gl_entries = [(d.account, d.debit, d.credit, d.against_voucher) for d in self.get_gle(pe.name)]
		self.assertEqual(sorted(gl_entries, key=str), sorted([
			("_Test Bank USD - _TC", 7548, 0, None),
			("_Test Exchange Gain/Loss - _TC", 0, 1290, None),
			("_Test Receivable USD - _TC", 0, 5000, si.name),
			("_Test Receivable USD - _TC", 0, 1258, None),
		], key=str))

	def test_payment_entry_without_exchange_rate_on_record(self):
		si = create_sales_invoice(customer="_Test Customer USD", debit_to="_Test Receivable USD - _TC",
			currency="USD", conversion_rate=50)

		with patch("erpnext.accounts.doctype.payment_entry.payment_entry.get_exchange_rate", return_value=0):
			pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank USD - _TC")

		self.assertEqual(pe.source_exchange_rate, 0)
		self.assertEqual(pe.unallocated_amount, 0)

		pe.append("deductions", {
			"account": "_Test Write Off - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"amount": 500,
		})
		pe.set_amounts()
		self.assertEqual(pe.unallocated_amount, 0)

		# once the user enters the rate, the deduction counts in the party's currency
		pe.source_exchange_rate = pe.target_exchange_rate = 50
		pe.set_amounts()
		self.assertEqual(pe.unallocated_amount, 10)

	def test_advance_against_order_at_another_exchange_rate(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

		# order of 100 USD at 50, advance of 100 USD at 62.9
		so = make_sales_order(customer="_Test Customer USD", currency="USD", qty=1, rate=100, do_not_save=True)
		so.conversion_rate = 50
		so.insert()
		so.submit()

		pe = get_payment_entry("Sales Order", so.name, bank_account="_Test Bank USD - _TC")
		pe.reference_no = "1"
		pe.reference_date = "2016-01-01"
		pe.source_exchange_rate = pe.target_exchange_rate = 62.9
		pe.insert()

		# the advance is at the payment's rate, with no exchange difference yet
		self.assertEqual(pe.references[0].exchange_rate, 62.9)
		self.assertEqual(pe.unallocated_amount, 0)
		self.assertEqual(pe.difference_amount, 0)
		self.assertFalse(pe.deductions)
		pe.submit()

		# the invoice at the order's rate takes the advance, and the exchange gain is booked once
		si = make_sales_invoice(so.name)
		si.conversion_rate = 50
		si.set_advances()
		for row in list(si.advances):
			if row.reference_name != pe.name:
				si.remove(row)
		si.insert()
		si.submit()

		self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"), 0)

		# the reconciliation journal entry books to the company's exchange gain/loss account
		jv = frappe.db.get_value("Journal Entry Account", {"reference_name": si.name, "parenttype": "Journal Entry"}, "parent")
		exchange_gain_loss_account = frappe.get_cached_value("Company", si.company, "exchange_gain_loss_account")
		exchange_gain = frappe.db.sql("""
			select sum(credit - debit) from `tabGL Entry`
			where account = %s and voucher_no in (%s, %s, %s)
		""", (exchange_gain_loss_account, pe.name, si.name, jv))[0][0]
		self.assertEqual(exchange_gain, 1290)

		# the reposted payment still balances
		pe.reload()
		self.assertEqual(pe.difference_amount, 0)
		self.assertFalse(pe.deductions)

	def test_exchange_gain_loss_set_twice(self):
		si = create_sales_invoice(customer="_Test Customer USD", debit_to="_Test Receivable USD - _TC",
			currency="USD", conversion_rate=50)
		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank USD - _TC")
		pe.source_exchange_rate = pe.target_exchange_rate = 62.9
		pe.set_amounts()

		for _i in range(2):
			pe.set_exchange_gain_loss(exchange_gain_loss_account="_Test Exchange Gain/Loss - _TC")
			self.assertEqual([(d.account, d.amount) for d in pe.deductions], [("_Test Exchange Gain/Loss - _TC", -1290)])
			self.assertEqual(pe.difference_amount, 0)

		# Back at the invoice's rate, there's nothing to book and the row goes
		pe.source_exchange_rate = pe.target_exchange_rate = 50
		pe.set_amounts()
		pe.set_exchange_gain_loss(exchange_gain_loss_account="_Test Exchange Gain/Loss - _TC")
		self.assertEqual((pe.deductions, pe.difference_amount), ([], 0))

	def test_payment_entry_exchange_gain_loss(self):
		si = create_sales_invoice(customer="_Test Customer USD", debit_to="_Test Receivable USD - _TC",
			currency="USD", conversion_rate=50)
		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank USD - _TC")
		pe.reference_no = "1"
		pe.reference_date = "2016-01-01"
		# both accounts are in USD, so both are at the payment's rate
		pe.source_exchange_rate = 55
		pe.target_exchange_rate = 55

		pe.append("deductions", {
			"account": "_Test Exchange Gain/Loss - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"amount": -500,
		})
		pe.save()

		self.assertEqual(pe.unallocated_amount, 0)
		self.assertEqual(pe.difference_amount, 0)

		pe.submit()

		expected_gle = dict((d[0], d) for d in [
			["_Test Receivable USD - _TC", 0, 5000, si.name],
			["_Test Bank USD - _TC", 5500, 0, None],
			["_Test Exchange Gain/Loss - _TC", 0, 500, None],
		])

		self.validate_gl_entries(pe.name, expected_gle)

		outstanding_amount = flt(frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"))
		self.assertEqual(outstanding_amount, 0)

	@change_settings("Accounts Settings", {"allow_cost_center_in_entry_of_bs_account": 1})
	def test_payment_entry_against_sales_invoice_with_cost_centre(self):
		from erpnext.accounts.doctype.cost_center.test_cost_center import create_cost_center
		cost_center = "_Test Cost Center for BS Account - _TC"
		create_cost_center(cost_center_name="_Test Cost Center for BS Account", company="_Test Company")

		si = create_sales_invoice_against_cost_center(cost_center=cost_center, debit_to="Debtors - _TC")

		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank - _TC")
		self.assertEqual(pe.cost_center, si.cost_center)

		pe.reference_no = "112211-1"
		pe.reference_date = nowdate()
		pe.paid_to = "_Test Bank - _TC"
		pe.paid_amount = si.grand_total
		pe.insert()
		pe.submit()

		expected_values = {
			"_Test Bank - _TC": {
				"cost_center": cost_center,
			},
			"Debtors - _TC": {
				"cost_center": cost_center,
			},
		}

		gl_entries = frappe.db.sql("""select account, cost_center, account_currency, debit, credit,
			debit_in_account_currency, credit_in_account_currency
			from `tabGL Entry` where voucher_type='Payment Entry' and voucher_no=%s
			order by account asc""", pe.name, as_dict=1)

		self.assertTrue(gl_entries)

		for gle in gl_entries:
			self.assertEqual(expected_values[gle.account]["cost_center"], gle.cost_center)

	@change_settings("Accounts Settings", {"allow_cost_center_in_entry_of_bs_account": 1})
	def test_payment_entry_against_purchase_invoice_with_cost_center(self):
		from erpnext.accounts.doctype.cost_center.test_cost_center import create_cost_center
		cost_center = "_Test Cost Center for BS Account - _TC"
		create_cost_center(cost_center_name="_Test Cost Center for BS Account", company="_Test Company")

		pi = make_purchase_invoice_against_cost_center(cost_center=cost_center, credit_to="Creditors - _TC")

		pe = get_payment_entry("Purchase Invoice", pi.name, bank_account="_Test Bank - _TC")
		self.assertEqual(pe.cost_center, pi.cost_center)

		pe.reference_no = "112222-1"
		pe.reference_date = nowdate()
		pe.paid_from = "_Test Bank - _TC"
		pe.paid_amount = pi.grand_total
		pe.insert()
		pe.submit()

		expected_values = {
			"_Test Bank - _TC": {
				"cost_center": cost_center,
			},
			"Creditors - _TC": {
				"cost_center": cost_center,
			},
		}

		gl_entries = frappe.db.sql("""select account, cost_center, account_currency, debit, credit,
			debit_in_account_currency, credit_in_account_currency
			from `tabGL Entry` where voucher_type='Payment Entry' and voucher_no=%s
			order by account asc""", pe.name, as_dict=1)

		self.assertTrue(gl_entries)

		for gle in gl_entries:
			self.assertEqual(expected_values[gle.account]["cost_center"], gle.cost_center)

	def test_payment_entry_account_and_party_balance_with_cost_center(self):
		from erpnext.accounts.doctype.cost_center.test_cost_center import create_cost_center
		from erpnext.accounts.utils import get_balance_on
		cost_center = "_Test Cost Center for BS Account - _TC"
		create_cost_center(cost_center_name="_Test Cost Center for BS Account", company="_Test Company")

		si = create_sales_invoice_against_cost_center(cost_center=cost_center, debit_to="Debtors - _TC")

		account_balance = get_balance_on(account="_Test Bank - _TC", cost_center=si.cost_center)
		party_balance = get_balance_on(party_type="Customer", party=si.customer, cost_center=si.cost_center)
		party_account_balance = get_balance_on(si.debit_to, cost_center=si.cost_center)

		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank - _TC")
		pe.reference_no = "112211-1"
		pe.reference_date = nowdate()
		pe.paid_to = "_Test Bank - _TC"
		pe.paid_amount = si.grand_total
		pe.insert()
		pe.submit()

		expected_account_balance = account_balance + si.grand_total
		expected_party_balance = party_balance - si.grand_total
		expected_party_account_balance = party_account_balance - si.grand_total

		account_balance = get_balance_on(account=pe.paid_to, cost_center=pe.cost_center)
		party_balance = get_balance_on(party_type="Customer", party=pe.party, cost_center=pe.cost_center)
		party_account_balance = get_balance_on(account=pe.paid_from, cost_center=pe.cost_center)

		self.assertEqual(pe.cost_center, si.cost_center)
		self.assertEqual(expected_account_balance, account_balance)
		self.assertEqual(expected_party_balance, party_balance)
		self.assertEqual(expected_party_account_balance, party_account_balance)


class TestPaymentEntryTaxesAndReferences(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_payment_entry")
		self.addCleanup(frappe.db.rollback, save_point="before_test_payment_entry")

	def test_payment_taxes(self):
		pe = make_receive_payment_entry(1000, taxes=[
			{"charge_type": "On Paid Amount", "account_head": "_Test Account VAT - _TC", "rate": 10},
			{"charge_type": "On Previous Row Amount", "row_id": 1, "account_head": "_Test Account Service Tax - _TC", "rate": 50},
			{"charge_type": "Actual", "account_head": "_Test Write Off - _TC", "tax_amount": 20, "add_deduct_tax": "Deduct"},
		])
		self.assertEqual([(d.tax_amount, d.total) for d in pe.taxes], [(100, 1100), (50, 1150), (-20, 1130)])
		self.assertEqual(pe.total_taxes_and_charges, 130)
		self.assertEqual((pe.paid_amount_before_tax, pe.paid_amount_after_tax), (1000, 1130))

		# Submitting calculates again: the deducted charge stays deducted
		pe.submit()
		self.assertEqual([d.tax_amount for d in pe.taxes], [100, 50, -20])
		self.assertEqual(pe.paid_amount_after_tax, 1130)

		self.assertEqual(get_gl_entries(pe), {
			"Debtors - _TC": (0, 1000),
			"_Test Cash - _TC": (1130, 0),
			"_Test Account VAT - _TC": (0, 100),
			"_Test Account Service Tax - _TC": (0, 50),
			"_Test Write Off - _TC": (20, 0),
		})

	def test_negative_actual_charge(self):
		# An added charge entered negative keeps its sign when calculated again
		pe = make_receive_payment_entry(1000, taxes=[
			{"charge_type": "Actual", "account_head": "_Test Write Off - _TC", "tax_amount": -50},
		], submit=True)
		self.assertEqual((pe.taxes[0].tax_amount, pe.paid_amount_after_tax), (-50, 950))
		self.assertEqual(get_gl_entries(pe)["_Test Write Off - _TC"], (50, 0))

	def test_deducted_payment_taxes(self):
		# Tax the customer withholds: less in the bank, and the tax on the debit side
		receipt = make_receive_payment_entry(1000, taxes=[
			{"charge_type": "On Paid Amount", "account_head": "_Test Account VAT - _TC", "rate": 10, "add_deduct_tax": "Deduct"},
		], submit=True)
		self.assertEqual((receipt.taxes[0].tax_amount, receipt.paid_amount_after_tax), (-100, 900))
		self.assertEqual(get_gl_entries(receipt), {
			"Debtors - _TC": (0, 1000),
			"_Test Cash - _TC": (900, 0),
			"_Test Account VAT - _TC": (100, 0),
		})

		# Included in the amount received: the customer is credited before the deduction
		receipt = make_receive_payment_entry(900, taxes=[
			{"charge_type": "On Paid Amount", "account_head": "_Test Account VAT - _TC", "rate": 10, "add_deduct_tax": "Deduct",
				"included_in_paid_amount": 1},
		], submit=True)
		self.assertEqual((receipt.paid_amount_before_tax, receipt.difference_amount), (1000, 0))
		self.assertEqual(get_gl_entries(receipt), {
			"Debtors - _TC": (0, 1000),
			"_Test Cash - _TC": (900, 0),
			"_Test Account VAT - _TC": (100, 0),
		})

		# Tax withheld from a supplier: less paid from the bank, and the tax on the credit side
		payment = make_receive_payment_entry(100, taxes=[
			{"charge_type": "On Paid Amount", "account_head": "_Test Account VAT - _TC", "rate": 10, "add_deduct_tax": "Deduct"},
		], payment_type="Pay", party_type="Supplier", party="_Test Supplier", paid_from="_Test Cash - _TC",
			paid_to="Creditors - _TC", submit=True)
		self.assertEqual((payment.taxes[0].tax_amount, payment.received_amount_after_tax), (-10, 90))
		self.assertEqual(get_gl_entries(payment), {
			"Creditors - _TC": (100, 0),
			"_Test Cash - _TC": (0, 90),
			"_Test Account VAT - _TC": (0, 10),
		})

	def test_payment_taxes_included_in_paid_amount(self):
		pe = make_receive_payment_entry(1100, taxes=[
			{"charge_type": "On Paid Amount", "account_head": "_Test Account VAT - _TC", "rate": 10, "included_in_paid_amount": 1},
		])
		self.assertEqual((pe.paid_amount_before_tax, pe.taxes[0].tax_amount, pe.paid_amount_after_tax), (1000, 100, 1100))

		# Actual charges can't be included, and neither can a row whose referred row isn't
		for taxes in (
			[{"charge_type": "Actual", "account_head": "_Test Account VAT - _TC", "tax_amount": 10, "included_in_paid_amount": 1}],
			[
				{"charge_type": "On Paid Amount", "account_head": "_Test Account VAT - _TC", "rate": 10},
				{"charge_type": "On Previous Row Amount", "row_id": 1, "account_head": "_Test Account Service Tax - _TC",
					"rate": 10, "included_in_paid_amount": 1},
			],
			[{"charge_type": "On Previous Row Total", "account_head": "_Test Account VAT - _TC", "rate": 10}],
		):
			self.assertRaises(frappe.ValidationError, make_receive_payment_entry, 1000, taxes=taxes, submit=False)

	def test_payment_taxes_in_foreign_currency(self):
		# Received in USD at 50: the tax is in USD on the payment, in INR in its account
		pe = make_receive_payment_entry(100, taxes=[
			{"charge_type": "On Paid Amount", "account_head": "_Test Account VAT - _TC", "rate": 10},
		], party="_Test Customer USD", paid_from="_Test Receivable USD - _TC", paid_to="_Test Bank USD - _TC",
			source_exchange_rate=50, target_exchange_rate=50, submit=True)
		self.assertEqual((pe.taxes[0].tax_amount, pe.taxes[0].base_tax_amount), (10, 500))

		gl_entries = frappe.get_all("GL Entry", filters={"voucher_type": "Payment Entry", "voucher_no": pe.name},
			fields=["account", {"SUM": "debit", "as": "debit"}, {"SUM": "credit", "as": "credit"},
				{"SUM": "debit_in_account_currency", "as": "debit_in_account_currency"},
				{"SUM": "credit_in_account_currency", "as": "credit_in_account_currency"}],
			group_by="account")
		self.assertEqual(
			{d.account: (d.debit, d.credit, d.debit_in_account_currency, d.credit_in_account_currency) for d in gl_entries},
			{
				"_Test Receivable USD - _TC": (0, 5000, 0, 100),
				"_Test Bank USD - _TC": (5500, 0, 110, 0),
				"_Test Account VAT - _TC": (0, 500, 0, 500),
			},
		)

	def test_payment_taxes_from_template(self):
		template = frappe.get_doc({
			"doctype": "Sales Taxes and Charges Template",
			"title": "_Test Payment Entry Taxes",
			"company": "_Test Company",
			"taxes": [{
				"charge_type": "On Net Total",
				"account_head": "_Test Account VAT - _TC",
				"description": "VAT",
				"rate": 5,
			}],
		}).insert()

		pe = make_receive_payment_entry(1000, sales_taxes_and_charges_template=template.name, save=False)
		pe.append_taxes_from_master()
		self.assertEqual([(d.charge_type, d.add_deduct_tax, d.rate) for d in pe.taxes], [("On Paid Amount", "Add", 5)])
		pe.insert()
		self.assertEqual(pe.total_taxes_and_charges, 50)

		# A supplier payment uses the purchase template, and an employee none
		pe.party_type = "Supplier"
		self.assertEqual(pe.get_taxes_and_charges_template_field(), "purchase_taxes_and_charges_template")
		pe.party_type = "Employee"
		pe.set_taxes_and_charges()
		self.assertEqual(pe.taxes, [])

	def test_get_outstanding_reference_documents(self):
		si = create_sales_invoice(rate=500, qty=1)
		so = make_sales_order(rate=300, qty=1)

		args = {
			"party_type": "Customer",
			"party": "_Test Customer",
			"party_account": "Debtors - _TC",
			"company": "_Test Company",
			"payment_type": "Receive",
		}

		vouchers = get_voucher_amounts(get_outstanding_reference_documents(args))
		self.assertEqual(vouchers.get(si.name), 500)
		self.assertNotIn(so.name, vouchers)

		vouchers = get_voucher_amounts(get_outstanding_reference_documents(frappe.as_json({**args, "include_orders": 1})))
		self.assertEqual((vouchers.get(si.name), vouchers.get(so.name)), (500, 300))

		# Only orders
		vouchers = get_voucher_amounts(get_outstanding_reference_documents({**args, "include_orders": 1, "voucher_type": "Sales Order"}))
		self.assertNotIn(si.name, vouchers)
		self.assertEqual(vouchers.get(so.name), 300)

		# A refund lists only negative outstanding, and no orders
		credit_note = create_sales_invoice(rate=200, qty=-1, is_return=1)
		vouchers = get_voucher_amounts(get_outstanding_reference_documents({**args, "payment_type": "Pay", "include_orders": 1}))
		self.assertEqual(vouchers.get(credit_note.name), -200)
		self.assertNotIn(si.name, vouchers)
		self.assertNotIn(so.name, vouchers)

		self.assertEqual(get_outstanding_reference_documents({**args, "party": None}), [])

	def test_outstanding_orders_for_supplier_payments(self):
		old_order = create_purchase_order(qty=1, rate=300, transaction_date=add_days(nowdate(), -10))
		new_order = create_purchase_order(qty=1, rate=800)

		# An advance comes off the order's outstanding amount
		advance = get_payment_entry("Purchase Order", new_order.name, bank_account="_Test Cash - _TC")
		advance.paid_amount = advance.received_amount = 300
		advance.references[0].allocated_amount = 300
		advance.update({"reference_no": "1", "reference_date": nowdate()})
		advance.insert()
		advance.submit()

		args = {
			"party_type": "Supplier",
			"party": "_Test Supplier",
			"party_account": "Creditors - _TC",
			"company": "_Test Company",
			"payment_type": "Pay",
			"include_orders": 1,
			"voucher_type": "Purchase Order",
		}

		def get_orders(**filters):
			orders = get_voucher_amounts(get_outstanding_reference_documents({**args, **filters}))
			return {name: amount for name, amount in orders.items() if name in (old_order.name, new_order.name)}

		self.assertEqual(get_orders(), {old_order.name: 300, new_order.name: 500})
		self.assertEqual(get_orders(min_outstanding_amount=500), {new_order.name: 500})
		self.assertEqual(get_orders(max_outstanding_amount=300), {old_order.name: 300})
		self.assertEqual(get_orders(from_posting_date=nowdate()), {new_order.name: 500})
		self.assertEqual(get_orders(voucher_no=old_order.name), {old_order.name: 300})
		self.assertEqual(get_orders(voucher_type="Purchase Invoice"), {})

		# Nothing for a supplier on hold, or with payments on hold until a later date
		frappe.db.set_value("Supplier", "_Test Supplier", {"on_hold": 1, "hold_type": "All"})
		self.assertEqual(get_outstanding_reference_documents(args), [])
		frappe.db.set_value("Supplier", "_Test Supplier", {"hold_type": "Payments", "release_date": add_days(nowdate(), 1)})
		self.assertEqual(get_outstanding_reference_documents(args), [])
		frappe.db.set_value("Supplier", "_Test Supplier", "release_date", add_days(nowdate(), -1))
		self.assertEqual(get_orders(), {old_order.name: 300, new_order.name: 500})

	def test_references_required_by_mode_of_payment(self):
		mode_of_payment = frappe.get_doc({
			"doctype": "Mode of Payment",
			"mode_of_payment": "_Test Payment Entry Cheque",
			"type": "Cheque",
			"reference_no_mandatory": 1,
			"reference_date_mandatory": 1,
			"party_bank_mandatory": 1,
		}).insert()

		# Checked on submit
		pe = make_receive_payment_entry(100, mode_of_payment=mode_of_payment.name, reference_no=None, reference_date=None)
		self.assertRaisesRegex(frappe.ValidationError, "Reference No is mandatory for Mode of Payment", pe.submit)
		pe.reload()
		pe.reference_no = "1"
		self.assertRaisesRegex(frappe.ValidationError, "Reference Date is mandatory for Mode of Payment", pe.submit)
		pe.reload()
		pe.update({"reference_no": "1", "reference_date": nowdate()})
		self.assertRaisesRegex(frappe.ValidationError, "Party Bank is mandatory for Mode of Payment", pe.submit)
		pe.reload()
		pe.update({"reference_no": "1", "reference_date": nowdate()})
		pe.party_bank = frappe.get_doc({"doctype": "Bank", "bank_name": "_Test Payment Entry Bank"}).insert().name
		pe.submit()

		# A bank account always needs the reference
		pe = make_receive_payment_entry(100, paid_to="_Test Bank - _TC", reference_no=None)
		self.assertRaisesRegex(frappe.ValidationError, "Reference No is mandatory for Bank transaction", pe.submit)

	def test_refund_against_payment_entry(self):
		advance = make_receive_payment_entry(1000, submit=True)

		# The advance is a negative outstanding for a refund
		details = get_reference_details("Payment Entry", advance.name, "INR", "Customer", "_Test Customer", "Debtors - _TC", "Pay")
		self.assertEqual((details.total_amount, details.outstanding_amount), (-1000, -1000))

		refund = make_receive_payment_entry(400, payment_type="Pay", paid_from="_Test Cash - _TC", paid_to="Debtors - _TC",
			save=False)
		refund.append("references", {"reference_doctype": "Payment Entry", "reference_name": advance.name,
			"allocated_amount": -400})
		refund.insert()
		refund.submit()

		# The refund comes off the advance's unallocated amount, until cancelled
		advance.reload()
		self.assertEqual((advance.refund_amount, advance.unallocated_amount), (400, 600))
		refund.cancel()
		advance.reload()
		self.assertEqual((advance.refund_amount, advance.unallocated_amount), (0, 1000))

		# Only a payment the other way can be referenced, and not the payment itself
		other_receipt = make_receive_payment_entry(100, save=False)
		other_receipt.append("references", {"reference_doctype": "Payment Entry", "reference_name": advance.name,
			"allocated_amount": 100})
		self.assertRaisesRegex(frappe.ValidationError, "Can only Receive against Payment Entry of type Pay",
			other_receipt.insert)

		refund.reload()
		self.assertRaisesRegex(frappe.ValidationError, "Cannot reference same Payment Entry",
			refund.validate_reference_document_row, refund.references[0].update({"reference_name": refund.name}),
			refund)

	def test_get_party_details(self):
		details = get_party_details("_Test Company", "Customer", "_Test Customer", nowdate())
		self.assertEqual(details["party_account"], "Debtors - _TC")
		self.assertEqual(details["party_name"], "_Test Customer")
		self.assertEqual(details["party_account_currency"], "INR")

		self.assertRaises(frappe.ValidationError, get_party_details, "_Test Company", "Customer", "_Test Missing Customer", nowdate())


def make_receive_payment_entry(amount, taxes=None, save=True, submit=False, **args):
	pe = frappe.new_doc("Payment Entry")
	pe.update({
		"payment_type": "Receive",
		"company": "_Test Company",
		"posting_date": nowdate(),
		"party_type": "Customer",
		"party": "_Test Customer",
		"paid_from": "Debtors - _TC",
		"paid_to": "_Test Cash - _TC",
		"paid_amount": amount,
		"received_amount": amount,
		"source_exchange_rate": 1,
		"target_exchange_rate": 1,
		"reference_no": "1",
		"reference_date": nowdate(),
		**args,
	})
	for tax in taxes or []:
		pe.append("taxes", {"description": tax["account_head"], "add_deduct_tax": "Add", **tax})

	if save or submit:
		pe.insert()
	if submit:
		pe.submit()
	return pe


def get_gl_entries(doc):
	return {d.account: (d.debit, d.credit) for d in frappe.get_all("GL Entry", filters={
		"voucher_type": doc.doctype,
		"voucher_no": doc.name,
	}, fields=["account", {"SUM": "debit", "as": "debit"}, {"SUM": "credit", "as": "credit"}], group_by="account")}


def get_voucher_amounts(documents):
	return {d["voucher_no"]: d["outstanding_amount"] for d in documents}


def create_payment_terms_template():

	# with a Payment Term, the portion, amount type and due date come from the Payment Term. The percentages don't
	# add up to the total once rounded, so the last term takes the remaining amount
	create_payment_term("Basic Amount Receivable", credit_days=1, invoice_portion=84.746)
	create_payment_term("Tax Receivable", credit_days=2, payment_amount_type="Remaining Amount")

	if not frappe.db.exists("Payment Terms Template", "Test Receivable Template"):
		frappe.get_doc({
			"doctype": "Payment Terms Template",
			"template_name": "Test Receivable Template",
			"allocate_payment_based_on_payment_terms": 1,
			"terms": [{
				"doctype": "Payment Terms Template Detail",
				"payment_term": "Basic Amount Receivable",
				"invoice_portion": 84.746,
				"due_date_based_on": "Day(s) after invoice date",
				"credit_days": 1,
			},
			{
				"doctype": "Payment Terms Template Detail",
				"payment_term": "Tax Receivable",
				"invoice_portion": 15.254,
				"payment_amount_type": "Remaining Amount",
				"due_date_based_on": "Day(s) after invoice date",
				"credit_days": 2,
			}],
		}).insert()


def create_payment_term(name, credit_days=0, invoice_portion=0, payment_amount_type="Percentage"):
	values = {
		"due_date_based_on": "Day(s) after invoice date",
		"credit_days": credit_days,
		"invoice_portion": invoice_portion,
		"payment_amount_type": payment_amount_type,
	}
	if frappe.db.exists("Payment Term", name):
		frappe.db.set_value("Payment Term", name, values)
	else:
		frappe.get_doc({
			"doctype": "Payment Term",
			"payment_term_name": name,
			**values,
		}).insert()


def get_payments_user():
	email = "test_payments_user@example.com"
	if not frappe.db.exists("User", email):
		frappe.get_doc({
			"doctype": "User",
			"email": email,
			"first_name": "Test Payments User",
			"send_welcome_email": 0,
		}).insert(ignore_permissions=True)

	# Purchase User can read Accounts (needed by any Payment Entry) but not Sales Orders
	frappe.get_doc("User", email).add_roles("Payments User", "Purchase User")
	return email
