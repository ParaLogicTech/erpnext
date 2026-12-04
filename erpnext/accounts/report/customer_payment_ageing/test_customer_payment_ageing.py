# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.report.customer_payment_ageing.customer_payment_ageing import execute
from erpnext.accounts.report.supplier_payment_ageing.supplier_payment_ageing import execute as execute_supplier
from erpnext.tests.utils import make_restricted_user

test_dependencies = ["Project"]

CUSTOMER = "_Test Payment Ageing Customer"
FROM_DATE = "2026-11-01"
TO_DATE = "2026-11-20"


class TestCustomerPaymentAgeing(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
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


def make_invoice(rate, posting_date, due_date=None, sales_team=None, project=None, cost_center=None):
	from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

	si = create_sales_invoice(customer=CUSTOMER, rate=rate, qty=1, posting_date=posting_date, do_not_save=1)
	if due_date:
		si.due_date = due_date
		si.payment_schedule = []
	if project:
		si.project = project
		si.cost_center = "_Test Cost Center - _TC"
	if cost_center:
		si.cost_center = cost_center
	for sales_person, percentage in (sales_team or {}).items():
		si.append("sales_team", {"sales_person": sales_person, "allocated_percentage": percentage})
	si.insert()
	si.submit()
	return si


def make_payment(si, amount, posting_date, deduction=0, cost_center=None):
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank - _TC")
	pe.posting_date = posting_date
	pe.reference_no = f"_TEST-PA-{si.name}"
	pe.reference_date = posting_date
	pe.paid_amount = pe.received_amount = amount
	if cost_center:
		pe.cost_center = cost_center
	if deduction:
		pe.append("deductions", {"account": "_Test Write Off - _TC", "cost_center": "_Test Cost Center - _TC", "amount": deduction})
	pe.insert()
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


def make_advance(amount, posting_date, cost_center=None):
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
	})
	pe.insert()
	pe.submit()
	return pe


def run_report(**filters):
	return execute({
		"company": "_Test Company", "customer": CUSTOMER, "from_date": FROM_DATE, "to_date": TO_DATE,
		"ageing_range": "30, 60, 90", "ageing_based_on": "Posting Date", **filters,
	})


def get_values(row):
	return (row.against_voucher, row.payment_amount, row.total_deductions, row.cleared_amount, row.age, row.range1, row.range2, row.range3)
