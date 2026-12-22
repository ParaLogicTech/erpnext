# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, now_datetime, nowdate

from erpnext.manufacturing.doctype.production_plan.production_plan import (
	get_items_for_material_requests,
	get_sales_orders,
)
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.item.test_item import create_item
from erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation import create_stock_reconciliation


class TestProductionPlan(IntegrationTestCase):
	def setUp(self):
		for item in ["Test Production Item 1", "Subassembly Item 1",
			"Raw Material Item 1", "Raw Material Item 2"]:
			create_item(item, valuation_rate=100)

			sr = frappe.db.get_value("Stock Reconciliation Item",
				{"item_code": item, "docstatus": 1}, "parent")
			if sr:
				sr_doc = frappe.get_doc("Stock Reconciliation", sr)
				sr_doc.cancel()

		create_item("Test Non Stock Raw Material", is_stock_item=0)
		for item, raw_materials in {"Subassembly Item 1": ["Raw Material Item 1", "Raw Material Item 2"],
			"Test Production Item 1": ["Raw Material Item 1", "Subassembly Item 1",
			"Test Non Stock Raw Material"]}.items():
			if not frappe.db.get_value("BOM", {"item": item}):
				make_bom(item=item, raw_materials=raw_materials)

	def test_production_plan(self):
		pln = create_production_plan(item_code="Test Production Item 1")
		# The subassembly is exploded into its raw materials
		self.assertEqual(get_mr_qty(pln), {"Raw Material Item 1": 2, "Raw Material Item 2": 1, "Test Non Stock Raw Material": 1})
		# As the form's "Submit Material Requests" option does
		pln.submit_material_request = 1
		pln.make_material_request()

		pln = frappe.get_doc("Production Plan", pln.name)
		self.assertEqual(pln.status, "Material Requested")
		material_requests = frappe.get_all("Material Request Item", fields=["parent"], distinct=True,
			filters={"production_plan": pln.name}, as_list=1)

		# One per Material Request Type, and the raw materials share one
		self.assertEqual(len(material_requests), 1)

		pln.make_work_order()
		work_orders = frappe.get_all("Work Order", fields=["name"],
			filters={"production_plan": pln.name}, as_list=1)

		self.assertEqual(len(work_orders), len(pln.po_items))

		for name in material_requests:
			mr = frappe.get_doc("Material Request", name[0])
			if mr.docstatus != 0:
				mr.cancel()

		for name in work_orders:
			mr = frappe.delete_doc("Work Order", name[0])

		pln = frappe.get_doc("Production Plan", pln.name)
		pln.cancel()

	def test_production_plan_for_existing_ordered_qty(self):
		sr1 = create_stock_reconciliation(item_code="Raw Material Item 1",
			target="_Test Warehouse - _TC", qty=1, rate=100)
		sr2 = create_stock_reconciliation(item_code="Raw Material Item 2",
			target="_Test Warehouse - _TC", qty=1, rate=100)

		pln = create_production_plan(item_code="Test Production Item 1", ignore_existing_ordered_qty=0)
		# Stock reduces the quantities, and rows down to 0 are kept
		self.assertEqual(get_mr_qty(pln), {"Raw Material Item 1": 1, "Raw Material Item 2": 0, "Test Non Stock Raw Material": 1})

		sr1.cancel()
		sr2.cancel()
		pln.cancel()

	def test_production_plan_without_non_stock_items(self):
		pln = create_production_plan(item_code="Test Production Item 1", include_non_stock_items=0)
		self.assertEqual(get_mr_qty(pln), {"Raw Material Item 1": 2, "Raw Material Item 2": 1})
		pln.cancel()

	def test_production_plan_without_multi_level(self):
		pln = create_production_plan(item_code="Test Production Item 1", include_exploded_items=0)
		self.assertEqual(get_mr_qty(pln), {"Raw Material Item 1": 1, "Subassembly Item 1": 1, "Test Non Stock Raw Material": 1})
		pln.cancel()

	def test_production_plan_without_multi_level_for_existing_ordered_qty(self):
		sr1 = create_stock_reconciliation(item_code="Raw Material Item 1",
			target="_Test Warehouse - _TC", qty=1, rate=100)
		sr2 = create_stock_reconciliation(item_code="Subassembly Item 1",
			target="_Test Warehouse - _TC", qty=1, rate=100)

		pln = create_production_plan(item_code="Test Production Item 1",
			include_exploded_items=0, ignore_existing_ordered_qty=0)
		self.assertEqual(get_mr_qty(pln), {"Raw Material Item 1": 0, "Subassembly Item 1": 0, "Test Non Stock Raw Material": 1})

		sr1.cancel()
		sr2.cancel()
		pln.cancel()

	def test_production_plan_sales_orders(self):
		item = "Test Production Item 1"
		so = make_sales_order(item_code=item, qty=5)
		sales_order = so.name
		sales_order_item = so.items[0].name

		pln = frappe.new_doc("Production Plan")
		pln.company = so.company
		pln.get_items_from = "Sales Order"

		pln.append("sales_orders", {
			"sales_order": so.name,
			"sales_order_date": so.transaction_date,
			"customer": so.customer,
			"grand_total": so.grand_total,
		})

		pln.get_so_items()
		pln.submit()
		pln.make_work_order()

		work_order = frappe.db.get_value("Work Order", {"sales_order": sales_order,
			"production_plan": pln.name, "sales_order_item": sales_order_item}, "name")

		wo_doc = frappe.get_doc("Work Order", work_order)
		wo_doc.update({
			"wip_warehouse": "_Test Warehouse 1 - _TC",
			"fg_warehouse": "_Test Warehouse - _TC",
		})
		wo_doc.submit()
		# Its reserved raw materials would lower the projected qty in other tests
		self.addCleanup(wo_doc.cancel)

		so_wo_qty = frappe.db.get_value("Sales Order Item", sales_order_item, "work_order_qty")
		self.assertEqual(so_wo_qty, 5)

		pln = frappe.new_doc("Production Plan")
		pln.update({
			"from_date": so.transaction_date,
			"to_date": so.transaction_date,
			"customer": so.customer,
			"item_code": item,
		})
		sales_orders = get_sales_orders(pln) or {}
		sales_orders = [d.get("name") for d in sales_orders if d.get("name") == sales_order]

		self.assertEqual(sales_orders, [])

	def test_pp_to_mr_customer_provided(self):
		# Material Request from Production Plan for Customer Provided
		create_item("CUST-0987", is_customer_provided_item=1, customer="_Test Customer", is_purchase_item=0)
		# Customer provided items don't get this material request type automatically
		frappe.db.set_value("Item", "CUST-0987", "default_material_request_type", "Customer Provided")
		create_item("Production Item CUST")
		for item, raw_materials in {"Production Item CUST": ["Raw Material Item 1", "CUST-0987"]}.items():
			if not frappe.db.get_value("BOM", {"item": item}):
				make_bom(item=item, raw_materials=raw_materials)
		production_plan = create_production_plan(item_code="Production Item CUST")
		production_plan.make_material_request()
		material_request = frappe.db.get_value("Material Request Item", {"production_plan": production_plan.name, "item_code": "CUST-0987"}, "parent")
		mr = frappe.get_doc("Material Request", material_request)
		self.assertEqual(mr.material_request_type, "Customer Provided")
		self.assertEqual(mr.customer, "_Test Customer")

	def test_production_plan_with_multi_level_bom(self):
		# |Item Code			|	Qty	|
		# |Test BOM 1	 		|	1	|
		# |	Test BOM 2		|	2	|
		# |		Test BOM 3	|	3	|

		for item_code in ["Test BOM 1", "Test BOM 2", "Test BOM 3", "Test RM BOM 1"]:
			create_item(item_code, is_stock_item=1)

		# created bom upto 3 level
		if not frappe.db.get_value("BOM", {"item": "Test BOM 3"}):
			make_bom(item="Test BOM 3", raw_materials=["Test RM BOM 1"], rm_qty=3)

		if not frappe.db.get_value("BOM", {"item": "Test BOM 2"}):
			make_bom(item="Test BOM 2", raw_materials=["Test BOM 3"], rm_qty=3)

		if not frappe.db.get_value("BOM", {"item": "Test BOM 1"}):
			make_bom(item="Test BOM 1", raw_materials=["Test BOM 2"], rm_qty=2)

		item_code = "Test BOM 1"
		pln = frappe.new_doc("Production Plan")
		pln.company = "_Test Company"
		pln.append("po_items", {
			"item_code": item_code,
			"stock_uom": frappe.db.get_value("Item", item_code, "stock_uom"),
			"bom_no": frappe.db.get_value("BOM", {"item": "Test BOM 1"}),
			"planned_qty": 3,
			"make_work_order_for_sub_assembly_items": 1,
		})

		pln.submit()
		pln.make_work_order()

		# last level sub-assembly work order produce qty
		to_produce_qty = frappe.db.get_value("Work Order",
			{"production_plan": pln.name, "production_item": "Test BOM 3"}, "qty")

		self.assertEqual(to_produce_qty, 18.0)
		pln.cancel()
		frappe.delete_doc("Production Plan", pln.name)


