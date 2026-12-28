# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_days, flt, today

test_dependencies = ["Item", "Sales Invoice", "Stock Entry", "Batch"]

from erpnext.manufacturing.doctype.work_order.test_work_order import make_wo_order_test_record
from erpnext.manufacturing.doctype.work_order.work_order import create_pick_list as create_pick_list_from_work_order
from erpnext.selling.doctype.sales_order.sales_order import create_pick_list as create_pick_list_from_sales_order
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.material_request.material_request import (
	create_pick_list as create_pick_list_from_material_request,
)
from erpnext.stock.doctype.material_request.material_request import (
	make_stock_entry as make_stock_entry_from_material_request,
)
from erpnext.stock.doctype.material_request.test_material_request import make_material_request
from erpnext.stock.doctype.pick_list.pick_list import (
	create_delivery_note,
	create_stock_entry,
	get_item_details,
	get_pending_work_orders,
	target_document_exists,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.doctype.stock_reconciliation.stock_reconciliation import EmptyStockReconciliationItemsError
from erpnext.tests.utils import get_user_without_roles

PICK_ITEM = "_Test Pick List Item"
BOX_ITEM = "_Test Pick List Box Item"
BUNDLE_ITEM = "_Test Pick List Bundle"
BUNDLE_PART = "_Test Pick List Bundle Part"
BUNDLE_FLUID = "_Test Pick List Bundle Fluid"
WAREHOUSE = "_Test Warehouse - _TC"
WAREHOUSE_1 = "_Test Warehouse 1 - _TC"


def make_pick_list_item(qty):
	"""An item with stock only in _Test Warehouse, so other tests' stock can't be picked instead"""
	from erpnext.stock.doctype.item.test_item import create_item

	item_code = PICK_ITEM
	create_item(item_code, is_stock_item=1, warehouse="_Test Warehouse - _TC")

	stock_qty = frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": "_Test Warehouse - _TC"}, "actual_qty")
	if flt(stock_qty) < qty:
		make_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=qty - flt(stock_qty), basic_rate=100)

	return item_code


def make_pick_list_bundle():
	"""A bundle of 2 parts, a fluid whose item and qty are entered on the order, and 1 non-stock item"""
	from erpnext.stock.doctype.item.test_item import create_item

	create_item(BUNDLE_ITEM, is_stock_item=0)
	for item_code, item_group in ((BUNDLE_PART, "_Test Item Group"), (BUNDLE_FLUID, "_Test Item Group Desktops")):
		make_item(item_code, {"is_stock_item": 1, "stock_uom": "_Test UOM 1", "item_group": item_group})

	if not frappe.db.exists("Product Bundle", {"new_item_code": BUNDLE_ITEM}):
		frappe.get_doc({
			"doctype": "Product Bundle",
			"new_item_code": BUNDLE_ITEM,
			"items": [
				{"type": "Item", "item_code": BUNDLE_PART, "qty": 2},
				{"type": "Item Group", "item_group": "_Test Item Group Desktops", "qty": 0},
				{"type": "Item", "item_code": "_Test Non Stock Item", "qty": 1},
			],
		}).insert()


def set_stock(item_code, warehouse, qty):
	stock_qty = get_actual_qty(item_code, warehouse)
	if qty > stock_qty:
		make_stock_entry(item_code=item_code, target=warehouse, qty=qty - stock_qty, basic_rate=100)
	elif qty < stock_qty:
		make_stock_entry(item_code=item_code, source=warehouse, qty=stock_qty - qty)


def get_actual_qty(item_code, warehouse):
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty"))


def make_bundle_order(bundles, fluid_qty, extra_items=None):
	items = [{"item_code": BUNDLE_ITEM, "qty": bundles, "rate": 100, "warehouse": WAREHOUSE, "delivery_date": today()}]
	so = frappe.get_doc({
		"doctype": "Sales Order",
		"customer": "_Test Customer",
		"company": "_Test Company",
		"items": items + (extra_items or []),
	}).insert()
	so.bundled_items[1].update({"item_code": BUNDLE_FLUID, "qty": fluid_qty})
	return so.submit()


