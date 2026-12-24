# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, getdate, now_datetime

from erpnext.stock.report.purchase_items_to_be_received.purchase_items_to_be_received import execute as execute_purchase
from erpnext.stock.report.sales_items_to_be_delivered.sales_items_to_be_delivered import execute
from erpnext.stock.stock_availability import get_reservations_covered_by_production
from erpnext.stock.stock_balance import get_reserved_qty
from erpnext.tests.utils import make_restricted_user

test_dependencies = ["Project"]

STOCK_ITEM = "_Test To Be Delivered Stock Item"
SERVICE_ITEM = "_Test To Be Delivered Service Item"
ASSET_ITEM = "_Test To Be Delivered Asset Item"
BRAND = "_Test To Be Delivered Brand"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"
CUSTOMER = "_Test To Be Delivered Customer"


class TestItemsToBeDelivered(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		if not frappe.db.exists("Brand", BRAND):
			frappe.get_doc({"doctype": "Brand", "brand": BRAND}).insert()
		make_item(STOCK_ITEM, {"is_stock_item": 1, "brand": BRAND, "item_group": "_Test Item Group Desktops"})
		make_item(SERVICE_ITEM, {"is_stock_item": 0})
		make_item(ASSET_ITEM, {"is_stock_item": 0})
		frappe.db.set_value("Item", ASSET_ITEM, "is_fixed_asset", 1)
		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc({
				"doctype": "Customer", "customer_name": CUSTOMER, "customer_group": "_Test Customer Group", "territory": "_Test Territory",
			}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_to_be_delivered")
		self.addCleanup(frappe.db.rollback, save_point="before_test_to_be_delivered")
		self.creation = now_datetime()

	def test_sales_orders(self):
		order = self.make_order("Sales Order", "2026-11-02", [
			{"item_code": STOCK_ITEM, "qty": 10, "rate": 100, "delivered_qty": 4, "delivery_date": "2026-11-05"},
			{"item_code": ASSET_ITEM, "qty": 1, "rate": 500},
			# Services aren't delivered
			{"item_code": SERVICE_ITEM, "qty": 1, "rate": 100},
			{"item_code": STOCK_ITEM, "qty": 2, "delivered_qty": 2},
			{"item_code": STOCK_ITEM, "qty": 2, "skip_delivery_note": 1},
		], sales_team=["_Test Sales Person", "_Test Sales Person 1"], territory="_Test Territory")
		earlier = self.make_order("Sales Order", "2026-11-01", [{"item_code": STOCK_ITEM, "qty": 1, "rate": 100}])
		self.make_order("Sales Order", "2026-11-01", [{"item_code": STOCK_ITEM, "qty": 1}], status="Closed")
		self.make_order("Sales Order", "2026-11-01", [{"item_code": STOCK_ITEM, "qty": 1}], docstatus=0)
		self.make_order("Sales Order", "2026-11-01", [{"item_code": STOCK_ITEM, "qty": 1}], skip_delivery_note=1)
		# Delivered within the under-delivery allowance
		self.make_order("Sales Order", "2026-11-01", [{"item_code": STOCK_ITEM, "qty": 10, "delivered_qty": 9}],
			delivery_status="Delivered")
		insert("Bin", item_code=STOCK_ITEM, warehouse=WAREHOUSE, actual_qty=7)

		columns, data = run_report()
		self.assertEqual([(d.name, d.item_code, d.qty, d.completed_qty, d.remaining_qty, d.actual_qty) for d in data], [
			(earlier, STOCK_ITEM, 1, 0, 1, 7),
			(order, STOCK_ITEM, 10, 4, 6, 7),
			(order, ASSET_ITEM, 1, 0, 1, 0),
		])
		row = data[1]
		self.assertEqual((row.party, row.sales_person, row.territory, row.status, row.rate, row.amount), (
			CUSTOMER, "_Test Sales Person, _Test Sales Person 1", "_Test Territory", "To Deliver and Bill", 100, 1000,
		))
		self.assertEqual((row.brand, row.item_group, row.schedule_date), (BRAND, "_Test Item Group Desktops", getdate("2026-11-05")))
		# Delayed from the delivery date, else the order date
		self.assertEqual([d.delay_days for d in data[1:]], [(getdate() - getdate(date)).days for date in ("2026-11-05", "2026-11-02")])

		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("sales_person", fieldnames)
		self.assertIn("territory", fieldnames)
		self.assertEqual([c["label"] for c in columns if c["fieldname"] == "completed_qty"], ["Delivered"])
		for fieldname in ("project", "branch", "planned_qty"):
			self.assertNotIn(fieldname, fieldnames)

	def test_user_permissions(self):
		self.make_order("Sales Order", "2026-11-02", [{"item_code": STOCK_ITEM, "qty": 1}], set_warehouse=WAREHOUSE)
		order = self.make_order("Sales Order", "2026-11-02", [{"item_code": STOCK_ITEM, "qty": 1}], set_warehouse="_Test Warehouse 1 - _TC")
		self.assertEqual(len(run_report()[1]), 2)

		# Orders go by their own User Permissions
		make_restricted_user(self, ["Sales User"], "Warehouse", "_Test Warehouse 1 - _TC")
		self.assertEqual([d.name for d in run_report()[1]], [order])

	def test_qty_types(self):
		self.make_order("Sales Order", "2026-11-02", [{
			"item_code": STOCK_ITEM, "qty": 10, "rate": 100, "delivered_qty": 4,
			"uom": "Box", "stock_uom": "Nos", "alt_uom": "Kg", "conversion_factor": 2, "stock_qty": 20, "alt_uom_size": 2, "alt_uom_qty": 40,
		}])

		for qty_field, expected in [
			("Transaction Qty", ("Box", 10, 4, 6, 100)),
			("Stock Qty", ("Nos", 20, 8, 12, 50)),
			("Contents Qty", ("Kg", 40, 16, 24, 25)),
			# Stock Qty when not set, as in the form
			(None, ("Nos", 20, 8, 12, 50)),
		]:
			row = run_report(qty_field=qty_field)[1][0]
			self.assertEqual((row.uom, row.qty, row.completed_qty, row.remaining_qty, row.rate), expected, qty_field)

	def test_filters(self):
		order = self.make_order("Sales Order", "2026-11-02", [{"item_code": STOCK_ITEM, "qty": 1, "rate": 100}],
			sales_team=["_Test Sales Person"], branch="_Test Branch", project="_Test Project", transaction_type="_Test TBD Type",
			territory="_Test Territory")
		other = self.make_order("Sales Order", "2026-11-03", [{"item_code": ASSET_ITEM, "qty": 1, "rate": 100, "warehouse": "Stores - _TC"}])

		for filters, expected in [
			({"name": order}, [order]),
			({"company": "_Test Company 1"}, []),
			({"branch": "_Test Branch"}, [order]),
			({"transaction_type": "_Test TBD Type"}, [order]),
			({"customer": "_Test Customer 1"}, []),
			({"customer_group": "All Customer Groups"}, [order, other]),
			({"customer_group": "_Test Customer Group 1"}, []),
			({"territory": "All Territories"}, [order]),
			({"sales_person": "Sales Team"}, [order]),
			({"item_code": ASSET_ITEM}, [other]),
			({"item_group": "_Test Item Group Desktops"}, [order]),
			({"brand": BRAND}, [order]),
			({"item_source": "_Test TBD Source"}, []),
			({"project": "_Test Project"}, [order]),
			({"warehouse": "All Warehouses - _TC"}, [other]),
		]:
			self.assertEqual([d.name for d in run_report(**filters)[1]], expected, filters)

		# A template's variants
		frappe.db.set_value("Item", STOCK_ITEM, "variant_of", SERVICE_ITEM)
		frappe.db.set_value("Item", SERVICE_ITEM, "has_variants", 1)
		self.assertEqual([d.name for d in run_report(item_code=SERVICE_ITEM)[1]], [order])

		fieldnames = [c["fieldname"] for c in run_report()[0]]
		self.assertIn("project", fieldnames)
		self.assertIn("branch", fieldnames)

	def test_names_shown(self):
		self.make_order("Sales Order", "2026-11-02", [{"item_code": STOCK_ITEM, "qty": 1}])

		for key, value in [("item_naming_by", "Item Name"), ("cust_master_name", "Naming Series")]:
			self.addCleanup(frappe.db.set_default, key, frappe.db.get_default(key))
			frappe.db.set_default(key, value)
		fieldnames = [c["fieldname"] for c in run_report()[0]]

		self.assertIn("party_name", fieldnames)
		self.assertNotIn("item_name", fieldnames)

	def test_product_bundles(self):
		# 4 bundles of 3 stock items and an asset each, 1 bundle delivered
		order = self.make_order("Sales Order", "2026-11-02", [
			{"item_code": SERVICE_ITEM, "qty": 4, "rate": 100, "delivered_qty": 1},
			{"item_code": STOCK_ITEM, "qty": 2},
		])
		bundle_row = frappe.db.get_value("Sales Order Item", {"parent": order, "idx": 1})
		for idx, (item_code, qty) in enumerate([(STOCK_ITEM, 12), (ASSET_ITEM, 4)], 1):
			insert("Bundled Item", **{
				"parent": order, "parenttype": "Sales Order", "parentfield": "bundled_items", "idx": idx,
				"parent_item": SERVICE_ITEM, "parent_detail_docname": bundle_row, "item_code": item_code,
				"item_name": item_code, "qty": qty, "uom": "Nos", "warehouse": OTHER_WAREHOUSE,
			})

		# The bundle's stock items take the bundle row's place
		columns, data = run_report()
		self.assertEqual([(d.item_code, d.warehouse, d.product_bundle, d.qty, d.completed_qty, d.remaining_qty) for d in data], [
			(STOCK_ITEM, OTHER_WAREHOUSE, SERVICE_ITEM, 12, 3, 9),
			(STOCK_ITEM, WAREHOUSE, None, 2, 0, 2),
		])
		self.assertIn("product_bundle", [c["fieldname"] for c in columns])
		self.assertEqual(data[0].remaining_qty, get_reserved_qty(STOCK_ITEM, OTHER_WAREHOUSE))

		self.assertEqual([d.order_item for d in run_report(warehouse=OTHER_WAREHOUSE)[1]], [data[0].order_item])
		self.assertEqual([d.qty for d in run_report(item_code=STOCK_ITEM, qty_field="Transaction Qty")[1]], [12, 2])

	def test_planned_by_work_orders(self):
		order = self.make_order("Sales Order", "2026-11-02", [
			{"item_code": STOCK_ITEM, "qty": 10, "delivered_qty": 2, "uom": "Box", "conversion_factor": 2, "stock_qty": 20},
			{"item_code": STOCK_ITEM, "qty": 5},
		], delivery_status="To Deliver")
		planned_row = frappe.db.get_value("Sales Order Item", {"parent": order, "idx": 1})
		insert("Work Order", **{
			"company": "_Test Company", "docstatus": 1, "status": "In Process", "production_status": "To Produce",
			"production_item": STOCK_ITEM, "fg_warehouse": WAREHOUSE, "qty": 15, "producible_qty": 15,
			"sales_order": order, "sales_order_item": planned_row,
		})
		packing_slip = insert("Packing Slip", company="_Test Company", docstatus=1, status="In Stock", warehouse=WAREHOUSE)
		insert("Packing Slip Item", **{
			"parent": packing_slip, "parenttype": "Packing Slip", "parentfield": "items", "docstatus": 1,
			"item_code": STOCK_ITEM, "stock_qty": 4, "sales_order": order, "sales_order_item": planned_row,
		})

		# 16 still to deliver in the stock UOM, 4 of them packed: its Work Order will produce the other 12
		columns, data = run_report()
		self.assertEqual([d.planned_qty for d in data], [12, 0])
		self.assertIn("planned_qty", [c["fieldname"] for c in columns])
		self.assertEqual([d.planned_qty for d in run_report(qty_field="Transaction Qty")[1]], [6, 0])

		data = run_report(planned_by_work_orders=1)[1]
		self.assertEqual([(d.name, d.planned_qty) for d in data], [(order, 12)])
		covered_qty = get_reservations_covered_by_production([STOCK_ITEM], [WAREHOUSE])[STOCK_ITEM, WAREHOUSE]
		self.assertEqual(sum(covered_qty.values()), 12)

	def test_purchase(self):
		order = self.make_order("Purchase Order", "2026-11-02", [
			{"item_code": STOCK_ITEM, "qty": 4, "rate": 100, "received_qty": 1, "schedule_date": "2026-11-10"},
			{"item_code": SERVICE_ITEM, "qty": 4, "rate": 100},
		])

		columns, data = execute_purchase({"company": "_Test Company", "name": order, "supplier": "_Test Supplier", "supplier_group": "_Test Supplier Group"})
		self.assertEqual([(d.name, d.item_code, d.remaining_qty, d.party, d.schedule_date) for d in data], [
			(order, STOCK_ITEM, 3, "_Test Supplier", getdate("2026-11-10")),
		])
		fieldnames = [c["fieldname"] for c in columns]
		self.assertNotIn("sales_person", fieldnames)
		self.assertNotIn("territory", fieldnames)
		self.assertEqual([c["label"] for c in columns if c["fieldname"] == "completed_qty"], ["Received"])

		# A row's own project, else the order's
		frappe.db.set_value("Purchase Order Item", {"parent": order, "item_code": STOCK_ITEM}, "project", "_Test Project")
		columns, data = execute_purchase({"company": "_Test Company", "name": order, "project": "_Test Project"})
		self.assertEqual([d.project for d in data], ["_Test Project"])
		self.assertIn("project", [c["fieldname"] for c in columns])

		frappe.db.set_value("Purchase Order Item", {"parent": order}, "project", None)
		frappe.db.set_value("Purchase Order", order, "project", "_Test Project 1")
		self.assertEqual([d.project for d in execute_purchase({"company": "_Test Company", "name": order})[1]], ["_Test Project 1"])

	def test_cost_center_needs_the_field(self):
		# Standard orders, requests and Work Orders have no cost center: some sites add one as a custom field
		self.assertRaises(frappe.ValidationError, run_report, cost_center="_Test Cost Center - _TC")

	def make_order(self, doctype, date, items, sales_team=None, docstatus=1, **values):
		# Inserted as they are: the report only reads them
		party = {"customer": CUSTOMER, "customer_name": CUSTOMER} if doctype == "Sales Order" else {"supplier": "_Test Supplier", "supplier_name": "_Test Supplier"}
		if doctype == "Sales Order":
			values.setdefault("delivery_status", "To Deliver")

		self.creation = add_to_date(self.creation, seconds=1)
		name = insert(doctype, company="_Test Company", docstatus=docstatus, status=values.pop("status", "To Deliver and Bill"),
			creation=self.creation, transaction_date=date, **party, **values)
		for idx, item in enumerate(items, 1):
			qty = item.get("qty", 1)
			insert(f"{doctype} Item", **{
				"parent": name, "parenttype": doctype, "parentfield": "items", "idx": idx, "docstatus": docstatus,
				"item_name": item["item_code"], "warehouse": WAREHOUSE, "uom": "Nos", "stock_uom": "Nos",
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
	return execute({"company": "_Test Company", "customer": CUSTOMER, "qty_field": "Stock Qty", **filters})
