import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.selling.doctype.customer.test_customer import make_customer
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.bin.bin import get_cached_bin_qty
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.packing_slip.test_packing_slip import (
	PACKAGE_TYPE,
	PACKING_MATERIAL,
	SOURCE_WAREHOUSE,
	create_packing_slip,
	get_internal_customer,
	make_test_packing_items,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.stock_availability import get_availability_context, get_context_qty_map, get_stock_availability

WAREHOUSE = "_Test Warehouse 1 - _TC"


class TestStockAvailability(FrappeTestCase):
	def setUp(self):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)
		for key, value in make_availability_example().items():
			setattr(self, key, value)

	def assert_availability(self, pickable_qty, available_qty, **context):
		availability = get_stock_availability(self.item_code, WAREHOUSE, include_pickable=True, **context)
		self.assertEqual((availability.pickable_qty, availability.available_qty), (pickable_qty, available_qty))

	def test_availability(self):
		availability = get_stock_availability(self.item_code, WAREHOUSE, include_pickable=True)
		self.assertEqual(availability.actual_qty, 100)
		self.assertEqual(availability.packed_qty, 60)
		self.assertEqual(availability.reserved_qty, 55)
		self.assertEqual(availability.packed_qty_for_customers, 20)
		self.assertEqual(availability.packed_qty_for_open_orders, 30)

		# Anyone else
		self.assert_availability(50, 25)
		self.assert_availability(50, 25, customer=self.customer_w)

		# Customer Y
		self.assert_availability(70, 45, customer=self.customer_y)

		# Order A: its reservation is all packed, so its own share is its package
		self.assert_availability(80, 55, customer=self.order_a.customer, sales_orders=[self.order_a.name])
		availability = get_stock_availability(self.item_code, WAREHOUSE, sales_orders=[self.order_a.name])
		self.assertEqual((availability.own_reserved_qty, availability.own_packed_qty), (0, 30))

		# Order B, nothing packed
		self.assert_availability(50, 50, sales_orders=[self.order_b.name])
		availability = get_stock_availability(self.item_code, WAREHOUSE, sales_orders=[self.order_b.name])
		self.assertEqual((availability.own_reserved_qty, availability.own_packed_qty), (25, 0))

	def test_packages_on_rows(self):
		# Delivering Y's package
		self.assert_availability(70, 45, customer=self.customer_w, packing_slips=[self.customer_y_package.name])

		# Packages already pickable aren't added again
		self.assert_availability(70, 45, customer=self.customer_y, packing_slips=[
			self.internal_package.name,
			self.customer_y_package.name,
		])

	def test_cache(self):
		# Rows of a document share what's fetched for the item and warehouse, but keep their own share
		cache = {}
		row_with_package = get_stock_availability(self.item_code, WAREHOUSE, customer=self.customer_w,
			packing_slips=[self.customer_y_package.name], cache=cache)
		loose_row = get_stock_availability(self.item_code, WAREHOUSE, customer=self.customer_w, cache=cache)
		order_row = get_stock_availability(self.item_code, WAREHOUSE, sales_orders=[self.order_b.name], cache=cache)

		self.assertEqual((row_with_package.available_qty, loose_row.available_qty, order_row.available_qty), (45, 25, 50))
		self.assertEqual(sorted(key[0] for key in cache), ["packages", "reserved"])

		# Nothing packed or reserved: no packages or reservation to fetch
		make_stock_entry(item_code=PACKING_MATERIAL, target=WAREHOUSE, qty=5, basic_rate=10)
		cache = {}
		self.assertEqual(get_stock_availability(PACKING_MATERIAL, WAREHOUSE, customer=self.customer_y,
			sales_orders=[self.order_a.name], cache=cache).available_qty,
			get_cached_bin_qty(PACKING_MATERIAL, WAREHOUSE).actual_qty)
		self.assertEqual(cache, {})

	def test_closed_order(self):
		self.order_a.reload()
		self.order_a.update_status("Closed")

		# A closed order's packages are its customer's
		availability = get_stock_availability(self.item_code, WAREHOUSE, include_pickable=True)
		self.assertEqual(availability.reserved_qty, 25)
		self.assertEqual(availability.packed_qty_for_customers, 50)
		self.assertEqual(availability.packed_qty_for_open_orders, 0)

		self.assert_availability(50, 25, customer=self.customer_w)
		self.assert_availability(80, 55, customer=self.order_a.customer)
		self.assert_availability(80, 55, customer=self.order_a.customer, sales_orders=[self.order_a.name])

	def test_reserved_for_production(self):
		self.assert_availability(50, 25, customer=self.customer_w)

		# Bin quantities are cached for the request until the Bin changes
		frappe.get_doc("Bin", {"item_code": self.item_code, "warehouse": WAREHOUSE}).db_set({
			"reserved_qty_for_production": 5,
			"reserved_qty_for_sub_contract": 3,
		})
		self.assert_availability(50, 17, customer=self.customer_w)

	def test_availability_context(self):
		self.assertEqual(get_availability_context({
			"doctype": "Quotation",
			"customer": self.customer_y,
			"name": "QTN-1",
		}), {"customer": self.customer_y, "sales_orders": [], "packing_slips": [], "work_orders": []})

		self.assertEqual(get_availability_context({
			"doctype": "Sales Order",
			"customer": self.customer_y,
			"name": self.order_a.name,
		}), {"customer": self.customer_y, "sales_orders": [self.order_a.name], "packing_slips": [], "work_orders": []})

		self.assertEqual(get_availability_context({
			"doctype": "Delivery Note",
			"customer": self.customer_y,
			"name": "DN-1",
			"sales_order": self.order_a.name,
			"packing_slip": self.order_a_package.name,
		}), {
			"customer": self.customer_y,
			"sales_orders": [self.order_a.name],
			"packing_slips": [self.order_a_package.name],
			"work_orders": [],
		})

		# A controller's context passed in, merged with the row's own order once
		self.assertEqual(get_availability_context({
			"doctype": "Delivery Note",
			"sales_orders": [self.order_a.name, self.order_b.name],
			"sales_order": self.order_a.name,
			"work_orders": ["WO-1"],
		}), {
			"customer": None,
			"sales_orders": [self.order_a.name, self.order_b.name],
			"packing_slips": [],
			"work_orders": ["WO-1"],
		})

		# Material Requests have a customer (customer-provided items) but no claim on stock
		context = get_availability_context({"doctype": "Material Request", "customer": self.customer_y})
		self.assertEqual(context, {})
		self.assertEqual(get_stock_availability(self.item_code, WAREHOUSE, **context).available_qty, 25)

	def test_work_orders(self):
		from erpnext.manufacturing.doctype.production_plan.test_production_plan import make_bom
		from erpnext.manufacturing.doctype.work_order.test_work_order import make_wo_order_test_record
		from erpnext.manufacturing.doctype.work_order.work_order import stop_unstop

		product = make_item(f"_Test Availability Product {frappe.generate_hash(length=8)}", {
			"is_stock_item": 1,
			"stock_uom": "Nos",
		}).name
		bom = make_bom(item=product, raw_materials=[self.item_code], rate=100)

		def make_work_order(qty):
			return make_wo_order_test_record(production_item=product, bom_no=bom.name, qty=qty, stock_uom="Nos",
				source_warehouse=WAREHOUSE, wip_warehouse=SOURCE_WAREHOUSE, fg_warehouse=WAREHOUSE)

		work_order = make_work_order(10)
		make_work_order(5)

		# Other Work Orders' materials are taken out, the context's own added back
		self.assert_availability(50, 10, customer=self.customer_w)
		self.assert_availability(50, 20, customer=self.customer_w, work_orders=[work_order.name])
		self.assertEqual(get_context_qty_map([self.item_code], [WAREHOUSE], work_orders=[work_order.name])[
			self.item_code, WAREHOUSE].own_production_reserved_qty, 10)

		# A stopped Work Order reserves nothing
		stop_unstop(work_order.name, "Stopped")
		self.assert_availability(50, 20, customer=self.customer_w, work_orders=[work_order.name])

	def test_reservations_covered_by_production(self):
		from erpnext.manufacturing.doctype.production_plan.test_production_plan import make_bom
		from erpnext.manufacturing.doctype.work_order.test_work_order import make_wo_order_test_record
		from erpnext.manufacturing.doctype.work_order.work_order import stop_unstop

		material = make_item(f"_Test Availability Material {frappe.generate_hash(length=8)}", {
			"is_stock_item": 1,
			"stock_uom": "Nos",
		}).name
		bom = make_bom(item=self.item_code, raw_materials=[material], rate=100)

		def make_work_order(qty, sales_order=None):
			work_order = make_wo_order_test_record(production_item=self.item_code, bom_no=bom.name, qty=qty,
				stock_uom="Nos", wip_warehouse=SOURCE_WAREHOUSE, fg_warehouse=WAREHOUSE, do_not_submit=True)
			if sales_order:
				work_order.update({"sales_order": sales_order.name, "sales_order_item": sales_order.items[0].name})
			work_order.submit()
			return work_order

		# Order B's reservation is 25: what its own Work Order will produce no longer claims stock
		order_b_work_order = make_work_order(20, self.order_b)
		self.assert_availability(50, 45, customer=self.customer_w)
		availability = get_stock_availability(self.item_code, WAREHOUSE, sales_orders=[self.order_b.name])
		self.assertEqual((availability.reserved_qty_covered_by_production, availability.own_reserved_qty), (20, 5))
		self.assertEqual(availability.available_qty, 50)

		# Production for stock, or for an order that's already packed, covers nothing
		make_work_order(10)
		make_work_order(30, self.order_a)
		self.assert_availability(50, 45, customer=self.customer_w)

		stop_unstop(order_b_work_order.name, "Stopped")
		self.assert_availability(50, 25, customer=self.customer_w)

	def test_no_bin(self):
		availability = get_stock_availability(self.item_code, SOURCE_WAREHOUSE, customer=self.customer_y,
			include_pickable=True)
		self.assertEqual((availability.actual_qty, availability.available_qty, availability.pickable_qty), (0, 0, 0))


