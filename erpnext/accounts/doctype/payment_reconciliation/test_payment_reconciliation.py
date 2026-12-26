# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from erpnext.accounts.doctype.payment_reconciliation.payment_reconciliation import (
	calculate_difference_amount,
	get_unreconciled_journal_entries,
	get_unreconciled_payment_entries,
	reconcile_payments_against_invoices,
)
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.utils import get_balance_on_voucher
from erpnext.tests.utils import get_user_without_roles


class TestPaymentReconciliation(FrappeTestCase):
	def setUp(self):
		self.customer = frappe.get_doc({
			"doctype": "Customer",
			"customer_name": frappe.generate_hash(length=10),
			"customer_group": "_Test Customer Group",
			"customer_type": "Individual",
			"territory": "_Test Territory",
		}).insert()
		# self.supplier = frappe.get_doc({
		# 	"doctype": "Supplier",
		# 	"supplier_name": frappe.generate_hash(length=10),
		# 	"supplier_group": "_Test Supplier Group"
		# }).insert()

	def test_reconcile_advance_journal_entries(self):
		self.assertFalse(get_unreconciled_journal_entries(self.customer.doctype, self.customer.name, "_Test Receivable - _TC",
			"Sales Order", against_all_orders=True))

		# Test records
		jv_simple = make_payment_jv(self.customer, 100)
		jv_multiple_rows = make_payment_jv(self.customer, 300, unallocated_rows=3)

		jv_half_returned = make_payment_jv(self.customer, 200)
		_jv_return = make_payment_jv(self.customer, 0, jv_half_returned.doctype, jv_half_returned.name, -100)

		jv_receivable_ = make_payment_jv(self.customer, -100)
		jv_half_allocated = make_payment_jv(self.customer, 100, jv_receivable_.doctype, jv_receivable_.name, 100)

		so = make_sales_order(self.customer)
		jv_against_so = make_payment_jv(self.customer, 100, so.doctype, so.name, 100)

		# Test get_advance_journal_entries
		advances = get_unreconciled_journal_entries(self.customer.doctype, self.customer.name, "_Test Receivable - _TC",
			"Sales Order", against_all_orders=True)
		advance_vouchers = {}
		for d in advances:
			advance_vouchers.setdefault(d.reference_name, [])
			advance_vouchers[d.reference_name].append(d)

		self.assertEqual(len(advance_vouchers[jv_simple.name]), 1)
		self.assertEqual(advance_vouchers[jv_simple.name][0].amount, 100)

		self.assertEqual(len(advance_vouchers[jv_multiple_rows.name]), 1)
		self.assertEqual(advance_vouchers[jv_multiple_rows.name][0].amount, 300)

		self.assertEqual(len(advance_vouchers[jv_half_returned.name]), 1)
		self.assertEqual(advance_vouchers[jv_half_returned.name][0].amount, 100)

		self.assertEqual(len(advance_vouchers[jv_half_allocated.name]), 1)
		self.assertEqual(advance_vouchers[jv_half_allocated.name][0].amount, 100)

		self.assertEqual(len(advance_vouchers[jv_against_so.name]), 2)
		self.assertEqual(advance_vouchers[jv_against_so.name][0].amount, 100)
		self.assertEqual(advance_vouchers[jv_against_so.name][0].reference_row, jv_against_so.accounts[2].name)
		self.assertEqual(advance_vouchers[jv_against_so.name][1].amount, 100)

		# Test reconcile_against_document
		jv_receivable = make_payment_jv(self.customer, -5000)

		# Full allocation
		lst = [frappe._dict({
			"voucher_type": jv_simple.doctype,
			"voucher_no": jv_simple.name,
			"voucher_detail_no": None,
			"against_voucher_type": jv_receivable.doctype,
			"against_voucher": jv_receivable.name,
			"account": "_Test Receivable - _TC",
			"party_type": "Customer",
			"party": self.customer.name,
			"dr_or_cr": "credit_in_account_currency",
			"unreconciled_amount": 100,
			"allocated_amount": 100,
		})]
		reconcile_payments_against_invoices(lst)
		self.assertEqual(get_balance_on_voucher(jv_receivable.doctype, jv_receivable.name, "Customer", self.customer.name, "_Test Receivable - _TC"),
			4900)
		self.assertTrue(frappe.db.sql("""select name from `tabJournal Entry Account`
			where name=%s and reference_name=%s and credit_in_account_currency=%s and docstatus=1
		""", [jv_simple.accounts[1].name, jv_receivable.name, 100]))

		# Multiple row partial allocation
		lst = [frappe._dict({
			"voucher_type": jv_multiple_rows.doctype,
			"voucher_no": jv_multiple_rows.name,
			"voucher_detail_no": None,
			"against_voucher_type": jv_receivable.doctype,
			"against_voucher": jv_receivable.name,
			"account": "_Test Receivable - _TC",
			"party_type": "Customer",
			"party": self.customer.name,
			"dr_or_cr": "credit_in_account_currency",
			"unreconciled_amount": 300,
			"allocated_amount": 230,
		})]
		reconcile_payments_against_invoices(lst)
		self.assertEqual(get_balance_on_voucher(jv_receivable.doctype, jv_receivable.name, "Customer", self.customer.name, "_Test Receivable - _TC"),
			4670)
		self.assertTrue(frappe.db.sql("""select count(*) from `tabJournal Entry Account`
			where parent=%s and reference_name=%s and party_type='Customer' and party=%s and account='_Test Receivable - _TC'
			and credit_in_account_currency=%s and docstatus=1
			having count(*) = 2
		""", [jv_multiple_rows.name, jv_receivable.name, self.customer.name, 100]))
		self.assertTrue(frappe.db.sql("""select name from `tabJournal Entry Account`
			where parent=%s and reference_name=%s and party_type='Customer' and party=%s and account='_Test Receivable - _TC'
			and credit_in_account_currency=%s and docstatus=1
		""", [jv_multiple_rows.name, jv_receivable.name, self.customer.name, 30]))
		self.assertTrue(frappe.db.sql("""select name from `tabJournal Entry Account`
			where parent=%s and party_type='Customer' and party=%s and ifnull(reference_name, '') = ''
			and account='_Test Receivable - _TC' and credit_in_account_currency=%s and docstatus=1
		""", [jv_multiple_rows.name, self.customer.name, 70]))

		# Attempt to over allocate a partially returned/knocked-off jv
		lst = [frappe._dict({
			"voucher_type": jv_half_returned.doctype,
			"voucher_no": jv_half_returned.name,
			"voucher_detail_no": None,
			"against_voucher_type": jv_receivable.doctype,
			"against_voucher": jv_receivable.name,
			"account": "_Test Receivable - _TC",
			"party_type": "Customer",
			"party": self.customer.name,
			"dr_or_cr": "credit_in_account_currency",
			"unreconciled_amount": 200,
			"allocated_amount": 200,
		})]
		self.assertRaises(frappe.ValidationError, reconcile_payments_against_invoices, lst)

		# Attempt to over allocate a partially allocated jv
		lst = [frappe._dict({
			"voucher_type": jv_half_allocated.doctype,
			"voucher_no": jv_half_allocated.name,
			"voucher_detail_no": None,
			"against_voucher_type": jv_receivable.doctype,
			"against_voucher": jv_receivable.name,
			"account": "_Test Receivable - _TC",
			"party_type": "Customer",
			"party": self.customer.name,
			"dr_or_cr": "credit_in_account_currency",
			"unreconciled_amount": 200,
			"allocated_amount": 200,
		})]
		self.assertRaises(frappe.ValidationError, reconcile_payments_against_invoices, lst)

		# Sales Order advance reallocation
		lst = [frappe._dict({
			"voucher_type": jv_against_so.doctype,
			"voucher_no": jv_against_so.name,
			"voucher_detail_no": jv_against_so.accounts[2].name,
			"against_voucher_type": jv_receivable.doctype,
			"against_voucher": jv_receivable.name,
			"account": "_Test Receivable - _TC",
			"party_type": "Customer",
			"party": self.customer.name,
			"dr_or_cr": "credit_in_account_currency",
			"unreconciled_amount": 100,
			"allocated_amount": 100,
		})]
		reconcile_payments_against_invoices(lst)
		self.assertEqual(get_balance_on_voucher(jv_receivable.doctype, jv_receivable.name, "Customer", self.customer.name, "_Test Receivable - _TC"),
			4570)
		self.assertEqual(get_balance_on_voucher(so.doctype, so.name, "Customer", self.customer.name, "_Test Receivable - _TC"),
			0)
		# the order's advance paid still counts advances made against it and reallocated
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "advance_paid"),
			100)
		self.assertTrue(frappe.db.sql("""select name from `tabJournal Entry Account`
			where name=%s and reference_name=%s and credit_in_account_currency=%s and docstatus=1
		""", [jv_against_so.accounts[2].name, jv_receivable.name, 100]))

		# Test get_advance_payment_entries after reconciliation
		advances = get_unreconciled_journal_entries(self.customer.doctype, self.customer.name, "_Test Receivable - _TC",
			"Sales Order", against_all_orders=True)
		advance_vouchers = {}
		for d in advances:
			advance_vouchers.setdefault(d.reference_name, [])
			advance_vouchers[d.reference_name].append(d)

		self.assertFalse(advance_vouchers.get(jv_simple.name))

		self.assertEqual(len(advance_vouchers[jv_multiple_rows.name]), 1)
		self.assertEqual(advance_vouchers[jv_multiple_rows.name][0].amount, 70)

		self.assertEqual(len(advance_vouchers[jv_against_so.name]), 1)
		self.assertEqual(advance_vouchers[jv_against_so.name][0].amount, 100)

	def test_reconcile_advance_payment_entries(self):
		self.assertFalse(get_unreconciled_payment_entries(self.customer.doctype, self.customer.name, "_Test Receivable - _TC",
			order_doctype="Sales Order", against_all_orders=True))

		# Test records
		jv_receivable_ = make_payment_jv(self.customer, -100)

		so = make_sales_order(self.customer)
		pe_against_so = make_payment_entry(self.customer, 100, so.doctype, so.name, 100)
		pe_unallocated = make_payment_entry(self.customer, 100)
		pe_half_allocated = make_payment_entry(self.customer, 100, jv_receivable_.doctype, jv_receivable_.name, 100)

		# Test get_advance_payment_entries
		advances = get_unreconciled_payment_entries(self.customer.doctype, self.customer.name, "_Test Receivable - _TC",
			order_doctype="Sales Order", against_all_orders=True)
		advance_vouchers = {}
		for d in advances:
			advance_vouchers.setdefault(d.reference_name, [])
			advance_vouchers[d.reference_name].append(d)

		self.assertEqual(len(advance_vouchers[pe_against_so.name]), 2)
		self.assertEqual(advance_vouchers[pe_against_so.name][0].reference_row, pe_against_so.references[0].name)
		self.assertEqual(advance_vouchers[pe_against_so.name][0].amount, 100)
		self.assertEqual(advance_vouchers[pe_against_so.name][1].amount, 100)

		self.assertEqual(len(advance_vouchers[pe_unallocated.name]), 1)
		self.assertEqual(advance_vouchers[pe_unallocated.name][0].amount, 100)

		self.assertEqual(len(advance_vouchers[pe_half_allocated.name]), 1)
		self.assertEqual(advance_vouchers[pe_half_allocated.name][0].amount, 100)

		# Test reconcile_against_document
		jv_receivable = make_payment_jv(self.customer, -5000)

		# Full allocation
		lst = [frappe._dict({
			"voucher_type": pe_unallocated.doctype,
			"voucher_no": pe_unallocated.name,
			"voucher_detail_no": None,
			"against_voucher_type": jv_receivable.doctype,
			"against_voucher": jv_receivable.name,
			"account": "_Test Receivable - _TC",
			"party_type": "Customer",
			"party": self.customer.name,
			"dr_or_cr": "credit_in_account_currency",
			"unreconciled_amount": 100,
			"allocated_amount": 100,
		})]
		reconcile_payments_against_invoices(lst)
		self.assertEqual(get_balance_on_voucher(jv_receivable.doctype, jv_receivable.name, "Customer", self.customer.name, "_Test Receivable - _TC"),
			4900)
		self.assertTrue(frappe.db.sql("""select name from `tabPayment Entry Reference`
			where parent=%s and reference_name=%s and allocated_amount=%s and docstatus=1
		""", [pe_unallocated.name, jv_receivable.name, 100]))
		self.assertEqual(frappe.get_value("Payment Entry", pe_unallocated.name, "unallocated_amount"), 0)

		# Attempt to over allocate a partially allocated pe
		lst = [frappe._dict({
			"voucher_type": pe_half_allocated.doctype,
			"voucher_no": pe_half_allocated.name,
			"voucher_detail_no": None,
			"against_voucher_type": jv_receivable.doctype,
			"against_voucher": jv_receivable.name,
			"account": "_Test Receivable - _TC",
			"party_type": "Customer",
			"party": self.customer.name,
			"dr_or_cr": "credit_in_account_currency",
			"unreconciled_amount": 200,
			"allocated_amount": 200,
		})]
		self.assertRaises(frappe.ValidationError, reconcile_payments_against_invoices, lst)

		# Sales Order advance reallocation
		lst = [frappe._dict({
			"voucher_type": pe_against_so.doctype,
			"voucher_no": pe_against_so.name,
			"voucher_detail_no": pe_against_so.references[0].name,
			"against_voucher_type": jv_receivable.doctype,
			"against_voucher": jv_receivable.name,
			"account": "_Test Receivable - _TC",
			"party_type": "Customer",
			"party": self.customer.name,
			"dr_or_cr": "credit_in_account_currency",
			"unreconciled_amount": 100,
			"allocated_amount": 100,
		})]
		reconcile_payments_against_invoices(lst)
		self.assertEqual(get_balance_on_voucher(jv_receivable.doctype, jv_receivable.name, "Customer", self.customer.name, "_Test Receivable - _TC"),
			4800)
		self.assertEqual(get_balance_on_voucher(so.doctype, so.name, "Customer", self.customer.name, "_Test Receivable - _TC"),
			0)
		# the order's advance paid still counts advances made against it and reallocated
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "advance_paid"),
			100)
		self.assertTrue(frappe.db.sql("""select name from `tabPayment Entry Reference`
			where parent=%s and reference_name=%s and allocated_amount=%s and docstatus=1
		""", [pe_unallocated.name, jv_receivable.name, 100]))
		self.assertEqual(frappe.get_value("Payment Entry", pe_against_so.name, "unallocated_amount"), 100)

		# Test get_advance_payment_entries after reconciliation
		advances = get_unreconciled_payment_entries(self.customer.doctype, self.customer.name, "_Test Receivable - _TC",
			order_doctype="Sales Order", against_all_orders=True)
		advance_vouchers = {}
		for d in advances:
			advance_vouchers.setdefault(d.reference_name, [])
			advance_vouchers[d.reference_name].append(d)

		self.assertFalse(advance_vouchers.get(pe_unallocated.name))
		self.assertEqual(len(advance_vouchers[pe_against_so.name]), 1)
		self.assertEqual(advance_vouchers[pe_against_so.name][0].amount, 100)

	def test_reconcile_permission(self):
		payment_reconciliation = frappe.get_doc("Payment Reconciliation")
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, payment_reconciliation.reconcile)


