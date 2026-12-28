import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.accounts_receivable_summary.accounts_receivable_summary import execute

CUSTOMER = "_Test AR Summary Customer"
REPORT_DATE = "2026-04-30"


def get_rows(**filters):
	return {d.party: d for d in execute({
		"company": "_Test Company", "report_date": REPORT_DATE, "ageing_range": "30, 60, 90",
		"ageing_based_on": "Posting Date", "customer": CUSTOMER, **filters,
	})[1]}


class TestAccountsReceivableSummary(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from crm.crm.doctype.sales_person.test_sales_person import make_sales_person

		from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
		from erpnext.selling.doctype.customer.test_customer import get_customer_dict

		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc(get_customer_dict(CUSTOMER)).insert()

		cls.sales_person = make_sales_person().name
		# receivable entries get the invoice's cost center
		frappe.db.set_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account", 1)

		def invoice(rate, posting_date, sales_person=None, **kwargs):
			si = create_sales_invoice(customer=CUSTOMER, rate=rate, posting_date=posting_date, do_not_save=1, **kwargs)
			si.cost_center = kwargs.get("cost_center")
			if sales_person:
				si.append("sales_team", {"sales_person": sales_person, "allocated_percentage": 100})
			si.insert()
			si.submit()
			return si

		def receive(amount, posting_date, against=None):
			jv = make_journal_entry("Debtors - _TC", "_Test Bank - _TC", -amount, posting_date=posting_date, save=False)
			jv.multi_currency = 0
			jv.accounts[0].update({"party_type": "Customer", "party": CUSTOMER})
			if against:
				jv.accounts[0].update({"reference_type": "Sales Invoice", "reference_name": against.name})
			jv.submit()

		recent = invoice(100, "2026-04-20", sales_person=cls.sales_person)
		old = invoice(50, "2026-03-10", cost_center="_Test Cost Center 2 - _TC")
		receive(30, "2026-04-25", against=recent)
		# an advance, not against an invoice
		receive(20, "2026-04-26")
		invoice(10, "2026-04-28", is_return=1, return_against=old.name, qty=-1, cost_center="_Test Cost Center 2 - _TC")
		# after the report date
		invoice(500, "2026-05-10")

	def setUp(self):
		frappe.db.savepoint("before_test_ar_summary")
		self.addCleanup(frappe.db.rollback, save_point="before_test_ar_summary")

	def test_party_totals(self):
		row = get_rows()[CUSTOMER]
		self.assertEqual(
			(row.invoiced_amount, row.paid_amount, row.advance_amount, row.return_amount, row.outstanding_amount),
			(150, 50, 20, 10, 90),
		)
		# 70 of the recent invoice less the advance, and 40 of the old one
		self.assertEqual((row.range1, row.range2, row.range3, row.range4), (50, 40, 0, 0))
		self.assertEqual((row.sales_person, row.territory, row.currency), (self.sales_person, "_Test Territory", "INR"))

	def test_filters(self):
		row = get_rows(sales_person=self.sales_person)[CUSTOMER]
		self.assertEqual((row.invoiced_amount, row.paid_amount, row.outstanding_amount), (100, 30, 70))

		row = get_rows(cost_center="_Test Cost Center 2 - _TC")[CUSTOMER]
		self.assertEqual((row.invoiced_amount, row.return_amount, row.outstanding_amount), (50, 10, 40))

	def test_columns(self):
		from erpnext.accounts.report.accounts_payable_summary.accounts_payable_summary import execute as payable_summary
		from erpnext.hr.report.employees_receivable_summary.employees_receivable_summary import (
			execute as employee_summary,
		)

		filters = {"company": "_Test Company", "report_date": REPORT_DATE, "ageing_range": "30, 60, 90"}

		def labels(report):
			return {c["fieldname"]: c["label"] for c in report(dict(filters))[0]}

		customer = labels(execute)
		self.assertEqual(customer["return_amount"], "Credit Note Amount")
		self.assertIn("territory", customer)

		supplier = labels(payable_summary)
		self.assertEqual(supplier["return_amount"], "Debit Note Amount")
		self.assertIn("supplier_group", supplier)

		employee = labels(employee_summary)
		self.assertEqual((employee["invoiced_amount"], employee["paid_amount"]), ("Paid Amount", "Claimed Amount"))
		self.assertNotIn("advance_amount", employee)
