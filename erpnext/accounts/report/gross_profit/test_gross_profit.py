# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.gross_profit.gross_profit import (
	execute,
	get_item_incoming_rate_data,
	update_item_valuation_rates,
)
from erpnext.tests.utils import make_restricted_user

test_dependencies = ["Project"]

ITEM = "_Test Gross Profit Item"
SERVICE = "_Test Gross Profit Service"
BUNDLE = "_Test Gross Profit Bundle"
WAREHOUSE = "_Test Warehouse - _TC"
DATE = "2026-11-10"


class TestGrossProfit(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		if not frappe.db.exists("Brand", "_Test Gross Profit Brand"):
			frappe.get_doc({"doctype": "Brand", "brand": "_Test Gross Profit Brand"}).insert()
		make_item(ITEM, {"is_stock_item": 1, "brand": "_Test Gross Profit Brand", "valuation_method": "FIFO"})
		make_item(SERVICE, {"is_stock_item": 0, "brand": "_Test Gross Profit Brand"})
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=20, rate=40, posting_date="2026-11-01")

	def setUp(self):
		frappe.db.savepoint("before_test_gross_profit")
		self.addCleanup(frappe.db.rollback, save_point="before_test_gross_profit")

	def test_invoice_with_stock(self):
		si = make_invoice(ITEM, 2, 100, update_stock=1, sales_team={"_Test Sales Person": 100})
		make_invoice(SERVICE, 1, 50)

		columns, data = run_report()
		self.assertEqual([get_values(d) for d in data], [(si.name, ITEM, 2, 200, 80, 120, 60, 150)])
		row = data[0]
		self.assertEqual((row.revenue_per_unit, row.cogs_per_unit, row.gross_profit_per_unit, row.sales_person), (100, 40, 60, "_Test Sales Person"))
		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("item_code", fieldnames)
		self.assertNotIn("split_percentage", fieldnames)
		self.assertNotIn("reference", fieldnames)

		# Non-stock items have no cost
		data = run_report(include_non_stock_items=1)[1]
		self.assertEqual(sorted(get_values(d)[1:] for d in data), sorted([(ITEM, 2, 200, 80, 120, 60, 150), (SERVICE, 1, 50, 0, 50, 100, 0)]))

		self.assertIn("allocated_percentage", [c["fieldname"] for c in run_report(sales_person="Sales Team")[0]])
		self.assertEqual(run_report(sales_person="_Test Sales Person 1")[1], [])

	def test_invoice_from_delivery_note(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice
		from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note

		dn = create_delivery_note(item_code=ITEM, warehouse=WAREHOUSE, qty=3, rate=100, posting_date=DATE)
		si = make_sales_invoice(dn.name)
		si.set_posting_time = 1
		si.posting_date = DATE
		si.insert()
		si.submit()

		data = run_report()[1]
		self.assertEqual([get_values(d) for d in data], [(si.name, ITEM, 3, 300, 120, 180, 60, 150)])

		# A credit note against the delivery has no cost
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		credit_note = make_sales_return(si.name)
		credit_note.set_posting_time = 1
		credit_note.posting_date = DATE
		credit_note.items[0].qty = -1
		credit_note.insert()
		credit_note.submit()
		data = run_report(sales_invoice=credit_note.name)[1]
		self.assertEqual([get_values(d)[2:5] for d in data], [(-1, -100, 0)])

	def test_delivery_note_from_invoice(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_delivery_note
		from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note

		frappe.db.set_value("Company", "_Test Company", "stock_delivered_but_not_billed", "_Test Bank - _TC")
		frappe.clear_document_cache("Company", "_Test Company")
		self.addCleanup(frappe.clear_document_cache, "Company", "_Test Company")

		si = make_invoice(ITEM, 3, 100)
		# Not delivered yet: no cost
		self.assertEqual([get_values(d)[2:5] for d in run_report()[1]], [(3, 300, 0)])

		dn = make_delivery_note(si.name)
		dn.update({"set_posting_time": 1, "posting_date": DATE})
		dn.items[0].qty = 2
		dn.insert()
		dn.submit()

		# Delivered after it was invoiced: the cost isn't held as unbilled, nothing would bill it
		self.assertIsNone(dn.items[0].unbilled_stock_account)
		self.assertEqual(create_delivery_note(item_code=ITEM, warehouse=WAREHOUSE, qty=1, posting_date=DATE).items[0].unbilled_stock_account,
			"_Test Bank - _TC")

		# The invoiced qty at the delivered rate
		self.assertEqual([get_values(d) for d in run_report(sales_invoice=si.name)[1]], [(si.name, ITEM, 3, 300, 120, 180, 60, 150)])

	def test_several_deliveries_from_invoice(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_delivery_note
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_stock_entry(item_code=ITEM, target="_Test Warehouse 1 - _TC", qty=1, rate=70, posting_date="2026-11-01")
		si = make_invoice(ITEM, 3, 100)
		for qty, warehouse in [(1, "_Test Warehouse 1 - _TC"), (2, WAREHOUSE)]:
			dn = make_delivery_note(si.name)
			dn.update({"set_posting_time": 1, "posting_date": DATE})
			dn.items[0].update({"qty": qty, "warehouse": warehouse})
			dn.insert()
			dn.submit()

		# The invoiced qty at the average rate of the deliveries: (70 + 2 * 40) / 3
		self.assertEqual([get_values(d)[4] for d in run_report(sales_invoice=si.name)[1]], [150])

	def test_bundle_delivered_from_invoice(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_delivery_note
		from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
		from erpnext.stock.doctype.item.test_item import make_item

		make_item(BUNDLE, {"is_stock_item": 0, "brand": "_Test Gross Profit Brand"})
		make_product_bundle(BUNDLE, [ITEM], qty=2)
		si = make_invoice(BUNDLE, 2, 300)
		self.assertEqual([get_values(d)[4] for d in run_report(sales_invoice=si.name)[1]], [0])

		dn = make_delivery_note(si.name)
		dn.update({"set_posting_time": 1, "posting_date": DATE})
		dn.insert()
		dn.submit()

		# Per bundle: 2 of the item at 40
		self.assertEqual([get_values(d)[2:5] for d in run_report(sales_invoice=si.name)[1]], [(2, 600, 160)])

	def test_sales_order_invoiced_then_delivered(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note, make_sales_invoice
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
		from erpnext.stock.doctype.delivery_note.delivery_note import (
			make_sales_invoice as make_invoice_from_delivery_note,
		)
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		frappe.db.set_value("Company", "_Test Company", "stock_delivered_but_not_billed", "_Test Bank - _TC")
		frappe.clear_document_cache("Company", "_Test Company")
		self.addCleanup(frappe.clear_document_cache, "Company", "_Test Company")

		make_stock_entry(item_code=ITEM, target="_Test Warehouse 1 - _TC", qty=1, rate=70, posting_date="2026-11-01")
		so = make_sales_order(item_code=ITEM, qty=4, rate=100, warehouse=WAREHOUSE, transaction_date=DATE)

		def submit(doc, qty, warehouse=None):
			doc.update({"set_posting_time": 1, "posting_date": DATE})
			doc.items[0].qty = qty
			if warehouse:
				doc.items[0].warehouse = warehouse
			doc.insert()
			doc.submit()
			return doc

		# One delivered (at 70) and invoiced from the Delivery Note
		first_delivery = submit(make_delivery_note(so.name), 1, warehouse="_Test Warehouse 1 - _TC")
		self.assertEqual(first_delivery.items[0].unbilled_stock_account, "_Test Bank - _TC")
		billed_by_delivery = submit(make_invoice_from_delivery_note(first_delivery.name), 1)

		# The rest invoiced from the Sales Order, then delivered from it: rows share only the Sales Order row
		si = submit(make_sales_invoice(so.name), 3)
		self.assertEqual([get_values(d)[4] for d in run_report(sales_invoice=si.name)[1]], [0])
		later_delivery = submit(make_delivery_note(so.name), 2)
		# Already invoiced: the cost goes to cost of goods sold, nothing would bill it
		self.assertIsNone(later_delivery.items[0].unbilled_stock_account)

		# The invoiced qty at the rate of the deliveries no invoice bills by row
		self.assertEqual([get_values(d)[4] for d in run_report(sales_invoice=si.name)[1]], [120])
		self.assertEqual([get_values(d)[4] for d in run_report(sales_invoice=billed_by_delivery.name)[1]], [70])

	def test_split_billing(self):
		si = make_invoice(ITEM, 2, 100, update_stock=1)
		# Depreciation billing splits the cost between the customer and the insurer
		si.db_set("depreciation_type", "After Depreciation Amount")
		frappe.db.set_value("Sales Invoice Item", si.items[0].name, "depreciation_percentage", 30)

		columns, data = run_report()
		self.assertEqual((data[0].split_percentage, data[0].cogs), (70, 56))
		self.assertIn("split_percentage", [c["fieldname"] for c in columns])

		si.db_set("depreciation_type", "Depreciation Amount Only")
		self.assertEqual(run_report()[1][0].cogs, 24)

		frappe.db.set_value("Sales Invoice Item", si.items[0].name, "ignore_depreciation", 1)
		self.assertEqual(run_report()[1][0].cogs, 80)

	def test_grouping(self):
		si = make_invoice(ITEM, 2, 100, update_stock=1)
		other = make_invoice(ITEM, 1, 60, update_stock=1, customer="_Test Customer 1")

		columns, data = run_report(group_by_1="Group by Customer", group_by_2="Group by Invoice")
		total = data[0].totals
		self.assertEqual((total.reference, total.revenue, total.cogs, total.gross_profit), ("'Total'", 260, 120, 140))
		# Groups with the higher margin come first
		self.assertEqual([(d.group_value, d.totals.revenue, d.totals.cogs) for d in data[0].rows], [
			("_Test Customer", 200, 80), ("_Test Customer 1", 60, 40),
		])
		customer_group = data[0].rows[0]
		self.assertEqual(customer_group.totals.doc_type, "Customer")
		self.assertEqual((customer_group.totals.customer_name, customer_group.totals.customer_group), (
			frappe.db.get_value("Customer", "_Test Customer", "customer_name"), "_Test Customer Group",
		))
		invoice_group = customer_group.rows[0]
		self.assertEqual((invoice_group.totals.doc_type, invoice_group.totals.reference, invoice_group.totals.posting_date), ("Sales Invoice", si.name, frappe.utils.getdate(DATE)))
		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("reference", fieldnames)
		self.assertNotIn("parent", fieldnames)

		data = run_report(group_by_1="Group by Item", totals_only=1)[1]
		self.assertEqual([(d.reference, d.item_name, d.brand, d.cogs_per_unit) for d in data[0].rows], [(ITEM, ITEM, "_Test Gross Profit Brand", 40)])
		self.assertEqual(data[0].rows[0].doc_type, "Item")
		self.assertTrue(other.name)

	def test_filters(self):
		si = make_invoice(ITEM, 2, 100, update_stock=1)

		for filters in [
			{"customer": "_Test Customer"},
			{"customer_group": "_Test Customer Group"},
			{"item_group": "Products"},
			{"brand": "_Test Gross Profit Brand"},
			{"warehouse": WAREHOUSE},
			{"cost_center": "_Test Cost Center - _TC"},
			{"company": "_Test Company"},
		]:
			self.assertEqual(len(run_report(**filters)[1]), 1, filters)

		for filters in [
			{"customer": "_Test Customer 1"},
			{"brand": "_Test Brand"},
			{"project": "_Test Project"},
			{"has_project": 1},
			{"from_date": "2026-11-11", "to_date": "2026-11-12"},
		]:
			self.assertEqual(run_report(**filters)[1], [], filters)

		self.assertRaises(frappe.ValidationError, run_report, from_date="2026-11-12", to_date=DATE)

		# Without dates, an invoice's or project's rows whatever their dates; anything else needs From Date
		no_dates = {"from_date": None, "to_date": None}
		self.assertEqual(len(run_report(sales_invoice=si.name, **no_dates)[1]), 1)
		self.assertRaises(frappe.ValidationError, run_report, **no_dates)

	def test_user_permissions(self):
		make_invoice(ITEM, 2, 100, update_stock=1).db_set("cost_center", "_Test Cost Center - _TC")
		other = make_invoice(ITEM, 1, 100, update_stock=1)
		other.db_set("cost_center", "_Test Cost Center 2 - _TC")
		self.assertEqual(len(run_report()[1]), 2)

		# Rows go by the Sales Invoice's User Permissions
		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertEqual([d.parent for d in run_report()[1]], [other.name])

	def test_valuation_permission(self):
		make_invoice(ITEM, 2, 100, update_stock=1)
		frappe.db.set_single_value("Stock Settings", "restrict_stock_valuation_to_role", "Accounts Manager")

		# Cost of goods sold is valuation: only the role Stock Settings names may run the report
		make_restricted_user(self, ["Accounts User"])
		self.assertRaises(frappe.PermissionError, run_report)

		make_restricted_user(self, ["Accounts User", "Accounts Manager"])
		self.assertEqual(len(run_report()[1]), 1)

	def test_territory_filter(self):
		si = make_invoice(ITEM, 2, 100, update_stock=1)
		customer_territory = frappe.db.get_value("Customer", si.customer, "territory")
		invoice_territory = "_Test Territory Rest Of The World"
		self.assertNotEqual(customer_territory, invoice_territory)
		si.db_set("territory", invoice_territory)

		# The invoice's territory, as shown in the column
		self.assertEqual(len(run_report(territory=invoice_territory)[1]), 1)
		self.assertEqual(run_report(territory=customer_territory)[1], [])

	def test_incoming_rate_sources(self):
		rows = [
			frappe._dict({"doctype": "Sales Invoice", "name": "draft", "docstatus": 0, "update_stock": 1, "item_code": ITEM}),
			frappe._dict({"doctype": "Delivery Note", "name": "draft", "docstatus": 0, "item_code": ITEM}),
			frappe._dict({"doctype": "Sales Order", "name": "order", "item_code": ITEM}),
			frappe._dict({"doctype": "Quotation", "item_code": SERVICE, "transaction_date": DATE}),
			frappe._dict({"doctype": "Quotation"}),
		]
		data = get_item_incoming_rate_data(rows, get_last_purchase_rate=True)
		self.assertEqual(data.source_map, {
			0: (None, None), 1: (None, None),
			# Other documents use the last purchase rate
			2: ("item_last_purchase_rate", (ITEM, frappe.utils.getdate())),
			3: ("item_last_purchase_rate", (SERVICE, frappe.utils.getdate(DATE))),
		})
		self.assertEqual(data.item_last_purchase_rate[SERVICE, frappe.utils.getdate(DATE)], 0)

	def test_valuation_rates_with_document(self):
		from unittest.mock import patch

		import erpnext.accounts.report.gross_profit.gross_profit as gross_profit

		items = [frappe._dict({"item_code": ITEM})]
		with patch.object(gross_profit, "get_item_incoming_rate_data", wraps=get_item_incoming_rate_data) as get_data:
			update_item_valuation_rates(items, doc=frappe._dict({"doctype": "Quotation", "transaction_date": DATE}))

		# Each row is looked up with the document's fields
		args = get_data.call_args.args[0]
		self.assertEqual((args[0].doctype, args[0].item_code), ("Quotation", ITEM))


def make_invoice(item_code, qty, rate, update_stock=0, sales_team=None, customer="_Test Customer"):
	from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

	si = create_sales_invoice(item_code=item_code, qty=qty, rate=rate, update_stock=update_stock, posting_date=DATE,
		warehouse=WAREHOUSE, customer=customer, do_not_save=1)
	for sales_person, percentage in (sales_team or {}).items():
		si.append("sales_team", {"sales_person": sales_person, "allocated_percentage": percentage})
	si.insert()
	si.submit()
	return si


def run_report(**filters):
	return execute({"item_code": None, "from_date": DATE, "to_date": DATE, "brand": "_Test Gross Profit Brand", **filters})


def get_values(row):
	return (row.parent, row.item_code, row.qty, row.revenue, row.cogs, row.gross_profit, row.profit_margin, row.profit_markup)