def make_payment_entry(party, unallocated_amount, against_dt=None, against_dn=None, against_amount=None):
	doc = frappe.new_doc("Payment Entry")
	doc.company = "_Test Company"
	doc.party_type = party.doctype
	doc.party = party.name
	doc.party_account = "_Test Payable - _TC" if doc.party_type == "Supplier" else "_Test Receivable - _TC"
	doc.payment_type = "Pay" if doc.party_type == "Supplier" else "Receive"
	doc.paid_from = "_Test Bank - _TC" if doc.party_type == "Supplier" else doc.party_account
	doc.paid_to = doc.party_account if doc.party_type == "Supplier" else "_Test Bank - _TC"
	doc.exchange_rate = 1
	doc.allocate_payment_amount = 0
	doc.reference_no = "1"
	doc.reference_date = nowdate()

	if against_dt and against_dn and against_amount:
		doc.paid_amount = doc.received_amount = unallocated_amount + against_amount
		doc.unallocated_amount = unallocated_amount + against_amount
		doc.append("references", {
			"reference_doctype": against_dt,
			"reference_name": against_dn,
			"allocated_amount": against_amount,
		})
	else:
		doc.paid_amount = doc.received_amount = unallocated_amount
		doc.unallocated_amount = unallocated_amount

	doc.set_missing_values()
	doc.insert()
	doc.submit()

	return doc