class TestPickList(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_pick_list_item(10)
		make_item(BOX_ITEM, {
			"is_stock_item": 1,
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [dict(from_qty=1, from_uom="Box", to_uom="_Test UOM", to_qty=10)],
		})
		make_stock_entry(item_code=BOX_ITEM, target="_Test Warehouse - _TC", qty=100, basic_rate=10)
		make_pick_list_bundle()

	def test_create_stock_entry_permission(self):
		pick_list = make_pick_list([{"item_code": PICK_ITEM, "qty": 1}], purpose="Material Transfer").insert()
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, create_stock_entry, pick_list.name)

	def test_pick_list_picks_warehouse_for_each_item(self):
		item_code = make_pick_list_item(5)

		pick_list = frappe.get_doc({
			"doctype": "Pick List",
			"company": "_Test Company",
			"customer": "_Test Customer",
			"items_based_on": "Sales Order",
			"locations": [{
				"item_code": item_code,
				"qty": 5,
				"stock_qty": 5,
				"conversion_factor": 1,
				"sales_order": "_T-Sales Order-1",
				"sales_order_item": "_T-Sales Order-1_item",
			}],
		})
		pick_list.set_item_locations()

		self.assertEqual(pick_list.locations[0].item_code, item_code)
		self.assertEqual(pick_list.locations[0].warehouse, "_Test Warehouse - _TC")
		self.assertEqual(pick_list.locations[0].qty, 5)

	def test_pick_list_splits_row_according_to_warhouse_availability(self):
		try:
			frappe.get_doc({
				"doctype": "Stock Reconciliation",
				"company": "_Test Company",
				"purpose": "Opening Stock",
				"expense_account": "Temporary Opening - _TC",
				"items": [{
					"item_code": "_Test Item Warehouse Group Wise Reorder",
					"warehouse": "_Test Warehouse Group-C1 - _TC",
					"valuation_rate": 100,
					"qty": 5,
				}],
			}).submit()
		except EmptyStockReconciliationItemsError:
			pass

		try:
			frappe.get_doc({
				"doctype": "Stock Reconciliation",
				"company": "_Test Company",
				"purpose": "Opening Stock",
				"expense_account": "Temporary Opening - _TC",
				"items": [{
					"item_code": "_Test Item Warehouse Group Wise Reorder",
					"warehouse": "_Test Warehouse 2 - _TC",
					"valuation_rate": 400,
					"qty": 10,
				}],
			}).submit()
		except EmptyStockReconciliationItemsError:
			pass

		pick_list = frappe.get_doc({
			"doctype": "Pick List",
			"company": "_Test Company",
			"customer": "_Test Customer",
			"items_based_on": "Sales Order",
			"locations": [{
				"item_code": "_Test Item Warehouse Group Wise Reorder",
				"qty": 1000,
				"stock_qty": 1000,
				"conversion_factor": 1,
				"sales_order": "_T-Sales Order-1",
				"sales_order_item": "_T-Sales Order-1_item",
			}],
		})

		pick_list.set_item_locations()

		self.assertEqual(pick_list.locations[0].item_code, "_Test Item Warehouse Group Wise Reorder")
		self.assertEqual(pick_list.locations[0].warehouse, "_Test Warehouse Group-C1 - _TC")
		self.assertEqual(pick_list.locations[0].qty, 5)

		self.assertEqual(pick_list.locations[1].item_code, "_Test Item Warehouse Group Wise Reorder")
		self.assertEqual(pick_list.locations[1].warehouse, "_Test Warehouse 2 - _TC")
		self.assertEqual(pick_list.locations[1].qty, 10)

	def test_pick_list_shows_serial_no_for_serialized_item(self):
		try:
			stock_reconciliation = frappe.get_doc({
				"doctype": "Stock Reconciliation",
				"purpose": "Stock Reconciliation",
				"company": "_Test Company",
				"items": [{
					"item_code": "_Test Serialized Item",
					"warehouse": "_Test Warehouse - _TC",
					"valuation_rate": 100,
					"qty": 5,
					"serial_no": "123450\n123451\n123452\n123453\n123454",
				}],
			})

			stock_reconciliation.submit()
		except EmptyStockReconciliationItemsError:
			pass

		pick_list = frappe.get_doc({
			"doctype": "Pick List",
			"company": "_Test Company",
			"customer": "_Test Customer",
			"items_based_on": "Sales Order",
			"locations": [{
				"item_code": "_Test Serialized Item",
				"qty": 1000,
				"stock_qty": 1000,
				"conversion_factor": 1,
				"sales_order": "_T-Sales Order-1",
				"sales_order_item": "_T-Sales Order-1_item",
			}],
		})

		pick_list.set_item_locations()
		self.assertEqual(pick_list.locations[0].item_code, "_Test Serialized Item")
		self.assertEqual(pick_list.locations[0].warehouse, "_Test Warehouse - _TC")
		self.assertEqual(pick_list.locations[0].qty, 5)
		self.assertEqual(pick_list.locations[0].serial_no, "123450\n123451\n123452\n123453\n123454")

	def test_pick_list_for_items_from_multiple_sales_orders(self):
		item_code = make_pick_list_item(10)

		sales_order = frappe.get_doc({
				"doctype": "Sales Order",
				"customer": "_Test Customer",
				"company": "_Test Company",
				"items": [{
					"item_code": item_code,
					"qty": 10,
					"delivery_date": frappe.utils.today(),
				}],
			})
		sales_order.submit()

		pick_list = frappe.get_doc({
			"doctype": "Pick List",
			"company": "_Test Company",
			"customer": "_Test Customer",
			"items_based_on": "Sales Order",
			"locations": [{
				"item_code": item_code,
				"qty": 5,
				"stock_qty": 5,
				"conversion_factor": 1,
				"sales_order": "_T-Sales Order-1",
				"sales_order_item": "_T-Sales Order-1_item",
			}, {
				"item_code": item_code,
				"qty": 5,
				"stock_qty": 5,
				"conversion_factor": 1,
				"sales_order": sales_order.name,
				"sales_order_item": sales_order.items[0].name,
			}],
		})
		pick_list.set_item_locations()

		self.assertEqual(pick_list.locations[0].item_code, item_code)
		self.assertEqual(pick_list.locations[0].warehouse, "_Test Warehouse - _TC")
		self.assertEqual(pick_list.locations[0].qty, 5)
		self.assertEqual(pick_list.locations[0].sales_order_item, "_T-Sales Order-1_item")

		self.assertEqual(pick_list.locations[1].item_code, item_code)
		self.assertEqual(pick_list.locations[1].warehouse, "_Test Warehouse - _TC")
		self.assertEqual(pick_list.locations[1].qty, 5)
		self.assertEqual(pick_list.locations[1].sales_order_item, sales_order.items[0].name)

	def test_delivery_note_from_sales_order(self):
		so = frappe.get_doc({
			"doctype": "Sales Order",
			"customer": "_Test Customer",
			"company": "_Test Company",
			"items": [{"item_code": BOX_ITEM, "qty": 2, "uom": "Box", "delivery_date": today()}],
		}).submit()

		pick_list = create_pick_list_from_sales_order(so.name)
		# getting the same order again doesn't add its rows twice
		pick_list = create_pick_list_from_sales_order(so.name, pick_list)
		pick_uom = frappe.get_cached_value("Item", PICK_ITEM, "stock_uom")
		pick_list.append("locations", {"item_code": PICK_ITEM, "qty": 1, "stock_qty": 1, "conversion_factor": 1, "uom": pick_uom})
		pick_list.insert()
		self.assertEqual([
			(d.item_code, d.uom, d.qty, d.picked_qty, d.stock_picked_qty, d.warehouse, d.sales_order_item)
			for d in pick_list.locations
		], [
			(BOX_ITEM, "Box", 2, 2, 20, "_Test Warehouse - _TC", so.items[0].name),
			(PICK_ITEM, pick_uom, 1, 1, 1, "_Test Warehouse - _TC", None),
		])
		self.assertEqual(pick_list.title, frappe.db.get_value("Customer", "_Test Customer", "customer_name"))
		pick_list.submit()
		self.assertFalse(target_document_exists(pick_list.name, "Delivery"))

		dn = create_delivery_note(pick_list.name)
		self.assertEqual((dn.pick_list, dn.customer), (pick_list.name, "_Test Customer"))
		self.assertEqual([(d.item_code, d.uom, d.qty, d.warehouse, d.sales_order, d.sales_order_item) for d in dn.items], [
			(BOX_ITEM, "Box", 2, "_Test Warehouse - _TC", so.name, so.items[0].name),
			(PICK_ITEM, pick_uom, 1, "_Test Warehouse - _TC", None, None),
		])
		dn.insert()
		self.assertTrue(target_document_exists(pick_list.name, "Delivery"))

		dn.submit()
		dn.cancel()
		self.assertFalse(target_document_exists(pick_list.name, "Delivery"))

		# the order row delivered without the pick list is left out
		make_delivery_note(so.name).submit()
		dn = create_delivery_note(pick_list.name)
		self.assertEqual([d.item_code for d in dn.items], [PICK_ITEM])

	def test_delivery_note_from_manual_picks(self):
		make_stock_entry(item_code=PICK_ITEM, target="_Test Warehouse 1 - _TC", qty=2, basic_rate=100)
		so = frappe.get_doc({
			"doctype": "Sales Order",
			"customer": "_Test Customer",
			"company": "_Test Company",
			"items": [{"item_code": PICK_ITEM, "qty": 5, "delivery_date": today()}],
		}).submit()
		frappe.db.set_value("Sales Order Item", so.items[0].name, "quotation_item", "_Test Quotation Item")

		pick_list = create_pick_list_from_sales_order(so.name)
		pick_list.pick_manually = 1
		pick_list.locations[0].update({"qty": 3, "picked_qty": 3, "warehouse": "_Test Warehouse - _TC"})
		second_location = pick_list.locations[0].as_dict()
		second_location.update({"name": None, "idx": None, "qty": 2, "picked_qty": 2, "warehouse": "_Test Warehouse 1 - _TC"})
		pick_list.append("locations", second_location)
		pick_list.insert()
		self.assertEqual([(d.picked_qty, d.stock_qty, d.warehouse) for d in pick_list.locations], [
			(3, 3, "_Test Warehouse - _TC"),
			(2, 2, "_Test Warehouse 1 - _TC"),
		])
		pick_list.submit()

		# the order's mapper leaves 4 pending once 1 is delivered without the pick list
		dn = make_delivery_note(so.name)
		dn.items[0].qty = 1
		dn.submit()

		dn = create_delivery_note(pick_list.name)
		self.assertEqual([(d.qty, d.warehouse, d.sales_order_item, d.quotation_item) for d in dn.items], [
			(3, "_Test Warehouse - _TC", so.items[0].name, "_Test Quotation Item"),
			(1, "_Test Warehouse 1 - _TC", so.items[0].name, "_Test Quotation Item"),
		])
		self.assertIsNone(dn.set_warehouse)
		dn.insert()

	def test_pick_manually_checks_stock(self):
		pick_list = make_pick_list([{"item_code": BOX_ITEM, "uom": "Box", "conversion_factor": 10, "qty": 2}])
		pick_list.pick_manually = 1
		pick_list.locations[0].picked_qty = 10**6
		self.assertRaisesRegex(frappe.ValidationError, "is more than the", pick_list.insert)

		pick_list.locations[0].update({"picked_qty": 1, "warehouse": None})
		self.assertRaisesRegex(frappe.ValidationError, "Warehouse is required", pick_list.insert)

		pick_list.locations[0].warehouse = "_Test Warehouse - _TC"
		pick_list.insert()
		self.assertEqual((pick_list.locations[0].picked_qty, pick_list.locations[0].stock_picked_qty), (1, 10))

		# rows picking from the same warehouse are checked together
		available_qty = flt(frappe.db.get_value("Bin", {"item_code": BOX_ITEM, "warehouse": "_Test Warehouse - _TC"}, "actual_qty"))
		row = {
			"item_code": BOX_ITEM,
			"uom": "_Test UOM",
			"conversion_factor": 1,
			"qty": available_qty,
			"picked_qty": available_qty,
			"warehouse": "_Test Warehouse - _TC",
		}
		pick_list = frappe.get_doc({
			"doctype": "Pick List",
			"company": "_Test Company",
			"purpose": "Delivery",
			"pick_manually": 1,
			"locations": [row, row],
		})
		self.assertRaisesRegex(frappe.ValidationError, "is more than the", pick_list.insert)

	def test_packed_stock_is_not_picked(self):
		from erpnext.stock.doctype.packing_slip.test_packing_slip import (
			PACKING_MATERIAL,
			create_packing_slip,
			make_test_packing_items,
		)

		make_test_packing_items()
		item_code = make_item("_Test Pick List Packed Item", {"is_stock_item": 1}).name
		batch_item_code = make_item("_Test Pick List Packed Batch Item", {
			"is_stock_item": 1,
			"has_batch_no": 1,
			"create_new_batch": 1,
		}).name

		make_stock_entry(item_code=PACKING_MATERIAL, target=WAREHOUSE, qty=1, basic_rate=10)
		make_stock_entry(item_code=item_code, target=WAREHOUSE, qty=10, basic_rate=100)
		batch_no = make_stock_entry(item_code=batch_item_code, target=WAREHOUSE, qty=5, basic_rate=100).items[0].batch_no
		create_packing_slip(items=[
			{"item_code": item_code, "qty": 6},
			{"item_code": batch_item_code, "qty": 3, "batch_no": batch_no},
		], target_warehouse=WAREHOUSE_1)

		pick_list = make_pick_list([{"item_code": item_code, "qty": 10}])
		self.assertEqual([(d.warehouse, d.qty) for d in pick_list.locations], [(WAREHOUSE, 4), (None, 6)])

		for row in (
			{"item_code": item_code, "picked_qty": 1, "warehouse": WAREHOUSE_1},
			{"item_code": batch_item_code, "picked_qty": 1, "warehouse": WAREHOUSE_1, "batch_no": batch_no},
		):
			pick_list = make_pick_list([{"item_code": row["item_code"], "qty": 1}], pick_manually=1)
			pick_list.locations[0].update(row)
			self.assertRaisesRegex(frappe.ValidationError, "is more than the", pick_list.insert)

		# loose stock is still picked
		pick_list = make_pick_list([{"item_code": batch_item_code, "qty": 2}], pick_manually=1)
		pick_list.locations[0].update({"picked_qty": 2, "warehouse": WAREHOUSE, "batch_no": batch_no})
		pick_list.insert()

	def test_get_items_keeps_manual_picks(self):
		make_stock_entry(item_code=PICK_ITEM, target="_Test Warehouse 1 - _TC", qty=1, basic_rate=100)
		orders = [frappe.get_doc({
			"doctype": "Sales Order",
			"customer": "_Test Customer",
			"company": "_Test Company",
			"items": [{"item_code": PICK_ITEM, "qty": 1, "delivery_date": today()}],
		}).submit() for i in range(2)]

		pick_list = create_pick_list_from_sales_order(orders[0].name)
		pick_list.pick_manually = 1
		pick_list.locations[0].warehouse = "_Test Warehouse 1 - _TC"
		pick_list = create_pick_list_from_sales_order(orders[1].name, pick_list)
		self.assertEqual([(d.sales_order, d.warehouse, flt(d.picked_qty)) for d in pick_list.locations], [
			(orders[0].name, "_Test Warehouse 1 - _TC", 1),
			(orders[1].name, orders[1].items[0].warehouse, 0),
		])

	def test_delivery_note_keeps_the_order_customer(self):
		so = frappe.get_doc({
			"doctype": "Sales Order",
			"customer": "_Test Customer",
			"company": "_Test Company",
			"items": [{"item_code": PICK_ITEM, "qty": 1, "delivery_date": today()}],
		}).submit()

		# pick lists made before the order check could have no customer
		pick_list = create_pick_list_from_sales_order(so.name).insert()
		pick_list.db_set("customer", None)
		self.assertEqual(create_delivery_note(pick_list.name).customer, "_Test Customer")

	def test_sales_orders_share_the_customer_and_project(self):
		from erpnext.projects.doctype.project.test_project import create_project

		def make_order(customer="_Test Customer", project=None):
			return frappe.get_doc({
				"doctype": "Sales Order",
				"customer": customer,
				"company": "_Test Company",
				"project": project,
				"items": [{"item_code": PICK_ITEM, "qty": 1, "delivery_date": today(), "warehouse": "_Test Warehouse - _TC"}],
			}).submit()

		project_order = make_order(project=create_project().name)
		pick_list = create_pick_list_from_sales_order(project_order.name)
		self.assertEqual((pick_list.customer, pick_list.project), ("_Test Customer", project_order.project))

		pick_list.project = None
		self.assertRaisesRegex(frappe.ValidationError, "Sales Orders have Project", pick_list.insert)

		self.assertRaisesRegex(frappe.ValidationError, "must have the same Customer", create_pick_list_from_sales_order,
			make_order(customer="_Test Customer 1").name, create_pick_list_from_sales_order(project_order.name))
		self.assertRaisesRegex(frappe.ValidationError, "must have the same Project", create_pick_list_from_sales_order,
			make_order().name, create_pick_list_from_sales_order(project_order.name))

	def test_documents_take_the_pick_list_company_branch_and_project(self):
		from erpnext.projects.doctype.project.test_project import create_project

		frappe.defaults.set_user_default("company", "_Test Company 1")
		self.addCleanup(frappe.defaults.clear_user_default, "company")

		if not frappe.db.exists("Branch", "_Test Branch"):
			frappe.get_doc({"doctype": "Branch", "branch": "_Test Branch"}).insert()
		header = {"branch": "_Test Branch", "project": create_project().name}

		pick_list = make_pick_list([{"item_code": PICK_ITEM, "qty": 1}], customer="_Test Customer", **header).insert()
		dn = create_delivery_note(pick_list.name)
		self.assertEqual((dn.company, dn.branch, dn.project), ("_Test Company", "_Test Branch", header["project"]))

		pick_list = make_pick_list([{"item_code": PICK_ITEM, "qty": 1}], purpose="Material Transfer", **header).insert()
		se = create_stock_entry(pick_list.name)
		self.assertEqual((se["company"], se["branch"], se["project"]), ("_Test Company", "_Test Branch", header["project"]))

	def test_pick_from_parent_warehouse(self):
		make_stock_entry(item_code=PICK_ITEM, target="_Test Warehouse Group-C1 - _TC", qty=3, basic_rate=100)

		# the 2 not in stock under the parent warehouse stay as an unpicked row
		pick_list = make_pick_list([{"item_code": PICK_ITEM, "qty": 5}], parent_warehouse="_Test Warehouse Group - _TC")
		self.assertEqual([(d.warehouse, d.qty, d.picked_qty) for d in pick_list.locations], [
			("_Test Warehouse Group-C1 - _TC", 3, 3),
			(None, 2, 0),
		])
		pick_list.customer = "_Test Customer"
		pick_list.insert()
		dn = create_delivery_note(pick_list.name)
		self.assertEqual([(d.item_code, d.qty, d.warehouse) for d in dn.items], [(PICK_ITEM, 3, "_Test Warehouse Group-C1 - _TC")])

		item_code = make_item("_Test Pick List Out Of Stock Item", {"is_stock_item": 1}).name
		pick_list = make_pick_list([{"item_code": item_code, "qty": 5}], parent_warehouse="_Test Warehouse Group - _TC")
		pick_list.insert()
		self.assertEqual([(d.warehouse, d.qty, d.picked_qty) for d in pick_list.locations], [(None, 5, 0)])
		self.assertRaisesRegex(frappe.ValidationError, "Pick at least one item", pick_list.submit)
		# the failed submit left a newer timestamp on the document
		pick_list.reload()

		# picked once stock arrives
		make_stock_entry(item_code=item_code, target="_Test Warehouse Group-C1 - _TC", qty=5, basic_rate=100)
		pick_list.save()
		self.assertEqual([(d.warehouse, d.qty, d.picked_qty) for d in pick_list.locations], [
			("_Test Warehouse Group-C1 - _TC", 5, 5),
		])

	def test_picks_from_warehouses_of_its_branch(self):
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse

		for branch in ("_Test Branch", "_Test Branch 2"):
			if not frappe.db.exists("Branch", branch):
				frappe.get_doc({"doctype": "Branch", "branch": branch}).insert()

		item_code = make_item("_Test Pick List Branch Item", {"is_stock_item": 1}).name
		warehouses = {
			"_Test Branch": create_warehouse("_Test Pick List Branch Warehouse", {"branch": "_Test Branch"}),
			"_Test Branch 2": create_warehouse("_Test Pick List Other Branch Warehouse", {"branch": "_Test Branch 2"}),
			"": create_warehouse("_Test Pick List No Branch Warehouse"),
		}
		for warehouse in warehouses.values():
			make_stock_entry(item_code=item_code, target=warehouse, qty=2, basic_rate=100)

		def get_picked(**args):
			pick_list = make_pick_list([{"item_code": item_code, "qty": 10}], **args)
			return sorted((d.warehouse, d.picked_qty) for d in pick_list.locations if d.warehouse)

		self.assertEqual(get_picked(branch="_Test Branch"), sorted([(warehouses["_Test Branch"], 2), (warehouses[""], 2)]))
		self.assertEqual(get_picked(branch="_Test Branch", parent_warehouse="_Test Warehouse Group - _TC"),
			sorted([(warehouses["_Test Branch"], 2), (warehouses[""], 2)]))
		self.assertEqual(get_picked(), sorted((warehouse, 2) for warehouse in warehouses.values()))

		# a transfer can take stock from another branch
		self.assertEqual(get_picked(branch="_Test Branch", purpose="Material Transfer"),
			sorted((warehouse, 2) for warehouse in warehouses.values()))

	def test_picks_by_warehouse_stock_type(self):
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
		from erpnext.stock.utils import InvalidWarehouseStockType

		item_code = make_item("_Test Pick List Stock Type Item", {"is_stock_item": 1}).name
		warehouses = {"Available": create_warehouse("_Test Pick List Available Warehouse")}
		for stock_type in ("In Transit", "In Progress"):
			warehouse_type = f"_Test {stock_type}"
			if not frappe.db.exists("Warehouse Type", warehouse_type):
				frappe.get_doc({"doctype": "Warehouse Type", "name": warehouse_type, "stock_type": stock_type}).insert()
			warehouses[stock_type] = create_warehouse(f"_Test Pick List {stock_type} Warehouse", {"warehouse_type": warehouse_type})
		for warehouse in warehouses.values():
			make_stock_entry(item_code=item_code, target=warehouse, qty=2, basic_rate=100)

		def get_picked(purpose):
			pick_list = make_pick_list([{"item_code": item_code, "qty": 10}], purpose=purpose)
			return sorted(d.warehouse for d in pick_list.locations if d.warehouse)

		self.assertEqual(get_picked("Delivery"), [warehouses["Available"]])
		self.assertEqual(get_picked("Material Transfer"), sorted([warehouses["Available"], warehouses["In Progress"]]))

		pick_list = frappe.get_doc({
			"doctype": "Pick List",
			"company": "_Test Company",
			"purpose": "Material Transfer",
			"pick_manually": 1,
			"locations": [{"item_code": item_code, "qty": 1, "picked_qty": 1, "warehouse": warehouses["In Transit"]}],
		})
		self.assertRaises(InvalidWarehouseStockType, pick_list.validate_warehouse_stock_types)

	def test_picks_rejected_stock_only_under_a_rejected_parent_warehouse(self):
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
		from erpnext.stock.utils import InvalidWarehouseStockType

		if not frappe.db.exists("Warehouse Type", "_Test Rejected"):
			frappe.get_doc({"doctype": "Warehouse Type", "name": "_Test Rejected", "stock_type": "Rejected"}).insert()

		item_code = make_item("_Test Pick List Rejected Stock Item", {"is_stock_item": 1}).name
		available_warehouse = create_warehouse("_Test Pick List Available Warehouse")
		rejected_group = create_warehouse("_Test Pick List Rejected Group", {"is_group": 1, "warehouse_type": "_Test Rejected"})
		rejected_warehouse = create_warehouse("_Test Pick List Rejected Warehouse", {
			"parent_warehouse": rejected_group,
			"warehouse_type": "_Test Rejected",
		})
		available_under_rejected = create_warehouse("_Test Pick List Available Under Rejected Warehouse", {
			"parent_warehouse": rejected_group,
		})
		for warehouse in (available_warehouse, rejected_warehouse, available_under_rejected):
			make_stock_entry(item_code=item_code, target=warehouse, qty=2, basic_rate=100)

		def get_picked(purpose, parent_warehouse=None):
			pick_list = make_pick_list([{"item_code": item_code, "qty": 10}], purpose=purpose, parent_warehouse=parent_warehouse)
			return sorted(d.warehouse for d in pick_list.locations if d.warehouse)

		for purpose in ("Delivery", "Material Transfer"):
			self.assertEqual(get_picked(purpose), sorted([available_warehouse, available_under_rejected]))
			# a Rejected Parent Warehouse picks its rejected stock too
			self.assertEqual(get_picked(purpose, rejected_group), sorted([rejected_warehouse, available_under_rejected]))

		pick_list = frappe.get_doc({
			"doctype": "Pick List",
			"company": "_Test Company",
			"purpose": "Delivery",
			"pick_manually": 1,
			"locations": [{"item_code": item_code, "qty": 1, "picked_qty": 1, "warehouse": rejected_warehouse}],
		})
		self.assertRaises(InvalidWarehouseStockType, pick_list.validate_warehouse_stock_types)

		pick_list.parent_warehouse = rejected_group
		pick_list.validate_warehouse_stock_types()

	def test_mandatory_parent_warehouse_waits_to_pick(self):
		from frappe.custom.doctype.property_setter.property_setter import make_property_setter

		item_code = make_item("_Test Pick List Parent Warehouse Item", {"is_stock_item": 1}).name
		make_stock_entry(item_code=item_code, target="_Test Warehouse Group-C1 - _TC", qty=2, basic_rate=100)
		submitted_pick_list = make_pick_list([{"item_code": item_code, "qty": 2}]).submit()

		make_property_setter("Pick List", "parent_warehouse", "reqd", 1, "Check")
		self.addCleanup(frappe.clear_cache, doctype="Pick List")
		self.addCleanup(frappe.delete_doc, "Property Setter", "Pick List-parent_warehouse-reqd")

		pick_list = make_pick_list([{"item_code": item_code, "qty": 2}])
		self.assertEqual([(d.qty, flt(d.picked_qty), d.warehouse) for d in pick_list.locations], [(2, 0, None)])
		self.assertRaises(frappe.MandatoryError, pick_list.insert)

		pick_list.parent_warehouse = "_Test Warehouse Group - _TC"
		pick_list.set_item_locations()
		self.assertEqual([(d.warehouse, d.picked_qty) for d in pick_list.locations], [("_Test Warehouse Group-C1 - _TC", 2)])

		# submitted before the Parent Warehouse was mandatory, it still picks from all warehouses
		make_stock_entry(item_code=item_code, source="_Test Warehouse Group-C1 - _TC", target="_Test Warehouse 1 - _TC",
			qty=2, basic_rate=100)
		submitted_pick_list.set_item_locations(save=True)
		submitted_pick_list.reload()
		self.assertEqual([(d.warehouse, d.picked_qty) for d in submitted_pick_list.locations], [("_Test Warehouse 1 - _TC", 2)])

	def test_whole_number_uom_is_rounded_down(self):
		# the 5 left over is less than a Box, so the warehouse stays available for the next row
		pick_list = make_pick_list([
			{"item_code": BOX_ITEM, "uom": "Box", "conversion_factor": 10, "qty": 2.5},
			{"item_code": BOX_ITEM, "qty": 5},
		])
		self.assertEqual([(d.qty, d.stock_qty, d.picked_qty, d.warehouse) for d in pick_list.locations], [
			(2, 20, 2, "_Test Warehouse - _TC"),
			(0.5, 5, 0, None),
			(5, 5, 5, "_Test Warehouse - _TC"),
		])

	def test_whole_number_uom_skips_warehouses_with_less_than_one_unit(self):
		make_stock_entry(item_code=BOX_ITEM, target="_Test Warehouse Group-C1 - _TC", qty=5, basic_rate=10)
		make_stock_entry(item_code=BOX_ITEM, target="_Test Warehouse Group-C2 - _TC", qty=20, basic_rate=10)

		pick_list = make_pick_list([
			{"item_code": BOX_ITEM, "uom": "Box", "conversion_factor": 10, "qty": 2},
			{"item_code": BOX_ITEM, "qty": 3},
		], parent_warehouse="_Test Warehouse Group - _TC")
		self.assertEqual([(d.uom, d.qty, d.warehouse) for d in pick_list.locations], [
			("Box", 2, "_Test Warehouse Group-C2 - _TC"),
			("_Test UOM", 3, "_Test Warehouse Group-C1 - _TC"),
		])

	def test_picks_less_than_one_unit_per_warehouse(self):
		item_code = make_item("_Test Pick List Kg Item", {"is_stock_item": 1, "stock_uom": "Kg"}).name
		for warehouse in ("_Test Warehouse Group-C1 - _TC", "_Test Warehouse Group-C2 - _TC"):
			make_stock_entry(item_code=item_code, target=warehouse, qty=0.5, basic_rate=100)

		pick_list = make_pick_list([{"item_code": item_code, "qty": 1}], parent_warehouse="_Test Warehouse Group - _TC")
		self.assertEqual([(d.warehouse, d.qty) for d in pick_list.locations], [
			("_Test Warehouse Group-C1 - _TC", 0.5),
			("_Test Warehouse Group-C2 - _TC", 0.5),
		])

	def test_float_leftovers_are_not_picked(self):
		item_code = make_item("_Test Pick List Fraction Item", {"is_stock_item": 1, "stock_uom": "Kg"}).name
		make_stock_entry(item_code=item_code, target="_Test Warehouse Group-C1 - _TC", qty=0.3, basic_rate=100)
		make_stock_entry(item_code=item_code, target="_Test Warehouse Group-C2 - _TC", qty=1, basic_rate=100)

		# 0.1 + 0.2 adds up to 0.30000000000000004
		pick_list = make_pick_list([
			{"item_code": item_code, "qty": 0.1},
			{"item_code": item_code, "qty": 0.2},
		], parent_warehouse="_Test Warehouse Group - _TC")
		self.assertEqual([(d.warehouse, d.stock_qty) for d in pick_list.locations], [("_Test Warehouse Group-C1 - _TC", 0.3)])

	def test_whole_number_uom_with_fractional_conversion_factor(self):
		if not frappe.db.exists("UOM", "_Test Pick List Pack"):
			frappe.get_doc({"doctype": "UOM", "uom_name": "_Test Pick List Pack", "must_be_whole_number": 1}).insert()
		item_code = make_item("_Test Pick List Pack Item", {
			"is_stock_item": 1,
			"stock_uom": "Kg",
			"uom_conversion_graph": [dict(from_qty=1, from_uom="_Test Pick List Pack", to_uom="Kg", to_qty=0.1)],
		}).name
		make_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=0.7, basic_rate=100)

		# 0.7 / 0.1 is 6.999999999999999 in floats
		pick_list = make_pick_list([{"item_code": item_code, "uom": "_Test Pick List Pack", "conversion_factor": 0.1, "qty": 7}])
		self.assertEqual([(d.qty, d.picked_qty, d.warehouse) for d in pick_list.locations], [(7, 7, "_Test Warehouse - _TC")])

	def test_serialized_item_with_more_stock_than_needed(self):
		item_code = make_item("_Test Pick List Serialized Item", {"is_stock_item": 1, "has_serial_no": 1}).name
		serial_nos = ["_TPL-SN-001", "_TPL-SN-002", "_TPL-SN-003"]
		make_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=3, basic_rate=100,
			serial_no="\n".join(serial_nos))

		with change_settings("Stock Settings", automatically_set_serial_nos_based_on_fifo=1):
			pick_list = make_pick_list([
				{"item_code": item_code, "qty": 1},
				{"item_code": item_code, "qty": 1, "material_request_item": "_Test MR Item"},
			])

		picked_serial_nos = [d.serial_no for d in pick_list.locations]
		self.assertEqual(len(set(picked_serial_nos)), 2)
		self.assertTrue(set(picked_serial_nos) <= set(serial_nos))

	def test_serial_nos_reserved_for_others_are_not_picked(self):
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

		item_code = make_item("_Test Pick List Reserved Serial Item", {"is_stock_item": 1, "has_serial_no": 1}).name
		serial_nos = ["_TPL-RSV-SN-001", "_TPL-RSV-SN-002", "_TPL-RSV-SN-003", "_TPL-RSV-SN-004", "_TPL-RSV-SN-005"]
		make_stock_entry(item_code=item_code, target=WAREHOUSE, qty=5, basic_rate=100, serial_no="\n".join(serial_nos))

		so = make_sales_order(item_code=item_code, qty=2, warehouse=WAREHOUSE)
		other_so = make_sales_order(item_code=item_code, qty=5, warehouse=WAREHOUSE)
		reservations = {
			serial_nos[0]: {"is_reserved": 1, "reserved_customer": "_Test Customer 1"},
			serial_nos[1]: {"is_reserved": 1, "reserved_customer": "_Test Customer", "sales_order": other_so.name},
			serial_nos[4]: {"is_reserved": 1, "reserved_customer": "_Test Customer", "sales_order": so.name},
		}
		for serial_no, values in reservations.items():
			frappe.db.set_value("Serial No", serial_no, values)

		def get_picked(pick_list):
			return [serial_no for d in pick_list.locations for serial_no in get_serial_nos(d.serial_no)]

		with change_settings("Stock Settings", automatically_set_serial_nos_based_on_fifo=1):
			# the order's own reserved serial no first, then unreserved ones
			pick_list = create_pick_list_from_sales_order(so.name).insert()
			self.assertEqual(get_picked(pick_list), [serial_nos[4], serial_nos[2]])

			# not those reserved for another customer or another order
			pick_list = create_pick_list_from_sales_order(other_so.name).insert()
			self.assertEqual(sorted(get_picked(pick_list)), [serial_nos[1], serial_nos[2], serial_nos[3]])

			# a transfer takes reserved ones last
			pick_list = make_pick_list([{"item_code": item_code, "qty": 5}], purpose="Material Transfer")
			picked = get_picked(pick_list)
			self.assertEqual(sorted(picked[:2]), [serial_nos[2], serial_nos[3]])
			self.assertEqual(sorted(picked[2:]), [serial_nos[0], serial_nos[1], serial_nos[4]])

		# the Delivery Note accepts what was picked
		pick_list = create_pick_list_from_sales_order(so.name).insert()
		pick_list.submit()
		delivery_note = create_delivery_note(pick_list.name)
		delivery_note.submit()
		self.assertEqual(delivery_note.docstatus, 1)

	def test_same_item_rows_are_merged(self):
		pick_list = make_pick_list([
			{"item_code": PICK_ITEM, "qty": 2},
			{"item_code": PICK_ITEM, "qty": 3},
			{"item_code": PICK_ITEM, "qty": 1, "material_request_item": "_Test MR Item"},
		])
		self.assertEqual([(d.qty, d.material_request_item) for d in pick_list.locations], [(5, None), (1, "_Test MR Item")])

		pick_list.append("locations", {"qty": 1, "conversion_factor": 1})
		self.assertRaisesRegex(frappe.ValidationError, "Item Code is Mandatory", pick_list.set_item_locations)

	def test_serial_numbers_must_match_picked_qty(self):
		make_stock_entry(item_code="_Test Serialized Item", target="_Test Warehouse - _TC", qty=1, basic_rate=100,
			serial_no="_TPL-SR-001")

		with change_settings("Stock Settings", automatically_set_serial_nos_based_on_fifo=0):
			pick_list = make_pick_list([{"item_code": "_Test Serialized Item", "qty": 1}]).insert()
		self.assertRaisesRegex(frappe.ValidationError, "does not have any available serial numbers", pick_list.submit)

		# the failed submit left a newer timestamp on the document
		pick_list.reload()
		pick_list.locations[0].serial_no = "_TPL-SR-001\n_TPL-SR-002"
		self.assertRaisesRegex(frappe.ValidationError, "count of serial numbers does not match", pick_list.submit)

	def test_stock_entry_from_material_request(self):
		mr = make_material_request(material_request_type="Material Transfer", item_code=BOX_ITEM, qty=2, uom="Box",
			conversion_factor=10, warehouse="_Test Warehouse 1 - _TC")

		pick_list = create_pick_list_from_material_request(mr.name)
		self.assertEqual(pick_list.purpose, "Material Transfer")
		self.assertEqual([(d.qty, d.stock_qty, d.picked_qty, d.stock_picked_qty, d.material_request) for d in pick_list.locations], [
			(2, 20, 2, 20, mr.name),
		])
		pick_list.submit()
		# the request has no target warehouse set
		self.assertEqual(pick_list.title, "Material Transfer")
		self.assertFalse(target_document_exists(pick_list.name, "Material Transfer"))

		se = frappe.get_doc(create_stock_entry(pick_list.name))
		self.assertEqual((se.pick_list, se.purpose), (pick_list.name, "Material Transfer"))
		self.assertEqual([
			(d.item_code, d.uom, d.qty, d.s_warehouse, d.t_warehouse, d.material_request, d.material_request_item)
			for d in se.items
		], [
			(BOX_ITEM, "Box", 2, "_Test Warehouse - _TC", "_Test Warehouse 1 - _TC", mr.name, mr.items[0].name),
		])
		se.insert()
		self.assertEqual(se.items[0].stock_qty, 20)

		self.assertTrue(target_document_exists(pick_list.name, "Material Transfer"))
		self.assertIsNone(create_stock_entry(pick_list.name))

		se.submit()
		se.cancel()
		self.assertFalse(target_document_exists(pick_list.name, "Material Transfer"))
		self.assertTrue(create_stock_entry(pick_list.name))

	def test_pick_list_from_material_request_takes_pending_qty(self):
		mr = make_material_request(material_request_type="Material Transfer", item_code=PICK_ITEM, qty=5,
			warehouse="_Test Warehouse 1 - _TC")
		se = make_stock_entry_from_material_request(mr.name)
		se.items[0].update({"qty": 2, "s_warehouse": "_Test Warehouse - _TC"})
		se.submit()

		pick_list = create_pick_list_from_material_request(mr.name)
		pick_list = create_pick_list_from_material_request(mr.name, pick_list)
		self.assertEqual([(d.qty, d.material_request_item) for d in pick_list.locations], [(3, mr.items[0].name)])

	def test_transfer_is_not_picked_from_its_target_warehouse(self):
		item_code = make_item("_Test Pick List Transfer Target Item", {"is_stock_item": 1}).name
		set_stock(item_code, WAREHOUSE_1, 5)
		set_stock(item_code, WAREHOUSE, 5)

		mr = make_material_request(material_request_type="Material Transfer", item_code=item_code, qty=3,
			warehouse=WAREHOUSE_1, do_not_submit=True)
		mr.append("items", {**mr.items[0].as_dict(no_default_fields=True), "warehouse": WAREHOUSE})
		mr.submit()

		# each row picks from the other row's target, which it leaves for that row
		pick_list = create_pick_list_from_material_request(mr.name)
		self.assertEqual([(d.material_request_item, d.warehouse, d.picked_qty) for d in pick_list.locations], [
			(mr.items[0].name, WAREHOUSE, 3),
			(mr.items[1].name, WAREHOUSE_1, 3),
		])

	def test_serialized_transfer_is_not_picked_short_by_its_target_warehouse(self):
		item_code = make_item("_Test Pick List Transfer Serialized Item", {"is_stock_item": 1, "has_serial_no": 1}).name
		# the oldest serial nos are in the target warehouse
		make_stock_entry(item_code=item_code, target=WAREHOUSE_1, qty=2, basic_rate=100,
			serial_no="_TPL-TGT-SN-001\n_TPL-TGT-SN-002", posting_date=add_days(today(), -3))
		make_stock_entry(item_code=item_code, target=WAREHOUSE, qty=2, basic_rate=100,
			serial_no="_TPL-TGT-SN-003\n_TPL-TGT-SN-004")

		mr = make_material_request(material_request_type="Material Transfer", item_code=item_code, qty=2,
			warehouse=WAREHOUSE_1)

		pick_list = create_pick_list_from_material_request(mr.name)
		self.assertEqual([(d.warehouse, d.picked_qty) for d in pick_list.locations], [(WAREHOUSE, 2)])

	def test_transfer_for_manufacture_is_not_picked_from_the_wip_warehouse(self):
		item_code = make_item("_Test Pick List WIP Item", {"is_stock_item": 1}).name
		set_stock(item_code, WAREHOUSE_1, 5)
		set_stock(item_code, WAREHOUSE, 5)
		work_order = make_wo_order_test_record(wip_warehouse=WAREHOUSE_1, do_not_submit=True)

		pick_list = make_pick_list([{"item_code": item_code, "qty": 3}], purpose="Material Transfer for Manufacture",
			work_order=work_order.name)
		self.assertEqual([(d.warehouse, d.picked_qty) for d in pick_list.locations], [(WAREHOUSE, 3)])

	def test_stock_entry_from_work_order(self):
		for item_code in ("_Test Item", "_Test Item Home Desktop 100"):
			make_stock_entry(item_code=item_code, target="_Test Warehouse Group-C1 - _TC", qty=10, basic_rate=100)
		work_order = make_wo_order_test_record(wip_warehouse="_Test Warehouse 2 - _TC")

		pick_list = create_pick_list_from_work_order(work_order.name, for_qty=2)
		pick_list.update({"work_order": work_order.name, "parent_warehouse": "_Test Warehouse Group - _TC"})
		pick_list.set_item_locations()
		pick_list.submit()

		with change_settings("Manufacturing Settings", auto_submit_material_transfer_entry=1):
			se = frappe.get_doc(create_stock_entry(pick_list.name))

		self.assertEqual((se.docstatus, se.purpose, se.work_order, se.fg_completed_qty, se.pick_list),
			(0, "Material Transfer for Manufacture", work_order.name, 2, pick_list.name))
		self.assertEqual(sorted((d.item_code, d.qty, d.s_warehouse, d.t_warehouse) for d in se.items), [
			("_Test Item", 2, "_Test Warehouse Group-C1 - _TC", "_Test Warehouse 2 - _TC"),
			("_Test Item Home Desktop 100", 4, "_Test Warehouse Group-C1 - _TC", "_Test Warehouse 2 - _TC"),
		])
		se.insert()

	def test_pending_work_orders_count_the_in_house_qty(self):
		work_order = make_wo_order_test_record(qty=10)

		def get_pending():
			return [d[0] for d in get_pending_work_orders("Work Order", work_order.name, "name", 0, 20,
				{"company": work_order.company}, False)]

		self.assertEqual(get_pending(), [work_order.name])

		# completed within the under-production allowance, with material still to transfer
		work_order.db_set({"status": "Completed", "material_transferred_for_manufacturing": 9})
		self.assertEqual(get_pending(), [work_order.name])

		# half is subcontracted and the other half transferred
		work_order.db_set({"producible_qty": 5, "material_transferred_for_manufacturing": 5})
		self.assertEqual(get_pending(), [])

		work_order.db_set({"producible_qty": 10})
		for values in ({"status": "Stopped"}, {"skip_transfer": 1}, {"transfer_material_against": "Job Card"}):
			work_order.db_set({"status": "In Process", "skip_transfer": 0, "transfer_material_against": "Work Order", **values})
			self.assertEqual(get_pending(), [], values)

	def test_stock_entry_without_reference(self):
		pick_list = make_pick_list([{"item_code": PICK_ITEM, "qty": 2}], purpose="Material Transfer for Manufacture").insert()
		se = create_stock_entry(pick_list.name)
		self.assertEqual(se["purpose"], "Material Transfer for Manufacture")
		self.assertEqual([(d.item_code, d.qty, d.s_warehouse, d.t_warehouse) for d in se["items"]], [
			(PICK_ITEM, 2, "_Test Warehouse - _TC", None),
		])

		pick_list.locations = []
		pick_list.save()
		self.assertRaises(frappe.ValidationError, create_stock_entry, pick_list.name)

	def test_uom_must_be_convertible(self):
		if not frappe.db.exists("UOM", "_Test Pick List UOM"):
			frappe.get_doc({"doctype": "UOM", "uom_name": "_Test Pick List UOM"}).insert()

		pick_list = make_pick_list([{"item_code": BOX_ITEM, "qty": 1}])
		pick_list.locations[0].uom = "_Test Pick List UOM"
		self.assertRaisesRegex(frappe.ValidationError, "cannot be converted to UOM", pick_list.insert)

	def test_bundle_components_are_picked_and_delivered_as_whole_bundles(self):
		for item_code, qty in ((BUNDLE_PART, 6), (BUNDLE_FLUID, 4)):
			set_stock(item_code, WAREHOUSE, qty)
			set_stock(item_code, WAREHOUSE_1, 0)

		# 3 bundles of 2 parts and 1.5 of fluid
		so = make_bundle_order(3, 4.5)
		bundle_row = so.items[0].name
		part_row, fluid_row, service_row = (d.name for d in so.bundled_items)

		# the stock components are picked instead of the bundle, the fluid short of 0.5
		pick_list = create_pick_list_from_sales_order(so.name)
		pick_list.insert()
		self.assertEqual([
			(d.item_code, d.qty, d.picked_qty, d.warehouse, d.sales_order_item, d.product_bundle_item)
			for d in pick_list.locations
		], [
			(BUNDLE_PART, 6, 6, WAREHOUSE, bundle_row, part_row),
			(BUNDLE_FLUID, 4, 4, WAREHOUSE, bundle_row, fluid_row),
			(BUNDLE_FLUID, 0.5, 0, None, bundle_row, fluid_row),
		])
		pick_list.submit()

		# the fluid picked makes up 2 whole bundles, and the components follow the bundle qty
		dn = create_delivery_note(pick_list.name)
		self.assertEqual([(d.item_code, d.qty, d.warehouse, d.sales_order_item) for d in dn.items], [
			(BUNDLE_ITEM, 2, WAREHOUSE, bundle_row),
		])
		self.assertEqual(dn.set_warehouse, WAREHOUSE)
		dn.insert()
		self.assertEqual([(d.item_code, d.qty, d.previous_detail_docname) for d in dn.bundled_items], [
			(BUNDLE_PART, 4, part_row),
			(BUNDLE_FLUID, 3, fluid_row),
			("_Test Non Stock Item", 2, service_row),
		])
		self.assertEqual([d.warehouse for d in dn.bundled_items[:2]], [WAREHOUSE, WAREHOUSE])
		dn.submit()

		so.reload()
		self.assertEqual(so.items[0].delivered_qty, 2)
		self.assertEqual([d.delivered_qty for d in so.bundled_items], [4, 3, 2])

		# the next pick list picks the components of the bundle left
		pick_list = create_pick_list_from_sales_order(so.name)
		self.assertEqual([(d.item_code, d.qty, d.picked_qty) for d in pick_list.locations], [
			(BUNDLE_PART, 2, 2),
			(BUNDLE_FLUID, 1, 1),
			(BUNDLE_FLUID, 0.5, 0),
		])

	def test_delivery_note_leaves_out_bundles_picked_short(self):
		make_pick_list_item(1)
		set_stock(BUNDLE_PART, WAREHOUSE, 2)
		set_stock(BUNDLE_PART, WAREHOUSE_1, 0)
		set_stock(BUNDLE_FLUID, WAREHOUSE, 1)
		set_stock(BUNDLE_FLUID, WAREHOUSE_1, 0)
		so = make_bundle_order(1, 1.5, extra_items=[
			{"item_code": PICK_ITEM, "qty": 1, "rate": 100, "warehouse": WAREHOUSE, "delivery_date": today()},
		])

		# the components, picked or not, are where the bundle is on the order
		pick_list = create_pick_list_from_sales_order(so.name)
		self.assertEqual([d.item_code for d in pick_list.locations], [BUNDLE_PART, BUNDLE_FLUID, BUNDLE_FLUID, PICK_ITEM])
		pick_list.insert()
		pick_list.submit()

		dn = create_delivery_note(pick_list.name)
		self.assertEqual([d.item_code for d in dn.items], [PICK_ITEM])
		self.assertEqual(dn.bundled_items, [])

	def test_bundle_component_picked_from_several_warehouses(self):
		set_stock(BUNDLE_PART, WAREHOUSE, 1)
		set_stock(BUNDLE_PART, WAREHOUSE_1, 3)
		set_stock(BUNDLE_FLUID, WAREHOUSE, 3)
		so = make_bundle_order(2, 3)
		part_row, fluid_row, service_row = (d.name for d in so.bundled_items)

		pick_list = create_pick_list_from_sales_order(so.name)
		pick_list.pick_manually = 1
		pick_list.set("locations", [])
		for item_code, picked_qty, warehouse, product_bundle_item in (
			(BUNDLE_PART, 3, WAREHOUSE_1, part_row),
			(BUNDLE_PART, 1, WAREHOUSE, part_row),
			(BUNDLE_FLUID, 3, WAREHOUSE, fluid_row),
		):
			pick_list.append("locations", {
				"item_code": item_code,
				"qty": picked_qty,
				"picked_qty": picked_qty,
				"uom": "_Test UOM 1",
				"stock_uom": "_Test UOM 1",
				"conversion_factor": 1,
				"warehouse": warehouse,
				"sales_order": so.name,
				"sales_order_item": so.items[0].name,
				"product_bundle_item": product_bundle_item,
			})
		pick_list.insert()
		pick_list.submit()

		# each part row is delivered from its own warehouse, so both bundles are delivered
		dn = create_delivery_note(pick_list.name)
		self.assertEqual([(d.item_code, d.qty) for d in dn.items], [(BUNDLE_ITEM, 2)])
		# the bundle row is in the first part's warehouse, but the other part isn't
		self.assertIsNone(dn.set_warehouse)
		dn.insert()
		self.assertEqual([(d.item_code, d.qty, d.warehouse, d.previous_detail_docname) for d in dn.bundled_items[:3]], [
			(BUNDLE_PART, 3, WAREHOUSE_1, part_row),
			(BUNDLE_PART, 1, WAREHOUSE, part_row),
			(BUNDLE_FLUID, 3, WAREHOUSE, fluid_row),
		])
		dn.submit()

		so.reload()
		self.assertEqual(so.items[0].delivered_qty, 2)
		self.assertEqual([d.delivered_qty for d in so.bundled_items], [4, 3, 2])
		self.assertEqual([get_actual_qty(BUNDLE_PART, WAREHOUSE), get_actual_qty(BUNDLE_PART, WAREHOUSE_1)], [0, 0])

		# returning 1 bundle takes the parts back row by row: the first row covers it, the second is dropped
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return

		dn_return = make_sales_return(dn.name)
		dn_return.items[0].qty = -1
		dn_return.insert()
		self.assertEqual([(d.item_code, d.qty, d.warehouse) for d in dn_return.bundled_items[:2]], [
			(BUNDLE_PART, -2, WAREHOUSE_1),
			(BUNDLE_FLUID, -1.5, WAREHOUSE),
		])
		dn_return.submit()
		self.assertEqual([get_actual_qty(BUNDLE_PART, WAREHOUSE), get_actual_qty(BUNDLE_PART, WAREHOUSE_1)], [0, 2])

	def test_bundle_component_serial_nos_follow_split_rows(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return
		from erpnext.stock.doctype.item.test_item import create_item

		bundle_item, part = "_Test Pick List Serial Bundle", "_Test Pick List Serial Part"
		create_item(bundle_item, is_stock_item=0)
		make_item(part, {"is_stock_item": 1, "has_serial_no": 1})
		if not frappe.db.exists("Product Bundle", {"new_item_code": bundle_item}):
			frappe.get_doc({
				"doctype": "Product Bundle",
				"new_item_code": bundle_item,
				"items": [{"type": "Item", "item_code": part, "qty": 1}],
			}).insert()

		prefix = frappe.generate_hash(length=6)
		serial_nos = [f"_TPLB-{prefix}-{i}" for i in range(3)]
		make_stock_entry(item_code=part, target=WAREHOUSE, qty=1, basic_rate=100, serial_no=serial_nos[0])
		make_stock_entry(item_code=part, target=WAREHOUSE_1, qty=2, basic_rate=100, serial_no="\n".join(serial_nos[1:]))

		so = frappe.get_doc({
			"doctype": "Sales Order",
			"customer": "_Test Customer",
			"company": "_Test Company",
			"items": [{"item_code": bundle_item, "qty": 3, "rate": 100, "warehouse": WAREHOUSE, "delivery_date": today()}],
		}).insert()
		so.submit()

		pick_list = create_pick_list_from_sales_order(so.name)
		pick_list.pick_manually = 1
		pick_list.set("locations", [])
		for qty, warehouse, serial_no in ((1, WAREHOUSE, serial_nos[0]), (2, WAREHOUSE_1, "\n".join(serial_nos[1:]))):
			pick_list.append("locations", {
				"item_code": part,
				"qty": qty,
				"picked_qty": qty,
				"conversion_factor": 1,
				"warehouse": warehouse,
				"serial_no": serial_no,
				"sales_order": so.name,
				"sales_order_item": so.items[0].name,
				"product_bundle_item": so.bundled_items[0].name,
			})
		pick_list.insert()
		pick_list.submit()

		# each row delivers the serial nos picked from its warehouse
		dn = create_delivery_note(pick_list.name)
		dn.insert()
		self.assertEqual([(d.qty, d.warehouse, d.serial_no) for d in dn.bundled_items], [
			(1, WAREHOUSE, serial_nos[0]),
			(2, WAREHOUSE_1, "\n".join(serial_nos[1:])),
		])
		dn.submit()
		self.assertEqual([frappe.db.get_value("Serial No", d, "warehouse") for d in serial_nos], [None, None, None])

		# Duplicate doesn't copy the delivered serial nos
		duplicate = frappe.copy_doc(dn, ignore_no_copy=False)
		duplicate.docstatus = 0
		duplicate.insert()
		self.assertEqual([(d.qty, d.warehouse, d.serial_no) for d in duplicate.bundled_items], [
			(1, WAREHOUSE, None),
			(2, WAREHOUSE_1, None),
		])

		# returning 1 bundle brings back the first row's serial no to its warehouse
		dn_return = make_sales_return(dn.name)
		dn_return.items[0].qty = -1
		dn_return.insert()
		self.assertEqual([(d.qty, d.warehouse, d.serial_no) for d in dn_return.bundled_items], [(-1, WAREHOUSE, serial_nos[0])])
		dn_return.submit()
		self.assertEqual(frappe.db.get_value("Serial No", serial_nos[0], "warehouse"), WAREHOUSE)

	def test_batches_bought_for_the_order_line_are_picked_first(self):
		from erpnext.selling.doctype.sales_order.test_sales_order import make_back_to_back_batch

		item_code = "_Test Pick List Order Batch Item"
		so, own_batch = make_back_to_back_batch(item_code, ordered_qty=10, received_qty=6)
		older_batch = make_stock_entry(item_code=item_code, target=WAREHOUSE, qty=10, basic_rate=10,
			posting_date=add_days(today(), -3)).items[0].batch_no

		# 6 of the order go from the older batch, so 4 are left to pick and the order's batch still has 6
		dn = make_delivery_note(so.name)
		dn.items = dn.items[:1]
		dn.items[0].update({"batch_no": older_batch, "qty": 6})
		dn.submit()

		other_so = frappe.get_doc({
			"doctype": "Sales Order",
			"customer": "_Test Customer",
			"company": "_Test Company",
			"items": [{"item_code": item_code, "qty": 2, "rate": 100, "warehouse": WAREHOUSE, "delivery_date": today()}],
		}).submit()

		# another order's row picks by receipt as before, not what's left of this order's batch
		pick_list = create_pick_list_from_sales_order(so.name)
		pick_list = create_pick_list_from_sales_order(other_so.name, pick_list)
		pick_list.insert()
		self.assertEqual([(d.sales_order, d.batch_no, d.qty) for d in pick_list.locations], [
			(so.name, own_batch, 4),
			(other_so.name, older_batch, 2),
		])

	def test_get_item_details(self):
		self.assertEqual(get_item_details(BOX_ITEM).uom, "_Test UOM")
		details = get_item_details(BOX_ITEM, "Box")
		self.assertEqual((details.uom, details.conversion_factor), ("Box", 10))


def make_pick_list(items, purpose="Delivery", **args):
	pick_list = frappe.get_doc({
		"doctype": "Pick List",
		"company": "_Test Company",
		"purpose": purpose,
		**args,
	})
	for item in items:
		item.setdefault("conversion_factor", 1)
		item.setdefault("uom", frappe.get_cached_value("Item", item["item_code"], "stock_uom") if item.get("item_code") else None)
		pick_list.append("locations", item)

	pick_list.set_item_locations()
	return pick_list
