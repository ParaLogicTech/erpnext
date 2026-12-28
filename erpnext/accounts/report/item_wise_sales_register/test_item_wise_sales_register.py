from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from erpnext.accounts.report.item_wise_sales_register.item_wise_sales_register import execute
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice as make_sales_invoice_from_order
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.utils import make_restricted_user

test_dependencies = ["Customer", "Item", "Project", "Cost Center"]

POSTING_DATE = "2045-06-15"
VAT = {
	"charge_type": "On Net Total",
	"account_head": "_Test Account VAT - _TC",
	"description": "VAT",
	"rate": 10,
	"cost_center": "_Test Cost Center - _TC",
}
SHIPPING = {
	"charge_type": "Actual",
	"account_head": "_Test Account Shipping Charges - _TC",
	"description": "Shipping",
	"tax_amount": 30,
	"cost_center": "_Test Cost Center - _TC",
}


def make_invoice(items, taxes=(), **kwargs):
	si = frappe.get_doc({
		"doctype": "Sales Invoice",
		"company": "_Test Company",
		"customer": "_Test Customer",
		"debit_to": "Debtors - _TC",
		"currency": "INR",
		"conversion_rate": 1,
		"set_posting_time": 1,
		"posting_date": POSTING_DATE,
		"items": [{
			"item_code": item_code,
			"qty": qty,
			"rate": rate,
			"warehouse": "_Test Warehouse - _TC",
			"income_account": "Sales - _TC",
			"cost_center": "_Test Cost Center - _TC",
		} for item_code, qty, rate in items],
		"taxes": [dict(tax) for tax in taxes],
		**kwargs,
	})
	si.insert()
	si.submit()
	return si


def run_report(**filters):
	return execute(frappe._dict({
		"company": "_Test Company",
		"from_date": POSTING_DATE,
		"to_date": POSTING_DATE,
		**filters,
	}))


def get_rows(**filters):
	return [row for row in run_report(**filters)[1] if row and not row.get("bold")]


