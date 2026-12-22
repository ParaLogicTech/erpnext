import frappe
from frappe.tests import IntegrationTestCase, change_settings

from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.report.fbr_sales_tax_report.fbr_sales_tax_report import execute
from erpnext.stock.doctype.item.test_item import make_item

COMPANY = "_Test Company"
SALES_TAX = "_Test Account VAT - _TC"
FURTHER_TAX = "_Test Account CST - _TC"
EXTRA_TAX = "_Test Account Excise Duty - _TC"
OTHER_TAX = "_Test Account Customs Duty - _TC"
REGISTERED = "_Test Customer"
UNREGISTERED = "_Test Customer 1"
RETAIL_PRICE_LIST = "_Test Price List 2"
ITEM_CODE_ITEM = "_Test Tax Report Item"
SAME_CODE_ITEM = "_Test Tax Report Item 2"
GROUP_CODE_ITEM = "_Test Tax Report Grouped Item"
NO_CODE_ITEM = "_Test Tax Report Item Without HS Code"
HSCODE_ITEM_GROUP = "_Test Tax Report Items"


class TestFBRSalesTaxReport(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_hscode_test_items()

	def setUp(self):
		setup_tax_report_test(self, sales_tax_account=SALES_TAX, further_tax_account=FURTHER_TAX,
			extra_tax_account=EXTRA_TAX)
		frappe.db.set_value("Customer", REGISTERED, {"tax_id": "1234567-8", "tax_strn": "3277876175852"})
		frappe.db.set_value("Customer", UNREGISTERED, {"tax_id": None, "tax_cnic": "35202-1234567-1", "tax_strn": None})

	def test_invoice_rows(self):
		# Only the items charged with the tax make the taxable value
		exempt = make_exempt_template([SALES_TAX, FURTHER_TAX, EXTRA_TAX])
		registered_invoice = make_taxed_invoice(REGISTERED, [("_Test Item", 2, 100), ("_Test Item 2", 1, 50, {"item_tax_template": exempt})],
			[(SALES_TAX, 17), (FURTHER_TAX, 3), (EXTRA_TAX, 2)])
		unregistered_invoice = make_taxed_invoice(UNREGISTERED, [("_Test Item", 1, 300)], [(SALES_TAX, 17)])
		# Not in the report: no sales taxes, a return, another period
		make_taxed_invoice(REGISTERED, [("_Test Item", 1, 100)], [(OTHER_TAX, 10)])
		make_return(registered_invoice)
		make_taxed_invoice(REGISTERED, [("_Test Item", 1, 100)], [(SALES_TAX, 17)], posting_date="2045-08-01")

		rows = get_report_rows(execute)
		self.assertEqual([d.invoice for d in rows], [registered_invoice.name, unregistered_invoice.name])
		self.assertEqual([d.sr_no for d in rows], [1, 2])

		registered, unregistered = rows
		self.assertEqual(
			(registered.registration_no, registered.buyer_type, registered.qty, registered.base_taxable_total,
				registered.sales_tax, registered.further_tax, registered.extra_tax, registered.rate),
			("1234567-8", "Registered", 2, 200, 34, 6, 4, 17),
		)
		self.assertEqual(registered.base_total_after_taxes, 244)
		# Without an NTN, the CNIC is the registration number
		self.assertEqual((unregistered.registration_no, unregistered.buyer_type, unregistered.sales_tax),
			("35202-1234567-1", "Unregistered", 51))

		self.assertEqual([d.invoice for d in get_report_rows(execute, party=UNREGISTERED)], [unregistered_invoice.name])

	def test_third_schedule_goods(self):
		standard_invoice = make_taxed_invoice(REGISTERED, [("_Test Item", 1, 100)], [(SALES_TAX, 17)])
		# Taxed on the retail price
		frappe.get_doc({
			"doctype": "Item Price", "price_list": RETAIL_PRICE_LIST, "item_code": "_Test Item", "price_list_rate": 150,
		}).insert()
		with change_settings("Selling Settings", {"retail_price_list": RETAIL_PRICE_LIST}):
			retail_invoice = make_taxed_invoice(REGISTERED, [("_Test Item", 2, 100, {"apply_taxes_on_retail": 1})],
				[(SALES_TAX, 17)])

		rows = {d.invoice: d for d in get_report_rows(execute)}
		standard_row = rows[standard_invoice.name]
		self.assertEqual((standard_row.sale_type, standard_row.retail_price), (" Goods at standard rate (default)", None))
		# The sale value and the retail price the tax is charged on
		retail_row = rows[retail_invoice.name]
		self.assertEqual(
			(retail_row.sale_type, retail_row.base_taxable_total, retail_row.retail_price, retail_row.sales_tax),
			("3rd Schedule Goods", 200, 300, 51),
		)
		self.assertEqual(retail_row.base_total_after_taxes, 251)

		self.assertEqual([d.invoice for d in get_report_rows(execute, sales_invoice=retail_invoice.name)],
			[retail_invoice.name])

	def test_rows_by_hs_code(self):
		frappe.db.set_value("Cost Center", "_Test Cost Center - _TC", "tax_description", "9999.0000")
		invoice = make_taxed_invoice(REGISTERED, [
			(ITEM_CODE_ITEM, 2, 100),
			(GROUP_CODE_ITEM, 1, 300, {"apply_taxes_on_retail": 1}),
			(SAME_CODE_ITEM, 1, 50),
			(NO_CODE_ITEM, 1, 40),
		], [(SALES_TAX, 17), (FURTHER_TAX, 3)], cost_center="_Test Cost Center - _TC")

		# The Item's or Item Group's HS code, else the Cost Center's; the sale type by the row's items
		rows = get_report_rows(execute)
		self.assertEqual([
			(d.sr_no, d.invoice, d.hscode, d.qty, d.base_taxable_total, d.sales_tax, d.further_tax, d.sale_type)
			for d in rows
		], [
			(1, invoice.name, "9805.2000", 3, 250, 42.5, 7.5, " Goods at standard rate (default)"),
			(2, invoice.name, "9815.6000", 1, 300, 51, 9, "3rd Schedule Goods"),
			(3, invoice.name, "9999.0000", 1, 40, 6.8, 1.2, " Goods at standard rate (default)"),
		])
		self.assertEqual((rows[0].rate, rows[0].base_total_after_taxes), (17, 300))

	def test_rows_by_sale_type_and_rate(self):
		frappe.get_doc({
			"doctype": "Item Price", "price_list": RETAIL_PRICE_LIST, "item_code": SAME_CODE_ITEM, "price_list_rate": 250,
		}).insert()
		reduced_rate = make_item_tax_template("_Test Tax Report Reduced Rate", {SALES_TAX: 10})
		with change_settings("Selling Settings", {"retail_price_list": RETAIL_PRICE_LIST}):
			invoice = make_taxed_invoice(REGISTERED, [
				(ITEM_CODE_ITEM, 1, 100),
				(SAME_CODE_ITEM, 1, 200, {"apply_taxes_on_retail": 1}),
				(ITEM_CODE_ITEM, 1, 100, {"item_tax_template": reduced_rate}),
			], [(SALES_TAX, 17)])

		# Items under one HS code, apart by sale type and sales tax rate
		self.assertEqual([
			(d.invoice, d.hscode, d.sale_type, d.rate, d.base_taxable_total, d.retail_price, d.sales_tax)
			for d in get_report_rows(execute)
		], [
			(invoice.name, "9805.2000", " Goods at standard rate (default)", 17, 100, None, 17),
			(invoice.name, "9805.2000", "3rd Schedule Goods", 17, 200, 250, 42.5),
			(invoice.name, "9805.2000", " Goods at standard rate (default)", 10, 100, None, 10),
		])

	def test_sales_tax_as_an_amount(self):
		# Charged as an amount, the items stay together and the rate comes from the amounts
		make_taxed_invoice(REGISTERED, [(ITEM_CODE_ITEM, 1, 100), (SAME_CODE_ITEM, 1, 300)],
			[(SALES_TAX, 0, "Actual", None, {"tax_amount": 60})])

		self.assertEqual([(d.hscode, d.base_taxable_total, d.sales_tax, d.rate) for d in get_report_rows(execute)],
			[("9805.2000", 400, 60, 15)])

	def test_foreign_currency_invoice(self):
		make_taxed_invoice("_Test Customer USD", [("_Test Item", 1, 10)], [(SALES_TAX, 17), (FURTHER_TAX, 3)],
			currency="USD", conversion_rate=50, debit_to="_Test Receivable USD - _TC")

		row = get_report_rows(execute)[0]
		self.assertEqual((row.base_taxable_total, row.sales_tax, row.further_tax, row.rate), (500, 85, 15, 17))

	def test_columns(self):
		def get_fieldnames(**filters):
			return [d["fieldname"] for d in execute({**get_filters(), **filters})[0]]

		# The export has FBR's columns, without the links to the Customer and Sales Invoice
		self.assertIn("invoice", get_fieldnames())
		self.assertNotIn("sale_type", get_fieldnames())
		self.assertNotIn("invoice", get_fieldnames(for_export=1))
		self.assertIn("sale_type", get_fieldnames(for_export=1))
		self.assertIn("hscode", get_fieldnames())
		self.assertIn("hscode", get_fieldnames(for_export=1))

		self.assertRaises(frappe.ValidationError, execute, get_filters(from_date="2045-07-31", to_date="2045-07-01"))

	def test_without_tax_accounts(self):
		frappe.db.set_value("Company", COMPANY, {"sales_tax_account": None, "further_tax_account": None,
			"extra_tax_account": None})
		make_taxed_invoice(REGISTERED, [("_Test Item", 1, 100)], [(SALES_TAX, 17)])
		self.assertEqual(get_report_rows(execute), [])


def setup_tax_report_test(test_case, **company_accounts):
	# The Company is cached: clear it after the rollback too
	test_case.addCleanup(frappe.clear_document_cache, "Company", COMPANY)
	frappe.db.savepoint("before_test_tax_report")
	test_case.addCleanup(frappe.db.rollback, save_point="before_test_tax_report")
	frappe.db.set_value("Company", COMPANY, company_accounts)


def make_taxed_invoice(customer, items, taxes, **args):
	"""items: (item_code, qty, rate[, other row fields]); taxes: (account, rate[, charge type, row id, other fields])"""
	cost_center = args.pop("cost_center", None)
	si = create_sales_invoice(customer=customer, posting_date=args.pop("posting_date", "2045-07-15"), do_not_save=1,
		**args)
	si.cost_center = cost_center
	si.items = []
	for item in items:
		si.append("items", {
			"item_code": item[0],
			"qty": item[1],
			"rate": item[2],
			"income_account": "Sales - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"warehouse": "_Test Warehouse - _TC",
			**(item[3] if len(item) > 3 else {}),
		})

	for tax in taxes:
		si.append("taxes", {
			"account_head": tax[0],
			"rate": tax[1],
			"charge_type": tax[2] if len(tax) > 2 else "On Net Total",
			"row_id": tax[3] if len(tax) > 3 else None,
			"description": tax[0],
			"cost_center": "_Test Cost Center - _TC",
			**(tax[4] if len(tax) > 4 else {}),
		})

	si.insert()
	si.submit()
	return si


def make_hscode_test_items():
	for tariff_number in ("9805.2000", "9815.6000"):
		if not frappe.db.exists("Customs Tariff Number", tariff_number):
			frappe.get_doc({
				"doctype": "Customs Tariff Number",
				"tariff_number": tariff_number,
				"description": "_Test Tax Report",
			}).insert()

	if not frappe.db.exists("Item Group", HSCODE_ITEM_GROUP):
		frappe.get_doc({
			"doctype": "Item Group",
			"item_group_name": HSCODE_ITEM_GROUP,
			"parent_item_group": "All Item Groups",
			"customs_tariff_number": "9815.6000",
		}).insert()

	make_item(ITEM_CODE_ITEM, {"is_stock_item": 0, "customs_tariff_number": "9805.2000"})
	make_item(SAME_CODE_ITEM, {"is_stock_item": 0, "customs_tariff_number": "9805.2000"})
	make_item(GROUP_CODE_ITEM, {"is_stock_item": 0, "item_group": HSCODE_ITEM_GROUP})
	make_item(NO_CODE_ITEM, {"is_stock_item": 0})


def make_exempt_template(accounts):
	return make_item_tax_template("_Test Tax Report Exempt", {account: 0 for account in accounts})


def make_item_tax_template(title, tax_rates):
	if not frappe.db.exists("Item Tax Template", title):
		frappe.get_doc({
			"doctype": "Item Tax Template",
			"title": title,
			"taxes": [{"tax_type": account, "tax_rate": rate} for account, rate in tax_rates.items()],
		}).insert()

	return title


def make_return(invoice):
	return_invoice = make_sales_return(invoice.name)
	return_invoice.set_posting_time = 1
	return_invoice.posting_date = invoice.posting_date
	return_invoice.insert()
	return_invoice.submit()
	return return_invoice


def get_filters(**filters):
	return frappe._dict({
		"company": COMPANY,
		"from_date": "2045-07-01",
		"to_date": "2045-07-31",
		**filters,
	})


def get_report_rows(execute, **filters):
	return execute(get_filters(**filters))[1]
