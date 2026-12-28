# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.buying.report.purchase_details.purchase_details import execute as execute_purchase_details
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.selling.report.sales_details.sales_details import SalesPurchaseDetailsReport, execute
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.tests.utils import make_restricted_user

test_dependencies = ["Project"]

CUSTOMER = "_Test Sales Details Customer"
ITEM = "_Test Sales Details Item"
OTHER_ITEM = "_Test Sales Details Other Item"


class TestSalesDetails(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Brand", "_Test Sales Details Brand"):
			frappe.get_doc({"doctype": "Brand", "brand": "_Test Sales Details Brand"}).insert()
		make_item(ITEM, {"is_stock_item": 0, "brand": "_Test Sales Details Brand"})
		make_item(OTHER_ITEM, {"is_stock_item": 0, "item_group": "_Test Item Group Desktops"})
		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc({
				"doctype": "Customer",
				"customer_name": CUSTOMER,
				"customer_group": "_Test Customer Group",
				"territory": "_Test Territory",
			}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_sales_details")
		self.addCleanup(frappe.db.rollback, save_point="before_test_sales_details")

	def test_rows_and_taxes(self):
		si = make_invoice([(ITEM, 2, 100), (OTHER_ITEM, 1, 300)], tax_rate=10)
		other = make_invoice([(ITEM, 3, 100)])
		make_invoice([(ITEM, 5, 100)], customer="_Test Customer")

		columns, data = run_report(include_taxes=1)
		self.assertEqual([(d.parent, d.item_code, d.qty, d.base_net_rate, d.base_net_amount, d.tax_vat_rate, d.tax_vat, d.grand_total) for d in data], [
			(si.name, ITEM, 2, 100, 200, 10, 20, 220),
			(si.name, OTHER_ITEM, 1, 300, 300, 10, 30, 330),
			(other.name, ITEM, 3, 100, 300, 0, 0, 300),
		])
		self.assertEqual((data[0].brand, data[1].group, data[0].party, data[0].territory), (
			"_Test Sales Details Brand", "_Test Item Group Desktops", CUSTOMER, si.territory,
		))
		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("tax_vat", fieldnames)
		self.assertNotIn("reference", fieldnames)
		self.assertNotIn("allocated_percentage", fieldnames)

		# Basic, discount and tax exclusive values
		columns, data = run_report(show_basic_values=1, show_discount_values=1, show_tax_exclusive_values=1)
		fieldnames = [c["fieldname"] for c in columns]
		for fieldname in ("base_amount_before_discount", "base_total_discount", "discount_percentage", "base_rate", "base_tax_exclusive_rate", "base_net_rate"):
			self.assertIn(fieldname, fieldnames)
		self.assertEqual((data[0].base_rate, data[0].base_amount, data[0].discount_percentage), (100, 200, 0))

		# Quantities only
		columns, data = run_report(qty_only=1, include_taxes=1)
		fieldnames = [c["fieldname"] for c in columns]
		self.assertNotIn("base_net_amount", fieldnames)
		self.assertNotIn("grand_total", fieldnames)
		self.assertEqual([d.qty for d in data], [2, 1, 3])

	def test_filters(self):
		si = make_invoice([(ITEM, 2, 100), (OTHER_ITEM, 1, 300)])

		self.assertEqual(item_codes(item_group="_Test Item Group Desktops"), [OTHER_ITEM])
		self.assertEqual(item_codes(item_code=ITEM), [ITEM])
		self.assertEqual(item_codes(brand="_Test Sales Details Brand"), [ITEM])
		self.assertEqual(item_codes(name=si.name, customer_group="_Test Customer Group", territory=si.territory), [ITEM, OTHER_ITEM])
		self.assertEqual(item_codes(cost_center="_Test Cost Center - _TC"), [ITEM, OTHER_ITEM])
		# The second row was added without a warehouse
		self.assertEqual(item_codes(warehouse="_Test Warehouse - _TC"), [ITEM])
		self.assertEqual(item_codes(customer_group="_Test Customer Group 1"), [])
		self.assertEqual(item_codes(project="_Test Project"), [])
		self.assertEqual(item_codes(has_project=1), [])

		# Variants of a template
		frappe.db.set_value("Item", OTHER_ITEM, "variant_of", ITEM)
		frappe.db.set_value("Item", ITEM, "has_variants", 1)
		self.assertEqual(item_codes(item_code=ITEM), [OTHER_ITEM])

		self.assertRaises(frappe.ValidationError, run_report, from_date=nowdate(), to_date="2000-01-01")
		self.assertRaises(frappe.ValidationError, execute, {"doctype": "Sales Order", "cost_center": "_Test Cost Center - _TC"})
		self.assertRaises(frappe.ValidationError, execute, {})
		self.assertRaises(frappe.ValidationError, SalesPurchaseDetailsReport, {}, doctype="Quotation")

		# Without dates, an invoice's or project's rows whatever their dates; anything else needs From Date
		si.db_set({"posting_date": "2020-01-01", "project": "_Test Project"})
		no_dates = {"from_date": None, "to_date": None}
		self.assertEqual(item_codes(name=si.name, **no_dates), [ITEM, OTHER_ITEM])
		self.assertEqual(item_codes(project="_Test Project", **no_dates), [ITEM, OTHER_ITEM])
		self.assertEqual(item_codes(project="_Test Project"), [])
		self.assertRaises(frappe.ValidationError, run_report, **no_dates)

	def test_qty_fields(self):
		frappe.db.set_value("Item", ITEM, {"alt_uom": "_Test UOM 1", "alt_uom_size": 5})
		# Item caches outlive the rollback
		self.addCleanup(frappe.clear_document_cache, "Item", ITEM)
		frappe.clear_document_cache("Item", ITEM)

		make_invoice([(ITEM, 2, 100)])
		data = run_report(qty_field="Contents Qty")[1]
		self.assertEqual((data[0].qty, data[0].uom), (10, "_Test UOM 1"))
		data = run_report(qty_field="Transaction Qty")[1]
		self.assertEqual((data[0].qty, data[0].uom), (2, "Nos"))

	def test_grouping(self):
		si = make_invoice([(ITEM, 2, 100), (OTHER_ITEM, 1, 300)], tax_rate=10)
		other = make_invoice([(ITEM, 3, 100), (ITEM, 1, 100)])

		data = run_report(group_by_1="Group by Item", group_by_2="Group by Transaction", include_taxes=1)[1]
		self.assertEqual(flatten(data), [
			(0, "Total", 7, 900),
			(1, ITEM, 6, 600),
			(2, si.name, 2, 200),
			(3, si.name, 2, 200),
			(2, other.name, 4, 400),
			(3, other.name, 3, 300),
			(3, other.name, 1, 100),
			(1, OTHER_ITEM, 1, 300),
			(2, si.name, 1, 300),
			(3, si.name, 1, 300),
		])
		item_group = data[0].rows[0]
		self.assertEqual((item_group.totals.item_name, item_group.totals.brand, item_group.totals.tax_vat), (ITEM, "_Test Sales Details Brand", 20))
		# The tax rate averages the rows with tax
		self.assertEqual(item_group.totals.tax_vat_rate, 10)
		self.assertEqual(item_group.rows[0].totals.party, CUSTOMER)

		data = run_report(group_by_1="Group by Customer", totals_only=1)[1]
		self.assertEqual(flatten(data), [(0, "Total", 7, 900), (1, CUSTOMER, 7, 900)])
		self.assertEqual(data[0].rows[0].group, "_Test Customer Group")
		columns = [c["fieldname"] for c in run_report(group_by_1="Group by Customer", totals_only=1)[0]]
		self.assertNotIn("item_code", columns)
		self.assertNotIn("parent", columns)

		for group_by, value in [
			("Group by Customer Group", "_Test Customer Group"),
			("Group by Item Group", "Products"),
			("Group by Brand", "_Test Sales Details Brand"),
			("Group by Territory", si.territory),
		]:
			data = run_report(group_by_1=group_by, totals_only=1)[1]
			self.assertIn(value, [d.reference for d in data[0].rows])

		# Same items in a transaction are added together
		data = run_report(group_same_items=1)[1]
		self.assertEqual([(d.parent, d.item_code, d.qty) for d in data], [(si.name, ITEM, 2), (si.name, OTHER_ITEM, 1), (other.name, ITEM, 4)])

	def test_applies_to_item(self):
		si = make_invoice([(ITEM, 2, 100)])
		frappe.db.set_value("Sales Invoice", si.name, "applies_to_item", OTHER_ITEM)

		self.assertEqual(item_codes(applies_to_item=OTHER_ITEM), [ITEM])
		self.assertEqual(item_codes(applies_to_item=ITEM), [])
		data = run_report(group_by_1="Group by Applies To Item", totals_only=1)[1]
		self.assertEqual([(d.reference, d.item_name, d.group) for d in data[0].rows], [(OTHER_ITEM, OTHER_ITEM, "_Test Item Group Desktops")])

	def test_sales_person(self):
		si = make_invoice([(ITEM, 2, 100), (OTHER_ITEM, 1, 300)], tax_rate=10, sales_team={"_Test Sales Person": 60, "_Test Sales Person 1": 40})
		make_invoice([(ITEM, 3, 100)])

		columns, data = run_report(sales_person="_Test Sales Person", group_by_1="Group by Transaction")
		self.assertIn("allocated_percentage", [c["fieldname"] for c in columns])
		rows = data[0].rows[0].rows
		self.assertEqual([(d.item_code, d.allocated_percentage, d.base_net_amount, d.grand_total) for d in rows], [
			(ITEM, 60, 120, 132), (OTHER_ITEM, 60, 180, 198),
		])
		self.assertEqual((data[0].rows[0].totals.reference, data[0].rows[0].totals.base_net_amount, data[0].rows[0].totals.allocated_percentage), (si.name, 300, 60))
		self.assertEqual(item_codes(sales_person="Sales Team"), [ITEM, OTHER_ITEM])

		data = run_report(group_by_1="Group by Sales Person", totals_only=1)[1]
		self.assertEqual([(d.reference, d.qty) for d in data[0].rows], [("_Test Sales Person, _Test Sales Person 1", 3), (None, 3)])

	def test_other_doctypes(self):
		so = make_sales_order(customer=CUSTOMER, item_code=ITEM, qty=4, rate=100)
		data = run_report(doctype="Sales Order")[1]
		self.assertEqual([(d.parent, d.qty, d.base_net_amount) for d in data], [(so.name, 4, 400)])

		pi = make_purchase_invoice(item_code=ITEM, qty=3, rate=50, do_not_save=1)
		pi.bill_no = "_TEST-SD-BILL"
		pi.insert()
		pi.submit()
		columns, data, *_ = execute_purchase_details({
			"doctype": "Purchase Invoice", "company": "_Test Company", "supplier": "_Test Supplier",
			"item_code": ITEM, "from_date": nowdate(), "to_date": nowdate(),
		})
		self.assertEqual([(d.parent, d.party, d.bill_no, d.qty, d.base_net_amount) for d in data], [(pi.name, "_Test Supplier", "_TEST-SD-BILL", 3, 150)])
		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("bill_no", fieldnames)
		self.assertNotIn("sales_person", fieldnames)
		self.assertNotIn("territory", fieldnames)

		data = execute_purchase_details({
			"doctype": "Purchase Invoice", "company": "_Test Company", "supplier_group": "_Test Supplier Group",
			"item_code": ITEM, "group_by_1": "Group by Supplier Group", "totals_only": 1, "from_date": nowdate(),
		})[1]
		self.assertEqual([(d.reference_type, d.qty) for d in data[0].rows], [("Supplier Group", 3)])

	def test_user_permissions(self):
		make_invoice([(ITEM, 2, 100)], cost_center="_Test Cost Center - _TC")
		other = make_invoice([(ITEM, 3, 100)], cost_center="_Test Cost Center 2 - _TC")
		self.assertEqual(len(run_report()[1]), 2)

		# Rows go by the parent document's User Permissions
		make_restricted_user(self, ["Sales User"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertEqual([d.parent for d in run_report()[1]], [other.name])


def make_invoice(items, tax_rate=0, sales_team=None, customer=CUSTOMER, cost_center=None):
	si = create_sales_invoice(customer=customer, item_code=items[0][0], qty=items[0][1], rate=items[0][2], do_not_save=1)
	for item_code, qty, rate in items[1:]:
		si.append("items", {
			"item_code": item_code, "qty": qty, "rate": rate,
			"income_account": "Sales - _TC", "cost_center": "_Test Cost Center - _TC",
		})
	if tax_rate:
		si.append("taxes", {
			"charge_type": "On Net Total",
			"account_head": "_Test Account VAT - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"description": "VAT",
			"rate": tax_rate,
		})
	if cost_center:
		si.cost_center = cost_center
	for sales_person, percentage in (sales_team or {}).items():
		si.append("sales_team", {"sales_person": sales_person, "allocated_percentage": percentage})
	si.insert()
	si.submit()
	return si


def item_codes(**filters):
	return [d.item_code for d in run_report(**filters)[1]]


def flatten(data, depth=0):
	out = []
	for d in data:
		if d.get("_isGroup"):
			out.append((depth, d.totals.reference, d.totals.qty, d.totals.base_net_amount))
			out += flatten(d.rows, depth + 1)
		else:
			out.append((depth, d.reference, d.qty, d.base_net_amount))
	return out


def run_report(**filters):
	columns, data, *_ = execute({"doctype": "Sales Invoice", "company": "_Test Company", "customer": CUSTOMER, "from_date": nowdate(), "to_date": nowdate(), **filters})
	return columns, data