def make_availability_example():
	"""100 in stock: 30 packed for open order A, 20 packed for customer Y with no order,
	10 in internal packages, 40 loose of which open order B needs 25"""
	make_test_packing_items()
	make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=100, basic_rate=10)

	# A new item, so earlier runs don't count
	example = frappe._dict()
	example.item_code = make_item(f"_Test Availability Item {frappe.generate_hash(length=8)}", {
		"is_stock_item": 1,
		"stock_uom": "Nos",
	}).name
	make_stock_entry(item_code=example.item_code, target=WAREHOUSE, qty=100, basic_rate=100)

	def pack(qty, customer=None, sales_order=None):
		row = {"item_code": example.item_code, "qty": qty, "source_warehouse": WAREHOUSE}
		if sales_order:
			row.update({"sales_order": sales_order.name, "sales_order_item": sales_order.items[0].name})
			customer = sales_order.customer

		return create_packing_slip(items=[row], customer=customer, target_warehouse=WAREHOUSE,
			package_type=PACKAGE_TYPE)

	example.order_a = make_sales_order(item_code=example.item_code, qty=30, warehouse=WAREHOUSE)
	example.order_a_package = pack(30, sales_order=example.order_a)

	example.customer_y = make_customer().name
	example.customer_y_package = pack(20, customer=example.customer_y)

	example.internal_package = pack(10, customer=get_internal_customer())

	example.order_b = make_sales_order(item_code=example.item_code, qty=25, warehouse=WAREHOUSE)

	example.customer_w = make_customer().name
	return example
