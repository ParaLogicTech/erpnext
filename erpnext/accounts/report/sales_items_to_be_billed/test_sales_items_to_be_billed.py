# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, getdate, now_datetime

from erpnext.accounts.report.purchase_items_to_be_billed.purchase_items_to_be_billed import execute as execute_purchase
from erpnext.accounts.report.sales_items_to_be_billed.sales_items_to_be_billed import execute
from erpnext.tests.utils import make_restricted_user

test_dependencies = ["Project", "Cost Center"]

STOCK_ITEM = "_Test To Be Billed Stock Item"
SERVICE_ITEM = "_Test To Be Billed Service Item"
BUNDLE_ITEM = "_Test To Be Billed Bundle Item"
BRAND = "_Test To Be Billed Brand"
FROM_DATE = "2026-11-01"
TO_DATE = "2026-11-10"
COST_CENTER = "_Test Cost Center - _TC"
OTHER_COST_CENTER = "_Test Cost Center 2 - _TC"


class TestItemsToBeBilled(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		if not frappe.db.exists("Brand", BRAND):
			frappe.get_doc({"doctype": "Brand", "brand": BRAND}).insert()
		make_item(STOCK_ITEM, {"is_stock_item": 1, "brand": BRAND})
		make_item(SERVICE_ITEM, {"is_stock_item": 0, "item_group": "_Test Item Group Desktops"})
		make_item(BUNDLE_ITEM, {"is_stock_item": 0})
		frappe.db.set_value("Item", BUNDLE_ITEM, "is_product_bundle", 1)

	def setUp(self):
		frappe.db.savepoint("before_test_to_be_billed")
		self.addCleanup(frappe.db.rollback, save_point="before_test_to_be_billed")
		self.creation = now_datetime()

	def test_sales_orders_and_delivery_notes(self):
		order = self.make_order("Sales Order", "2026-11-02", [
			# Billed without delivery, partly billed
			{"item_code": SERVICE_ITEM, "qty": 10, "rate": 100, "billed_qty": 4, "billed_amt": 400, "skip_delivery_note": 1},
			# Billed through its delivery
			{"item_code": STOCK_ITEM, "qty": 5, "rate": 100},
			{"item_code": SERVICE_ITEM, "qty": 5, "rate": 100, "billed_qty": 3, "returned_qty": 2, "skip_delivery_note": 1},
		], sales_team=["_Test Sales Person", "_Test Sales Person 1"])
		self.make_order("Sales Order", "2026-11-02", [{"item_code": SERVICE_ITEM, "qty": 1, "skip_delivery_note": 1}], status="Closed")
		self.make_order("Sales Order", "2026-11-02", [{"item_code": SERVICE_ITEM, "qty": 1, "skip_delivery_note": 1}], docstatus=0)

		delivery = self.make_order("Delivery Note", "2026-11-03", [
			{"item_code": STOCK_ITEM, "qty": 5, "rate": 100, "sales_order": order},
			# Billed through its order
			{"item_code": SERVICE_ITEM, "qty": 1, "rate": 100, "sales_order": order},
			{"item_code": SERVICE_ITEM, "qty": 2, "rate": 50},
			{"item_code": BUNDLE_ITEM, "qty": 1, "rate": 300, "sales_order": order},
			{"item_code": STOCK_ITEM, "qty": 1, "rate": 100, "skip_sales_invoice": 1},
			# A discount line, and a row billed for more than its amount
			{"item_code": SERVICE_ITEM, "qty": 1, "rate": -100, "amount": -100},
			{"item_code": STOCK_ITEM, "qty": 2, "rate": 100, "billed_qty": 1, "billed_amt": 250},
		])
		self.make_order("Delivery Note", "2026-11-03", [{"item_code": STOCK_ITEM, "qty": 1}], skip_sales_invoice=1)

		columns, data = run_report()
		self.assertEqual([(d.doctype, d.name, d.item_code, d.remaining_qty, d.remaining_amt) for d in data], [
			("Sales Order", order, SERVICE_ITEM, 6, 600),
			("Delivery Note", delivery, STOCK_ITEM, 5, 500),
			("Delivery Note", delivery, SERVICE_ITEM, 2, 100),
			("Delivery Note", delivery, BUNDLE_ITEM, 1, 300),
			("Delivery Note", delivery, SERVICE_ITEM, 1, -100),
			("Delivery Note", delivery, STOCK_ITEM, 1, 0),
		])
		row = data[0]
		self.assertEqual((row.party, row.sales_person, row.billed_qty, row.billed_amt, row.rate), ("_Test Customer", "_Test Sales Person, _Test Sales Person 1", 4, 400, 100))
		self.assertEqual((row.delay_days, row.item_group, row.transaction_date), ((getdate() - getdate("2026-11-02")).days, "_Test Item Group Desktops", getdate("2026-11-02")))
		self.assertEqual(data[1].brand, BRAND)

		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("sales_person", fieldnames)
		for fieldname in ("project", "branch"):
			self.assertNotIn(fieldname, fieldnames)

		self.assertEqual([d.doctype for d in run_report(doctype="Sales Order")[1]], ["Sales Order"])
		self.assertEqual(len(run_report(doctype="Delivery Note")[1]), 5)
		self.assertRaises(frappe.ValidationError, run_report, from_date=TO_DATE, to_date=FROM_DATE)

	def test_cost_centers(self):
		# A delivery's item row over its header. Orders have no cost center field, so they don't match a filter.
		order = self.make_order("Sales Order", "2026-11-02", [
			{"item_code": SERVICE_ITEM, "qty": 1, "rate": 100, "skip_delivery_note": 1},
		])
		item_cost_center = self.make_order("Delivery Note", "2026-11-03", [
			{"item_code": STOCK_ITEM, "qty": 1, "rate": 100, "cost_center": OTHER_COST_CENTER},
		], cost_center=COST_CENTER)
		document_cost_center = self.make_order("Delivery Note", "2026-11-04", [{"item_code": STOCK_ITEM, "qty": 1, "rate": 100}],
			cost_center=COST_CENTER)

		columns, data = run_report()
		self.assertEqual([(d.name, d.cost_center) for d in data], [
			(order, None),
			(item_cost_center, OTHER_COST_CENTER),
			(document_cost_center, COST_CENTER),
		])
		self.assertIn("cost_center", [c["fieldname"] for c in columns])

		for cost_center, expected in [
			(COST_CENTER, [document_cost_center]),
			(OTHER_COST_CENTER, [item_cost_center]),
			("_Test Company - _TC", [item_cost_center, document_cost_center]),
		]:
			self.assertEqual([d.name for d in run_report(cost_center=cost_center)[1]], expected, cost_center)

	def test_user_permissions(self):
		self.make_order("Sales Order", "2026-11-02", [{"item_code": SERVICE_ITEM, "qty": 1, "skip_delivery_note": 1}], set_warehouse="_Test Warehouse - _TC")
		order = self.make_order("Sales Order", "2026-11-02", [{"item_code": SERVICE_ITEM, "qty": 1, "skip_delivery_note": 1}], set_warehouse="_Test Warehouse 1 - _TC")
		self.make_order("Delivery Note", "2026-11-03", [{"item_code": STOCK_ITEM, "qty": 1}], set_warehouse="_Test Warehouse - _TC")
		delivery = self.make_order("Delivery Note", "2026-11-03", [{"item_code": STOCK_ITEM, "qty": 1}], set_warehouse="_Test Warehouse 1 - _TC")
		self.assertEqual(len(run_report()[1]), 4)

		# Orders and deliveries go by their own User Permissions
		make_restricted_user(self, ["Sales User"], "Warehouse", "_Test Warehouse 1 - _TC")
		self.assertEqual([d.name for d in run_report()[1]], [order, delivery])

	def test_qty_types(self):
		self.make_order("Sales Order", "2026-11-02", [{
			"item_code": SERVICE_ITEM, "qty": 10, "rate": 100, "billed_qty": 4, "billed_amt": 400, "skip_delivery_note": 1,
			"uom": "Box", "stock_uom": "Nos", "alt_uom": "Kg", "conversion_factor": 2, "stock_qty": 20, "alt_uom_size": 2, "alt_uom_qty": 40,
		}])

		for qty_field, expected in [
			("Transaction Qty", ("Box", 10, 4, 6, 100)),
			("Stock Qty", ("Nos", 20, 8, 12, 50)),
			("Contents Qty", ("Kg", 40, 16, 24, 25)),
		]:
			row = run_report(qty_field=qty_field)[1][0]
			self.assertEqual((row.uom, row.qty, row.billed_qty, row.remaining_qty, row.rate), expected, qty_field)

	def test_filters(self):
		order = self.make_order("Sales Order", "2026-11-02", [{"item_code": SERVICE_ITEM, "qty": 1, "rate": 100, "skip_delivery_note": 1}],
			sales_team=["_Test Sales Person"], branch="_Test Branch", project="_Test Project", transaction_type="_Test TBB Type",
			territory="_Test Territory")
		delivery = self.make_order("Delivery Note", "2026-11-05", [{"item_code": STOCK_ITEM, "qty": 1, "rate": 100}])

		for filters, expected in [
			({"name": order}, [order]),
			({"company": "_Test Company 1"}, []),
			({"branch": "_Test Branch"}, [order]),
			({"transaction_type": "_Test TBB Type"}, [order]),
			({"customer": "_Test Customer 1"}, []),
			({"from_date": "2026-11-03"}, [delivery]),
			({"to_date": "2026-11-04"}, [order]),
			({"territory": "All Territories"}, [order]),
			({"warehouse": "_Test Warehouse - _TC"}, [order, delivery]),
			({"warehouse": "Stores - _TC"}, []),
			({"project": "_Test Project"}, [order]),
			({"brand": BRAND}, [delivery]),
			({"item_source": "_Test TBB Source"}, []),
			({"item_code": STOCK_ITEM}, [delivery]),
			({"item_group": "_Test Item Group Desktops"}, [order]),
			({"customer_group": "All Customer Groups"}, [order, delivery]),
			({"customer_group": "_Test Customer Group 1"}, []),
			({"sales_person": "Sales Team"}, [order]),
		]:
			self.assertEqual([d.name for d in run_report(**filters)[1]], expected, filters)

		# A template's variants
		frappe.db.set_value("Item", STOCK_ITEM, "variant_of", SERVICE_ITEM)
		frappe.db.set_value("Item", SERVICE_ITEM, "has_variants", 1)
		self.assertEqual([d.name for d in run_report(item_code=SERVICE_ITEM)[1]], [delivery])

		fieldnames = [c["fieldname"] for c in run_report()[0]]
		self.assertIn("project", fieldnames)
		self.assertIn("branch", fieldnames)

	def test_names_shown(self):
		self.make_order("Sales Order", "2026-11-02", [{"item_code": SERVICE_ITEM, "qty": 1, "skip_delivery_note": 1}])

		for key, value in [("item_naming_by", "Item Name"), ("cust_master_name", "Naming Series")]:
			self.addCleanup(frappe.db.set_default, key, frappe.db.get_default(key))
			frappe.db.set_default(key, value)
		fieldnames = [c["fieldname"] for c in run_report()[0]]

		self.assertIn("party_name", fieldnames)
		self.assertNotIn("item_name", fieldnames)

	def test_purchase(self):
		order = self.make_order("Purchase Order", "2026-11-02", [
			# Services are billed against the order, stock items against the receipt
			{"item_code": SERVICE_ITEM, "qty": 4, "rate": 100, "billed_qty": 1, "billed_amt": 100},
			{"item_code": STOCK_ITEM, "qty": 4, "rate": 100},
		])
		receipt = self.make_order("Purchase Receipt", "2026-11-03", [
			{"item_code": STOCK_ITEM, "qty": 4, "rate": 100, "purchase_order": order},
			{"item_code": SERVICE_ITEM, "qty": 4, "rate": 100, "purchase_order": order},
			{"item_code": SERVICE_ITEM, "qty": 1, "rate": 100, "project": "_Test Project"},
		])

		columns, data = execute_purchase({"company": "_Test Company", "from_date": FROM_DATE, "to_date": TO_DATE, "supplier": "_Test Supplier"})
		self.assertEqual([(d.doctype, d.name, d.item_code, d.remaining_qty) for d in data], [
			("Purchase Order", order, SERVICE_ITEM, 3),
			("Purchase Receipt", receipt, STOCK_ITEM, 4),
			("Purchase Receipt", receipt, SERVICE_ITEM, 1),
		])
		self.assertEqual(data[0].party, "_Test Supplier")

		fieldnames = [c["fieldname"] for c in columns]
		self.assertNotIn("sales_person", fieldnames)
		# A row's own project, else the document's
		self.assertIn("project", fieldnames)
		self.assertEqual([d.project for d in data], [None, None, "_Test Project"])

		data = execute_purchase({"company": "_Test Company", "supplier_group": "_Test Supplier Group", "project": "_Test Project"})[1]
		self.assertEqual([d.name for d in data], [receipt])

		frappe.db.set_value("Purchase Order", order, "project", "_Test Project 1")
		data = execute_purchase({"company": "_Test Company", "doctype": "Purchase Order"})[1]
		self.assertEqual([(d.name, d.project) for d in data], [(order, "_Test Project 1")])

	def make_order(self, doctype, date, items, sales_team=None, docstatus=1, **values):
		# Inserted as they are: the report only reads them
		is_sales = doctype in ("Sales Order", "Delivery Note")
		party = {"customer": "_Test Customer", "customer_name": "_Test Customer"} if is_sales else {"supplier": "_Test Supplier", "supplier_name": "_Test Supplier"}
		date_field = "transaction_date" if doctype.endswith("Order") else "posting_date"

		self.creation = add_to_date(self.creation, seconds=1)
		name = insert(doctype, company="_Test Company", docstatus=docstatus, status=values.pop("status", "To Bill"),
			creation=self.creation, **{date_field: date}, **party, **values)
		for idx, item in enumerate(items, 1):
			qty = item.get("qty", 1)
			insert(f"{doctype} Item", **{
				"parent": name, "parenttype": doctype, "parentfield": "items", "idx": idx, "docstatus": docstatus,
				"item_name": item["item_code"], "warehouse": "_Test Warehouse - _TC", "uom": "Nos", "stock_uom": "Nos",
				"conversion_factor": 1, "stock_qty": qty, "alt_uom_qty": qty, "alt_uom_size": 1, "amount": qty * item.get("rate", 0),
				**item,
			})
		for sales_person in sales_team or []:
			insert("Sales Team", parent=name, parenttype=doctype, parentfield="sales_team", sales_person=sales_person)
		return name


def insert(doctype, **values):
	doc = frappe.get_doc({"doctype": doctype, **values})
	doc.name = frappe.generate_hash(length=10)
	doc.db_insert()
	return doc.name


def run_report(**filters):
	return execute({"company": "_Test Company", "customer": "_Test Customer", "from_date": FROM_DATE, "to_date": TO_DATE, **filters})