def make_payment_jv(party, unallocated_amount, against_dt=None, against_dn=None, against_amount=None,
		unallocated_rows=None):
	from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry

	party_type = party.doctype
	party_account = "_Test Payable - _TC" if party_type == "Supplier" else "_Test Receivable - _TC"

	total_amount = unallocated_amount
	if against_dt and against_dn and against_amount:
		total_amount += against_amount
	if party_type == "Supplier":
		total_amount = -1 * total_amount

	jv = make_journal_entry("_Test Bank - _TC", party_account, total_amount, save=False)
	jv.accounts[1].update({"party_type": party_type, "party": party.name})
	if jv.accounts[1].debit_in_account_currency:
		jv.accounts[1].debit_in_account_currency = abs(unallocated_amount)
	else:
		jv.accounts[1].credit_in_account_currency = abs(unallocated_amount)

	if unallocated_rows:
		if jv.accounts[1].debit_in_account_currency:
			jv.accounts[1].debit_in_account_currency = unallocated_amount / unallocated_rows
		else:
			jv.accounts[1].credit_in_account_currency = unallocated_amount / unallocated_rows

		for _i in range(unallocated_rows - 1):
			jv.append("accounts", jv.accounts[1].as_dict())

	if against_dt and against_dn and against_amount:
		if unallocated_amount:
			allocated_row = jv.append("accounts", jv.accounts[1].as_dict())
		else:
			allocated_row = jv.accounts[1]

		allocated_row.update({"reference_type": against_dt, "reference_name": against_dn})
		if allocated_row.debit_in_account_currency:
			allocated_row.debit_in_account_currency = against_amount if against_amount > 0 else 0
			allocated_row.credit_in_account_currency = abs(against_amount) if against_amount < 0 else 0
		else:
			allocated_row.credit_in_account_currency = against_amount if against_amount > 0 else 0
			allocated_row.debit_in_account_currency = abs(against_amount) if against_amount < 0 else 0

	jv.insert()
	jv.submit()
	return jv


