import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.report.fbr_sales_tax_report.test_fbr_sales_tax_report import (
	COMPANY,
	GROUP_CODE_ITEM,
	ITEM_CODE_ITEM,
	SAME_CODE_ITEM,
	get_report_rows,
	make_exempt_template,
	make_hscode_test_items,
	make_item_tax_template,
	make_taxed_invoice,
	setup_tax_report_test,
)
from erpnext.accounts.report.srb_service_tax_report.srb_service_tax_report import execute

SERVICE_TAX = "_Test Account Service Tax - _TC"


class TestSRBServiceTaxReport(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_hscode_test_items()

	def setUp(self):
		setup_tax_report_test(self, service_tax_account=SERVICE_TAX)
		frappe.db.set_value("Customer", "_Test Customer", {"tax_id": "1234567-8"})

	def test_rows_by_hs_code(self):
		# The Item's HS code without the dot, or its Item Group's; items without service tax aren't counted
		exempt = make_exempt_template([SERVICE_TAX])
		invoice = make_taxed_invoice("_Test Customer", [
			(ITEM_CODE_ITEM, 1, 1000),
			(GROUP_CODE_ITEM, 1, 500),
			(SAME_CODE_ITEM, 1, 200),
			("_Test Item 2", 1, 300, {"item_tax_template": exempt}),
		], [(SERVICE_TAX, 13)])
		other_invoice = make_taxed_invoice("_Test Customer", [(GROUP_CODE_ITEM, 1, 100)], [(SERVICE_TAX, 13)])

		rows = get_report_rows(execute)
		self.assertEqual([(d.sr_no, d.invoice, d.hscode, d.base_taxable_total, d.service_tax, d.rate) for d in rows], [
			(1, invoice.name, "98052000", 1200, 156, 13),
			(2, invoice.name, "98156000", 500, 65, 13),
			(3, other_invoice.name, "98156000", 100, 13, 13),
		])
		self.assertEqual(rows[0].base_total_after_taxes, 1356)

		self.assertEqual([d.hscode for d in get_report_rows(execute, sales_invoice=other_invoice.name)], ["98156000"])

		# The export numbers the rows of an invoice split in several, by its tax invoice number
		frappe.db.set_value("Sales Invoice", invoice.name, "stin", 101)
		frappe.db.set_value("Sales Invoice", other_invoice.name, "stin", 102)
		self.assertEqual([d.stin for d in get_report_rows(execute, for_export=1)], ["101-1", "101-2", 102])
		self.assertEqual([d.stin for d in get_report_rows(execute)], [101, 101, 102])

	def test_rows_by_rate(self):
		reduced_rate = make_item_tax_template("_Test Tax Report Reduced Service Tax", {SERVICE_TAX: 8})
		invoice = make_taxed_invoice("_Test Customer", [
			(ITEM_CODE_ITEM, 1, 1000),
			(SAME_CODE_ITEM, 1, 500, {"item_tax_template": reduced_rate}),
		], [(SERVICE_TAX, 13)])

		# One HS code, apart by service tax rate
		self.assertEqual([(d.invoice, d.hscode, d.rate, d.base_taxable_total, d.service_tax) for d in get_report_rows(execute)], [
			(invoice.name, "98052000", 13, 1000, 130),
			(invoice.name, "98052000", 8, 500, 40),
		])

	def test_withheld_service_tax(self):
		# Service tax the customer kept is deducted on the payment, to the service tax account
		split_invoice = make_taxed_invoice("_Test Customer", [(ITEM_CODE_ITEM, 1, 1000), (GROUP_CODE_ITEM, 1, 500)],
			[(SERVICE_TAX, 13)])
		pe = get_payment_entry("Sales Invoice", split_invoice.name, bank_account="_Test Bank - _TC")
		pe.update({"posting_date": "2045-07-20", "reference_no": "1", "reference_date": "2045-07-20"})
		pe.paid_amount = pe.received_amount = 1651
		pe.append("deductions", {"account": SERVICE_TAX, "cost_center": "_Test Cost Center - _TC", "amount": 39})
		# Other deductions aren't withheld tax
		pe.append("deductions", {"account": "_Test Write Off - _TC", "cost_center": "_Test Cost Center - _TC", "amount": 5})
		pe.insert()
		pe.submit()

		# Or on a Journal Entry for the invoice
		journal_invoice = make_taxed_invoice("_Test Customer", [(ITEM_CODE_ITEM, 1, 1000)], [(SERVICE_TAX, 13)])
		make_payment_journal_entry([(journal_invoice, 1130)], 26)

		# Not on a Journal Entry for several invoices: which invoice it belongs to isn't known
		first_invoice = make_taxed_invoice("_Test Customer", [(ITEM_CODE_ITEM, 1, 100)], [(SERVICE_TAX, 13)])
		second_invoice = make_taxed_invoice("_Test Customer", [(ITEM_CODE_ITEM, 1, 200)], [(SERVICE_TAX, 13)])
		make_payment_journal_entry([(first_invoice, 113), (second_invoice, 226)], 13)

		# A split invoice's withheld tax by its rows' service tax
		self.assertEqual([(d.invoice, d.service_tax, d.withheld_amount) for d in get_report_rows(execute)], [
			(split_invoice.name, 130, 26),
			(split_invoice.name, 65, 13),
			(journal_invoice.name, 130, 26),
			(first_invoice.name, 13, None),
			(second_invoice.name, 26, None),
		])


def make_payment_journal_entry(invoice_amounts, withheld_amount):
	frappe.get_doc({
		"doctype": "Journal Entry",
		"company": COMPANY,
		"posting_date": "2045-07-20",
		"accounts": [
			{"account": "_Test Bank - _TC", "debit_in_account_currency": sum(d[1] for d in invoice_amounts) - withheld_amount},
			{"account": SERVICE_TAX, "debit_in_account_currency": withheld_amount},
		] + [{
			"account": "Debtors - _TC",
			"party_type": "Customer",
			"party": "_Test Customer",
			"credit_in_account_currency": amount,
			"reference_type": "Sales Invoice",
			"reference_name": invoice.name,
		} for invoice, amount in invoice_amounts],
	}).insert().submit()