def get_mr_qty(pln):
	return {d.item_code: flt(d.quantity) for d in pln.mr_items}


def create_production_plan(**args):
	args = frappe._dict(args)

	pln = frappe.get_doc({
		"doctype": "Production Plan",
		"company": args.company or "_Test Company",
		"customer": args.customer or "_Test Customer",
		"posting_date": nowdate(),
		"include_non_stock_items": args.get("include_non_stock_items", 1),
		"include_subcontracted_items": args.get("include_subcontracted_items", 1),
		"ignore_existing_ordered_qty": args.get("ignore_existing_ordered_qty", 1),
		"po_items": [{
			"include_exploded_items": args.get("include_exploded_items", 1),
			"item_code": args.item_code,
			"stock_uom": frappe.db.get_value("Item", args.item_code, "stock_uom"),
			"bom_no": frappe.db.get_value("Item", args.item_code, "default_bom"),
			"planned_qty": args.planned_qty or 1,
			"planned_start_date": args.planned_start_date or now_datetime(),
		}],
	})
	mr_items = get_items_for_material_requests(pln.as_dict())
	for d in mr_items:
		pln.append("mr_items", d)

	if not args.do_not_save:
		pln.insert()
		if not args.do_not_submit:
			pln.submit()

	return pln


def make_bom(**args):
	args = frappe._dict(args)

	bom = frappe.get_doc({
		"doctype": "BOM",
		"is_default": 1,
		"item": args.item,
		"currency": args.currency or "USD",
		"quantity": args.quantity or 1,
		"company": args.company or "_Test Company",
	})

	for item in args.raw_materials:
		item_doc = frappe.get_doc("Item", item)

		bom.append("items", {
			"item_code": item,
			"qty": args.rm_qty or 1.0,
			"uom": item_doc.stock_uom,
			"stock_uom": item_doc.stock_uom,
			"rate": item_doc.valuation_rate or args.rate,
			"skip_transfer_for_manufacture": item_doc.skip_transfer_for_manufacture,
		})

	bom.insert(ignore_permissions=True)
	bom.submit()
	return bom