def make_sales_order(party):
	so = frappe.get_doc(frappe.get_test_records("Sales Order")[0])
	so.customer = party.name
	so.insert()
	so.submit()
	return so


class TestPaymentReconciliationTool(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_payment_reconciliation_tool")
		self.addCleanup(frappe.db.rollback, save_point="before_test_payment_reconciliation_tool")

		self.customer = frappe.get_doc({
			"doctype": "Customer",
			"customer_name": f"_Test Reconciliation Customer {frappe.generate_hash(length=8)}",
			"customer_group": "_Test Customer Group",
			"territory": "_Test Territory",
		}).insert().name

		self.invoice_1 = create_sales_invoice(customer=self.customer, rate=500, qty=1, posting_date=add_days(nowdate(), -2))
		self.invoice_2 = create_sales_invoice(customer=self.customer, rate=300, qty=1, posting_date=add_days(nowdate(), -1))
		self.payment = make_unallocated_payment(self.customer, 600)

	def test_reconcile_payment_against_invoices(self):
		tool = make_reconciliation_tool(self.customer)
		tool.get_unreconciled_entries()
		self.assertEqual([(d.reference_name, d.amount) for d in tool.payments], [(self.payment.name, 600)])
		self.assertEqual(
			[(d.invoice_number, d.outstanding_amount) for d in tool.invoices],
			[(self.invoice_1.name, 500), (self.invoice_2.name, 300)],
		)

		# The payment goes to the oldest invoice first
		allocate(tool)
		self.assertEqual(
			[(d.invoice_number, d.allocated_amount) for d in tool.allocation],
			[(self.invoice_1.name, 500), (self.invoice_2.name, 100)],
		)

		tool.reconcile()
		self.assertEqual(get_outstanding_amount(self.invoice_1), 0)
		self.assertEqual(get_outstanding_amount(self.invoice_2), 200)

		self.payment.reload()
		self.assertEqual(
			sorted((d.reference_name, d.allocated_amount) for d in self.payment.references),
			sorted([(self.invoice_1.name, 500), (self.invoice_2.name, 100)]),
		)
		self.assertEqual(self.payment.unallocated_amount, 0)

		# The tool reloads what's left
		self.assertEqual(tool.payments, [])
		self.assertEqual([(d.invoice_number, d.outstanding_amount) for d in tool.invoices], [(self.invoice_2.name, 200)])

	def test_reconcile_credit_note(self):
		credit_note = create_sales_invoice(customer=self.customer, rate=200, qty=-1, is_return=1)

		tool = make_reconciliation_tool(self.customer)
		tool.get_unreconciled_entries()
		self.assertIn((credit_note.name, 200), [(d.reference_name, d.amount) for d in tool.payments])

		tool.allocate_entries({
			"payments": [d.as_dict() for d in tool.payments if d.reference_name == credit_note.name],
			"invoices": [d.as_dict() for d in tool.invoices if d.invoice_number == self.invoice_2.name],
		})
		tool.reconcile()
		self.assertEqual(get_outstanding_amount(self.invoice_2), 100)
		self.assertEqual(get_outstanding_amount(credit_note), 0)

	def test_reconcile_credit_note_without_journal_entry_permission(self):
		# Submitting an invoice reconciles its advances as the user who submits it
		credit_note = create_sales_invoice(customer=self.customer, rate=200, qty=-1, is_return=1)

		tool = make_reconciliation_tool(self.customer)
		tool.get_unreconciled_entries()
		tool.allocate_entries({
			"payments": [d.as_dict() for d in tool.payments if d.reference_name == credit_note.name],
			"invoices": [d.as_dict() for d in tool.invoices if d.invoice_number == self.invoice_2.name],
		})
		reconciliation_list = [tool.get_reconciliation_args(d) for d in tool.allocation]

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		reconcile_payments_against_invoices(reconciliation_list)
		frappe.set_user("Administrator")

		self.assertEqual(get_outstanding_amount(self.invoice_2), 100)
		self.assertEqual(get_outstanding_amount(credit_note), 0)

	def test_partial_allocation(self):
		tool = make_reconciliation_tool(self.customer)
		tool.get_unreconciled_entries()
		allocate(tool)
		tool.allocation[0].allocated_amount = 200
		tool.remove(tool.allocation[1])
		tool.reconcile()

		self.assertEqual(get_outstanding_amount(self.invoice_1), 300)
		self.payment.reload()
		self.assertEqual(self.payment.unallocated_amount, 400)
		self.assertEqual([(d.reference_name, d.amount) for d in tool.payments], [(self.payment.name, 400)])

	def test_allocation_validations(self):
		self.assertRaises(frappe.ValidationError, make_reconciliation_tool(self.customer, party=None).get_unreconciled_entries)

		tool = make_reconciliation_tool(self.customer)
		self.assertRaises(frappe.ValidationError, tool.allocate_entries, {"payments": [], "invoices": []})

		tool.get_unreconciled_entries()
		allocate(tool)

		# More than the invoice's outstanding
		tool.allocation[0].allocated_amount = 550
		self.assertRaises(frappe.ValidationError, tool.reconcile)

		# More than the payment in all
		tool.allocation[0].allocated_amount = 500
		tool.allocation[1].allocated_amount = 150
		self.assertRaises(frappe.ValidationError, tool.reconcile)

		# Nothing allocated
		for d in tool.allocation:
			d.allocated_amount = 0
		self.assertRaises(frappe.ValidationError, tool.reconcile)

	def test_filters_and_limits(self):
		tool = make_reconciliation_tool(self.customer, invoice_limit=1, from_invoice_date=add_days(nowdate(), -2))
		tool.get_unreconciled_entries()
		self.assertEqual([d.invoice_number for d in tool.invoices], [self.invoice_1.name])

		tool = make_reconciliation_tool(self.customer, from_invoice_date=add_days(nowdate(), -1))
		tool.get_unreconciled_entries()
		self.assertEqual([d.invoice_number for d in tool.invoices], [self.invoice_2.name])

		tool = make_reconciliation_tool(self.customer, min_outstanding_amount=400)
		tool.get_unreconciled_entries()
		self.assertEqual([d.invoice_number for d in tool.invoices], [self.invoice_1.name])

		tool = make_reconciliation_tool(self.customer, max_payment_amount=500)
		tool.get_unreconciled_entries()
		self.assertEqual(tool.payments, [])

		tool = make_reconciliation_tool(self.customer, to_payment_date=add_days(nowdate(), -1))
		tool.get_unreconciled_entries()
		self.assertEqual(tool.payments, [])

	def test_calculate_difference_amount(self):
		args = {"allocated_amount": 100, "exchange_rate": 75, "payment_exchange_rate": 70}

		# Only for an account in another currency
		self.assertEqual(calculate_difference_amount(args, account="Debtors - _TC", party_type="Customer"), 0)
		self.assertEqual(calculate_difference_amount(frappe.as_json(args), account="_Test Receivable USD - _TC", party_type="Customer"), 500)
		self.assertEqual(calculate_difference_amount(args, account="_Test Payable USD - _TC", party_type="Supplier"), -500)
		self.assertEqual(calculate_difference_amount({**args, "payment_exchange_rate": 75}, account="_Test Receivable USD - _TC", party_type="Customer"), 0)


def make_reconciliation_tool(customer, **args):
	# Built from a dict with its name, as the Desk sends it, so that its rows have a parent
	return frappe.get_doc({
		"doctype": "Payment Reconciliation",
		"name": "Payment Reconciliation",
		"company": "_Test Company",
		"party_type": "Customer",
		"party": customer,
		"receivable_payable_account": "Debtors - _TC",
		"payments": [],
		"invoices": [],
		"allocation": [],
		**args,
	})


def allocate(tool):
	tool.allocate_entries({
		"payments": [d.as_dict() for d in tool.payments],
		"invoices": [d.as_dict() for d in tool.invoices],
	})


def make_unallocated_payment(customer, amount):
	pe = frappe.new_doc("Payment Entry")
	pe.update({
		"payment_type": "Receive",
		"company": "_Test Company",
		"posting_date": nowdate(),
		"party_type": "Customer",
		"party": customer,
		"paid_from": "Debtors - _TC",
		"paid_to": "_Test Cash - _TC",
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


def get_outstanding_amount(invoice):
	return frappe.db.get_value(invoice.doctype, invoice.name, "outstanding_amount")
