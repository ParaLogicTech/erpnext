import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.fbr_advance_tax_report.fbr_advance_tax_report import execute
from erpnext.accounts.report.fbr_sales_tax_report.test_fbr_sales_tax_report import (
	COMPANY,
	SALES_TAX,
	get_filters,
	get_report_rows,
	make_return,
	make_taxed_invoice,
	setup_tax_report_test,
)

ADVANCE_TAX = "_Test Account Education Cess - _TC"
OTHER_ADVANCE_TAX = "_Test Account S&H Education Cess - _TC"


class TestFBRAdvanceTaxReport(IntegrationTestCase):
	def setUp(self):
		setup_tax_report_test(self)
		for account in (ADVANCE_TAX, OTHER_ADVANCE_TAX):
			frappe.get_doc({
				"doctype": "Advance Tax Account",
				"parent": COMPANY,
				"parenttype": "Company",
				"parentfield": "advance_tax_accounts",
				"account_head": account,
			}).db_insert()

	def test_customer_totals(self):
		# Advance tax is charged on the total including sales tax
		first = make_advance_tax_invoice("_Test Customer", 1000, 0.5)
		make_advance_tax_invoice("_Test Customer", 2000, 1)
		make_advance_tax_invoice("_Test Customer 1", 1000, 1)
		# Not in the report: no advance tax, another period
		make_taxed_invoice("_Test Customer", [("_Test Item", 1, 1000)], [(SALES_TAX, 17)])
		make_advance_tax_invoice("_Test Customer", 1000, 1, posting_date="2045-08-01")

		rows = get_report_rows(execute)
		self.assertEqual([(d.party, d.sr_no) for d in rows], [("_Test Customer", 1), ("_Test Customer 1", 2)])
		self.assertEqual((rows[0].taxable_amount, rows[0].tax_amount, rows[0].rate), (3510, 29.25, 0.75))
		self.assertEqual((rows[1].taxable_amount, rows[1].tax_amount, rows[1].rate), (1170, 11.7, 1))

		# A return reduces the customer's totals
		make_return(first)
		rows = get_report_rows(execute)
		self.assertEqual((rows[0].taxable_amount, rows[0].tax_amount), (2340, 23.4))

	def test_account_filter(self):
		make_advance_tax_invoice("_Test Customer", 1000, 1)
		make_advance_tax_invoice("_Test Customer 1", 1000, 1, account=OTHER_ADVANCE_TAX)

		self.assertEqual([d.party for d in get_report_rows(execute, account=OTHER_ADVANCE_TAX)], ["_Test Customer 1"])

	def test_advance_tax_on_net_total(self):
		# Charged on the net total instead, the report warns and uses the net total
		make_taxed_invoice("_Test Customer", [("_Test Item", 1, 1000)], [(SALES_TAX, 17), (ADVANCE_TAX, 1)])
		frappe.local.message_log = []

		row = get_report_rows(execute)[0]
		self.assertEqual((row.taxable_amount, row.tax_amount), (1000, 10))
		self.assertTrue(any("Expected 'On Previous Row Total'" in str(m) for m in frappe.local.message_log))

	def test_without_advance_tax_accounts(self):
		frappe.db.delete("Advance Tax Account", {"parent": COMPANY, "parenttype": "Company"})
		self.assertRaises(frappe.ValidationError, execute, get_filters())


def make_advance_tax_invoice(customer, net_total, advance_tax_rate, account=ADVANCE_TAX, **args):
	return make_taxed_invoice(customer, [("_Test Item", 1, net_total)], [
		(SALES_TAX, 17),
		(account, advance_tax_rate, "On Previous Row Total", 1),
	], **args)
