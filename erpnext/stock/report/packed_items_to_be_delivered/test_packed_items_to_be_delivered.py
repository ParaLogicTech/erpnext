import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from erpnext.stock.report.packed_items_to_be_delivered.packed_items_to_be_delivered import execute
from erpnext.stock.stock_balance import get_packed_qty_for_customers
from erpnext.tests.utils import insert_record, make_restricted_user

test_dependencies = ["Project", "Cost Center"]

ITEM = "_Test Packed Report Item"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"
CUSTOMER = "_Test Customer"
COST_CENTER = "_Test Cost Center - _TC"
OTHER_COST_CENTER = "_Test Cost Center 2 - _TC"


class TestPackedItemsToBeDelivered(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		make_item(ITEM, {"is_stock_item": 1})

	def setUp(self):
		frappe.db.savepoint("before_test_packed_items")
		self.addCleanup(frappe.db.rollback, save_point="before_test_packed_items")
		self.creation = now_datetime()

	def test_packed_for_customers(self):
		open_order = insert_record("Sales Order", docstatus=1, delivery_status="To Deliver")
		delivered_order = insert_record("Sales Order", docstatus=1, delivery_status="Delivered")
		internal_customer = insert_record("Customer", customer_name="_Test Internal Customer", is_internal_customer=1)

		for_customer = self.make_packing_slip(stock_qty=5)
		for_open_order = self.make_packing_slip(stock_qty=3, sales_order=open_order)
		for_delivered_order = self.make_packing_slip(stock_qty=2, sales_order=delivered_order)
		no_customer = self.make_packing_slip(stock_qty=4, customer=None)
		internal = self.make_packing_slip(stock_qty=1, customer=internal_customer)
		rejected = self.make_packing_slip(stock_qty=6, status="Rejected")
		self.make_packing_slip(stock_qty=7, status="Delivered")
		self.make_packing_slip(stock_qty=7, docstatus=0)

		self.assertEqual([(d.packing_slip, d.qty) for d in run_report()], [
			(for_customer, 5),
			(for_open_order, 3),
			(for_delivered_order, 2),
			(no_customer, 4),
			(internal, 1),
			(rejected, 6),
		])

		data = run_report(packed_for_customers=1)
		self.assertEqual([d.packing_slip for d in data], [for_customer, for_delivered_order, rejected])
		self.assertEqual(sum(d.qty for d in data), get_packed_qty_for_customers(ITEM, WAREHOUSE))

	def test_qty_types(self):
		self.make_packing_slip(qty=2, stock_qty=4, uom="Box")

		self.assertEqual([(d.uom, d.qty) for d in run_report(qty_field="Transaction Qty")], [("Box", 2)])
		self.assertEqual([(d.uom, d.qty) for d in run_report()], [("Nos", 4)])

	def test_filters(self):
		packing_slip = self.make_packing_slip(sales_order="_T-SO-1", project="_Test Project")
		other = self.make_packing_slip(customer="_Test Customer 1", warehouse=OTHER_WAREHOUSE)

		for filters, expected in [
			({"name": other}, [other]),
			({"company": "_Test Company 1"}, []),
			({"customer": CUSTOMER}, [packing_slip]),
			({"sales_order": "_T-SO-1"}, [packing_slip]),
			({"project": "_Test Project"}, [packing_slip]),
			({"warehouse": OTHER_WAREHOUSE}, [other]),
		]:
			self.assertEqual([d.packing_slip for d in run_report(**filters)], expected, filters)

	def test_cost_centers(self):
		with_cost_center = self.make_packing_slip(cost_center=OTHER_COST_CENTER)
		self.make_packing_slip()

		self.assertEqual([d.packing_slip for d in run_report(cost_center="_Test Company - _TC")], [with_cost_center])
		self.assertEqual(run_report(cost_center=COST_CENTER), [])
		self.assertIn("cost_center", [c["fieldname"] for c in execute({"company": "_Test Company", "item_code": ITEM})[0]])

	def test_user_permissions(self):
		self.make_packing_slip(warehouse=OTHER_WAREHOUSE)
		allowed = self.make_packing_slip()
		self.assertEqual(len(run_report()), 2)

		make_restricted_user(self, ["Stock User"], "Warehouse", WAREHOUSE)
		self.assertEqual([d.packing_slip for d in run_report()], [allowed])

	def make_packing_slip(
		self,
		docstatus=1,
		status="In Stock",
		customer=CUSTOMER,
		warehouse=WAREHOUSE,
		project=None,
		**item,
	):
		# Inserted as it is: the report only reads it
		self.creation = add_to_date(self.creation, seconds=1)
		name = insert_record("Packing Slip", **{
			"company": "_Test Company", "docstatus": docstatus, "status": status, "posting_date": "2026-11-02",
			"posting_time": "10:00:00", "creation": self.creation, "customer": customer, "warehouse": warehouse,
			"project": project,
		})
		stock_qty = item.get("stock_qty", 1)
		insert_record("Packing Slip Item", **{
			"parent": name, "parenttype": "Packing Slip", "parentfield": "items", "idx": 1, "docstatus": docstatus,
			"item_code": ITEM, "item_name": ITEM, "uom": "Nos", "stock_uom": "Nos", "conversion_factor": 1,
			"qty": stock_qty,
			**item,
		})
		return name


def run_report(**filters):
	return execute({"company": "_Test Company", "item_code": ITEM, "qty_field": "Stock Qty", **filters})[1]