class TestItemWiseSalesRegister(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_item_wise_sales_register")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_wise_sales_register")

	def test_item_taxes(self):
		si = make_invoice([("_Test Item", 2, 100), ("_Test Item 2", 1, 300)], [VAT, SHIPPING])
		columns, data = run_report()[:2]

		self.assertEqual(
			[(row.item_code, row.stock_qty, row.rate, row.amount, row.vat_amount, row.shipping_amount, row.total_tax, row.total)
				for row in data],
			[("_Test Item", 2, 100, 200, 20, 12, 32, 232), ("_Test Item 2", 1, 300, 300, 30, 18, 48, 348)],
		)
		self.assertEqual((data[0].vat_rate, data[0].shipping_rate), (10, "NA"))
		self.assertEqual((data[0].invoice, data[0].customer, data[0].income_account), (si.name, "_Test Customer", "Sales - _TC"))

		fieldnames = [c["fieldname"] for c in columns]
		self.assertLess(fieldnames.index("shipping_amount"), fieldnames.index("vat_rate"))
		self.assertLess(fieldnames.index("vat_amount"), fieldnames.index("total_tax"))
		self.assertEqual((fieldnames[-1], data[0].company), ("company", "_Test Company"))

	def test_repeated_item_shares_its_tax(self):
		make_invoice([("_Test Item", 2, 100), ("_Test Item", 1, 100)], [VAT])
		self.assertEqual([(row.amount, row.vat_amount) for row in get_rows()], [(200, 20), (100, 10)])

	def test_tax_on_item_without_net_amount(self):
		si = make_invoice([("_Test Item", 1, 100), ("_Test Item 2", 1, 0), ("_Test Item 2", 1, 0)], [VAT])
		tax = si.taxes[0]
		tax.item_wise_tax_detail = frappe.as_json({"_Test Item": [10, 10], "_Test Item 2": [15, 30]})
		frappe.db.set_value("Sales Taxes and Charges", tax.name, {
			"item_wise_tax_detail": tax.item_wise_tax_detail,
			"base_tax_amount_after_discount_amount": 40,
		})

		# the item's tax is shared evenly by its rows
		self.assertEqual([row.vat_amount for row in get_rows()], [10, 15, 15])

	def test_taxes_with_the_same_description(self):
		other_vat = dict(VAT, account_head="_Test Account Service Tax - _TC", rate=5)
		make_invoice([("_Test Item", 2, 100)], [VAT, other_vat])
		row = get_rows()[0]
		self.assertEqual((row.vat_amount, row.vat_rate, row.total_tax), (30, "NA", 30))

	def test_project_from_invoice(self):
		si = make_invoice([("_Test Item", 1, 100), ("_Test Item 2", 1, 200)], project="_Test Project")
		frappe.db.set_value("Sales Invoice Item", si.items[0].name, "project", "")
		frappe.db.set_value("Sales Invoice Item", si.items[1].name, "project", None)
		self.assertEqual([row.project for row in get_rows()], ["_Test Project", "_Test Project"])

	def test_actual_charge_without_breakup(self):
		si = make_invoice([("_Test Item", 2, 100), ("_Test Item 2", 1, 300)], [SHIPPING])
		frappe.db.set_value("Sales Taxes and Charges", si.taxes[0].name, "item_wise_tax_detail", "")

		# shared by each row's net amount, also when a filter leaves rows out
		self.assertEqual([row.shipping_amount for row in get_rows()], [12, 18])
		self.assertEqual([row.shipping_amount for row in get_rows(item_code="_Test Item 2")], [18])

	def test_bill_to_customer(self):
		make_invoice([("_Test Item", 1, 100)])
		other = make_invoice([("_Test Item", 1, 100)], bill_to="_Test Customer 1")

		self.assertEqual([row.customer for row in get_rows(customer="_Test Customer 1")], ["_Test Customer 1"])
		self.assertEqual([row.invoice for row in get_rows(customer="_Test Customer 1")], [other.name])

		frappe.db.set_value("Customer", "_Test Customer 1", "customer_group", "_Test Customer Group 1")
		self.assertEqual([row.invoice for row in get_rows(customer_group="_Test Customer Group 1")], [other.name])
		self.assertEqual(len(get_rows(customer_group="All Customer Groups")), 2)

	def test_delivery_note_from_sales_order(self):
		# billed before delivery
		so = make_sales_order()
		si = make_sales_invoice_from_order(so.name)
		si.insert()
		si.submit()

		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=10, basic_rate=100)
		dn = make_delivery_note(so.name)
		dn.insert()
		dn.submit()

		row = get_rows(from_date=nowdate(), to_date=nowdate(), customer=so.customer)[0]
		self.assertEqual((row.sales_order, row.delivery_note), (so.name, dn.name))

	def test_item_filters(self):
		make_invoice([("_Test Item", 1, 100), ("_Test Item Home Desktop 100", 1, 200)])
		other = make_invoice([("_Test Item", 1, 300)], cost_center="_Test Cost Center 2 - _TC")
		frappe.db.set_value("Sales Invoice Item", other.items[0].name, "cost_center", "_Test Cost Center 2 - _TC")

		def amounts(**filters):
			return sorted(row.amount for row in get_rows(**filters))

		self.assertEqual(amounts(item_group="_Test Item Group Desktops"), [200])
		self.assertEqual(amounts(item_group="All Item Groups"), [100, 200, 300])
		self.assertEqual(amounts(item_code="_Test Item"), [100, 300])
		self.assertEqual(amounts(cost_center="_Test Cost Center 2 - _TC"), [300])
		self.assertEqual(amounts(cost_center="_Test Company - _TC"), [100, 200, 300])
		group = frappe.get_doc({
			"doctype": "Warehouse",
			"warehouse_name": "_Test Register Warehouse Group",
			"is_group": 1,
			"company": "_Test Company",
		}).insert()
		child = frappe.get_doc({
			"doctype": "Warehouse",
			"warehouse_name": "_Test Register Warehouse",
			"parent_warehouse": group.name,
			"company": "_Test Company",
		}).insert()
		frappe.db.set_value("Sales Invoice Item", other.items[0].name, "warehouse", child.name)
		self.assertEqual(amounts(warehouse=group.name), [300])
		self.assertEqual(amounts(owner="Administrator"), [100, 200, 300])
		self.assertEqual(amounts(owner="Guest"), [])
		self.assertEqual(amounts(to_date="2045-06-14"), [])

	@patch("erpnext.accounts.report.item_wise_sales_register.item_wise_sales_register.get_accounting_dimensions",
		return_value=[])
	def test_branch_filter(self, _get_accounting_dimensions):
		if not frappe.db.exists("Branch", "_Test Register Branch"):
			frappe.get_doc({"doctype": "Branch", "branch": "_Test Register Branch"}).insert()

		make_invoice([("_Test Item", 1, 100)])
		make_invoice([("_Test Item", 1, 300)], branch="_Test Register Branch")

		self.assertEqual([row.amount for row in get_rows(branch="_Test Register Branch")], [300])
		self.assertIn("branch", [c["fieldname"] for c in run_report()[0]])
		self.assertNotIn("branch", [c["fieldname"] for c in run_report(to_date=POSTING_DATE, item_code="_Test Item 2")[0]])

	def test_group_by(self):
		si = make_invoice([("_Test Item", 1, 100), ("_Test Item 2", 1, 200)])
		make_invoice([("_Test Item", 1, 300)], customer="_Test Customer 1")
		no_territory = make_invoice([("_Test Item 2", 1, 400)], customer="_Test Customer 2")
		frappe.db.set_value("Sales Invoice", no_territory.name, "territory", None)

		columns, data, *_rest, skip_total_row = run_report(group_by="Customer")
		self.assertEqual(skip_total_row, 1)
		self.assertNotIn("customer", [c["fieldname"] for c in columns])

		totals = [(row.item_code, row.amount, round(row.percent_gt, 2)) for row in data if row and row.get("bold")]
		self.assertEqual(totals, [
			("_Test Customer", 300, 30), ("_Test Customer 1", 300, 30), ("_Test Customer 2", 400, 40), ("Total", 1000, 100),
		])
		# each group's rows, its total, then a blank row
		self.assertEqual([bool(row) and not row.get("bold") for row in data[:4]], [True, True, False, False])

		data = run_report(group_by="Territory")[1]
		self.assertEqual(
			[(row.item_code, row.amount) for row in data if row and row.get("bold")],
			[("Not Set", 400), (si.territory, 600), ("Total", 1000)],
		)

		data = run_report(group_by="Item")[1]
		self.assertEqual(
			[(row.invoice, row.amount) for row in data if row and row.get("bold")],
			[("_Test Item", 400), ("_Test Item 2", 600), ("Total", 1000)],
		)

	def test_user_permissions(self):
		make_invoice([("_Test Item", 1, 100)], cost_center="_Test Cost Center - _TC")
		other = make_invoice([("_Test Item", 1, 300)], cost_center="_Test Cost Center 2 - _TC")
		self.assertEqual(len(get_rows()), 2)

		# rows go by the Sales Invoice's own User Permissions
		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertEqual([row.invoice for row in get_rows()], [other.name])
