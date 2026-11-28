import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.report.accounts_receivable.accounts_receivable import execute


class TestAccountsReceivable(FrappeTestCase):
	def test_accounts_receivable(self):
		filters = {
			"company": "_Test Company 2",
			"customer": "_Test Customer 2",
			"report_date": today(),
			"ageing_range": "30,60,90,120",
		}

		# one row per invoice, with the whole amount outstanding
		name = make_sales_invoice()
		row = get_invoice_row(filters, name)
		self.assertEqual([row.invoiced_amount, row.paid_amount, row.return_amount, row.outstanding_amount],
			[100, 0, 0, 100])
		self.assertEqual(row.range1, 100)

		make_payment(name, 40)
		row = get_invoice_row(filters, name)
		self.assertEqual([row.invoiced_amount, row.paid_amount, row.return_amount, row.outstanding_amount],
			[100, 40, 0, 60])

		# a credit note for the whole invoice leaves the payment as a credit
		make_credit_note(name)
		row = get_invoice_row(filters, name)
		self.assertEqual([row.invoiced_amount, row.paid_amount, row.return_amount, row.outstanding_amount],
			[100, 40, 100, -40])


def get_invoice_row(filters, name):
	data = execute(dict(filters))[1]
	return next(frappe._dict(d) for d in data if d.get("voucher_no") == name)


def make_sales_invoice():
	frappe.set_user("Administrator")

	si = create_sales_invoice(company="_Test Company 2",
		customer="_Test Customer 2",
		currency="EUR",
		warehouse="Stores - _TC2",
		debit_to="Debtors - _TC2",
		income_account="Sales - _TC2",
		expense_account="Cost of Goods Sold - _TC2",
		cost_center="Main - _TC2",
		do_not_save=1)

	si.append("payment_schedule", dict(due_date=add_days(today(), 30), invoice_portion=30.00, payment_amount=30))
	si.append("payment_schedule", dict(due_date=add_days(today(), 60), invoice_portion=50.00, payment_amount=50))
	si.append("payment_schedule", dict(due_date=add_days(today(), 90), invoice_portion=20.00, payment_amount=20))

	si.submit()

	return si.name


def make_payment(docname, amount):
	pe = get_payment_entry("Sales Invoice", docname, bank_account="Cash - _TC2")
	pe.paid_amount = pe.received_amount = amount
	pe.references[0].allocated_amount = amount
	pe.insert()
	pe.submit()


def make_credit_note(docname):
	create_sales_invoice(company="_Test Company 2",
		customer="_Test Customer 2",
		currency="EUR",
		qty=-1,
		warehouse="Stores - _TC2",
		debit_to="Debtors - _TC2",
		income_account="Sales - _TC2",
		expense_account="Cost of Goods Sold - _TC2",
		cost_center="Main - _TC2",
		is_return=1,
		return_against=docname)
