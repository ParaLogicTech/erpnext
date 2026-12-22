import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.sales_tax_summary.sales_tax_summary import execute

SERVICE_TAX = "tax__test_service_tax_10"
VAT = "tax__test_vat_5"


class TestSalesTaxSummary(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_sales_tax_summary")
		self.addCleanup(frappe.db.rollback, save_point="before_test_sales_tax_summary")
		frappe.db.set_single_value("Selling Settings", "cust_master_name", "Customer Name")

		self.first = self.make_invoice("_Test Customer", 1000, [("_Test Service Tax", 10), ("_Test VAT", 5)])
		self.second = self.make_invoice("_Test Customer", 500, [("_Test VAT", 5)])
		self.untaxed = self.make_invoice("_Test Customer 1", 300, [])
		self.other_customer = self.make_invoice("_Test Customer 1", 200, [("_Test VAT", 5)])

	def make_invoice(self, customer, rate, taxes, **kwargs):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		si = create_sales_invoice(customer=customer, rate=rate, posting_date="2045-02-10", do_not_save=True, **kwargs)
		for description, tax_rate in taxes:
			si.append("taxes", {
				"charge_type": "On Net Total",
				"account_head": "_Test Account Service Tax - _TC" if "Service" in description else "_Test Account VAT - _TC",
				"cost_center": "_Test Cost Center - _TC",
				"description": description,
				"rate": tax_rate,
			})
		si.insert()
		si.submit()
		return si

	def get_report(self, **filters):
		filters = {"company": "_Test Company", "from_date": "2045-02-01", "to_date": "2045-02-28", **filters}
		columns, data = execute(filters)
		return [d["fieldname"] for d in columns], data

	def test_invoice_wise(self):
		fieldnames, data = self.get_report(detail_by="Sales Invoice")
		# taxes become columns, highest rate first
		self.assertEqual(fieldnames[5:7], [SERVICE_TAX, VAT])
		rows = {d.invoice: d for d in data}

		# invoices without taxes are left out
		self.assertEqual(list(rows), [self.first.name, self.second.name, self.other_customer.name])
		self.assertEqual((rows[self.first.name][SERVICE_TAX], rows[self.first.name][VAT]), (100, 50))
		self.assertEqual((rows[self.second.name][SERVICE_TAX], rows[self.second.name][VAT]), (0, 25))
		self.assertEqual(rows[self.first.name].base_grand_total, 1150)

	def test_customer_wise(self):
		frappe.db.set_single_value("Selling Settings", "cust_master_name", "Naming Series")
		self.make_invoice("_Test Customer", 500, [("_Test VAT", 5)], qty=-1, is_return=1, return_against=self.second.name)

		fieldnames, data = self.get_report(detail_by="Customer")
		self.assertEqual(fieldnames[:2], ["party", "party_name"])
		rows = {d.party: d for d in data}

		# a credit note takes its taxes off the customer's totals
		customer = rows["_Test Customer"]
		self.assertEqual(customer.party_name, frappe.db.get_value("Customer", "_Test Customer", "customer_name"))
		self.assertEqual((customer.base_net_total, customer[SERVICE_TAX], customer[VAT]), (1000, 100, 50))
		self.assertEqual((rows["_Test Customer 1"].base_net_total, rows["_Test Customer 1"][VAT]), (200, 10))

	def test_customer_filter(self):
		_fieldnames, data = self.get_report(detail_by="Sales Invoice", party="_Test Customer 1")
		self.assertEqual([d.invoice for d in data], [self.other_customer.name])

	def test_dates(self):
		self.assertRaisesRegex(
			frappe.ValidationError, "From Date must be before To Date",
			execute, {"company": "_Test Company", "from_date": "2045-03-01", "to_date": "2045-02-01"},
		)
