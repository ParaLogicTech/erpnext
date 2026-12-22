import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from erpnext.manufacturing.report.production_items_to_be_produced.production_items_to_be_produced import execute
from erpnext.stock.stock_balance import get_planned_qty
from erpnext.tests.utils import insert_record, make_restricted_user

test_dependencies = ["Project"]

ITEM = "_Test Production Report Item"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"


class TestProductionItemsToBeProduced(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		make_item(ITEM, {"is_stock_item": 1})

	def setUp(self):
		frappe.db.savepoint("before_test_production_items")
		self.addCleanup(frappe.db.rollback, save_point="before_test_production_items")
		self.creation = now_datetime()

	def test_planned_qty(self):
		in_process = self.make_work_order(producible_qty=10, produced_qty=4, process_loss_qty=1)
		# Produced in the WIP warehouse and partly packed into the finished goods warehouse
		to_pack = self.make_work_order(
			producible_qty=10,
			produced_qty=10,
			packed_qty=6,
			rejected_qty=1,
			production_status="Produced",
			produce_fg_in_wip_warehouse=1,
		)
		self.make_work_order(producible_qty=10, produced_qty=10, production_status="Produced")
		self.make_work_order(producible_qty=10, status="Completed")
		self.make_work_order(producible_qty=10, status="Stopped")
		self.make_work_order(producible_qty=10, docstatus=0)
		other = self.make_work_order(producible_qty=3, fg_warehouse=OTHER_WAREHOUSE)

		columns, data = execute({"company": "_Test Company", "item_code": ITEM})
		self.assertEqual([(d.work_order, d.warehouse, d.to_pack_qty, d.remaining_qty) for d in data], [
			(in_process, WAREHOUSE, 0, 5),
			(to_pack, WAREHOUSE, 3, 3),
			(other, OTHER_WAREHOUSE, 0, 3),
		])
		self.assertIn("to_pack_qty", [c["fieldname"] for c in columns])
		self.assertIn("process_loss_qty", [c["fieldname"] for c in columns])

		for warehouse in (WAREHOUSE, OTHER_WAREHOUSE):
			rows = run_report(warehouse=warehouse)
			self.assertEqual(sum(d.remaining_qty for d in rows), get_planned_qty(ITEM, warehouse))

	def test_filters(self):
		order = self.make_work_order(customer="_Test Customer", sales_order="_T-SO-1", project="_Test Project")
		other = self.make_work_order()

		for filters, expected in [
			({"name": other}, [other]),
			({"company": "_Test Company 1"}, []),
			({"customer": "_Test Customer"}, [order]),
			({"sales_order": "_T-SO-1"}, [order]),
			({"project": "_Test Project"}, [order]),
			({"warehouse": OTHER_WAREHOUSE}, []),
		]:
			self.assertEqual([d.work_order for d in run_report(**filters)], expected, filters)

		fieldnames = [c["fieldname"] for c in execute({"item_code": ITEM})[0]]
		self.assertIn("project", fieldnames)
		self.assertNotIn("to_pack_qty", fieldnames)

	def test_user_permissions(self):
		self.make_work_order(fg_warehouse=OTHER_WAREHOUSE)
		allowed = self.make_work_order()
		self.assertEqual(len(run_report()), 2)

		make_restricted_user(self, ["Manufacturing User"], "Warehouse", WAREHOUSE)
		self.assertEqual([d.work_order for d in run_report()], [allowed])

	def test_cost_center_needs_the_field(self):
		# Standard orders, requests and Work Orders have no cost center: some sites add one as a custom field
		self.assertRaises(frappe.ValidationError, run_report, cost_center="_Test Cost Center - _TC")

	def make_work_order(self, docstatus=1, **values):
		# Inserted as it is: the report only reads it
		self.creation = add_to_date(self.creation, seconds=1)
		return insert_record("Work Order", **{
			"company": "_Test Company", "docstatus": docstatus, "status": "In Process", "production_status": "To Produce",
			"transaction_date": "2026-11-02", "creation": self.creation, "production_item": ITEM, "item_name": ITEM,
			"stock_uom": "Nos", "qty": values.get("producible_qty", 1), "producible_qty": 1, "fg_warehouse": WAREHOUSE,
			**values,
		})


def run_report(**filters):
	return execute({"company": "_Test Company", "item_code": ITEM, **filters})[1]
