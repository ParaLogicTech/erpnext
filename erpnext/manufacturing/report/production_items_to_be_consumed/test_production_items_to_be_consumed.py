import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from erpnext.manufacturing.report.production_items_to_be_consumed.production_items_to_be_consumed import execute
from erpnext.stock.doctype.bin.bin import get_reserved_qty_for_production
from erpnext.tests.utils import insert_record, make_restricted_user

ITEM = "_Test Consumption Report Item"
MATERIAL = "_Test Consumption Report Material"
OTHER_MATERIAL = "_Test Consumption Report Material 1"
SOURCE = "_Test Warehouse - _TC"
WIP = "_Test Warehouse 1 - _TC"


class TestProductionItemsToBeConsumed(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		for item_code in (ITEM, MATERIAL, OTHER_MATERIAL):
			make_item(item_code, {"is_stock_item": 1})

	def setUp(self):
		frappe.db.savepoint("before_test_consumption_items")
		self.addCleanup(frappe.db.rollback, save_point="before_test_consumption_items")
		self.creation = now_datetime()

	def test_reserved_qty_for_production(self):
		transferred = self.make_work_order([{"required_qty": 10, "transferred_qty": 6, "consumed_qty": 2}])
		# Required in Nos, stocked in pairs
		backflushed = self.make_work_order(
			[{"required_qty": 5, "consumed_qty": 1, "conversion_factor": 2}],
			skip_transfer=1,
		)
		from_wip = self.make_work_order([
			{"required_qty": 5},
			{"item_code": OTHER_MATERIAL, "required_qty": 3, "skip_transfer_for_manufacture": 1},
		], skip_transfer=1, from_wip_warehouse=1)
		to_pack = self.make_work_order(
			[{"required_qty": 4}],
			produced_qty=8,
			packed_qty=4,
			rejected_qty=1,
			production_status="Produced",
			produce_fg_in_wip_warehouse=1,
		)
		self.make_work_order([{"required_qty": 4}], status="Completed")
		fully_transferred = self.make_work_order([{"required_qty": 4, "transferred_qty": 4}])

		data = run_report()
		self.assertEqual([(d.work_order, d.item_code, d.warehouse, d.stage, d.remaining_qty) for d in data], [
			(transferred, MATERIAL, SOURCE, "To Transfer", 4),
			(transferred, MATERIAL, WIP, "To Consume", 4),
			(backflushed, MATERIAL, SOURCE, "To Consume", 8),
			(from_wip, MATERIAL, WIP, "To Consume", 5),
			(from_wip, OTHER_MATERIAL, SOURCE, "To Consume", 3),
			(to_pack, ITEM, WIP, "To Pack", 3),
			(fully_transferred, MATERIAL, WIP, "To Consume", 4),
		])

		totals = {}
		for d in data:
			totals[d.item_code, d.warehouse] = totals.get((d.item_code, d.warehouse), 0) + d.remaining_qty
		for (item_code, warehouse), qty in totals.items():
			self.assertEqual(qty, get_reserved_qty_for_production(item_code, warehouse), (item_code, warehouse))

		self.assertEqual([d.work_order for d in run_report(warehouse=SOURCE)], [transferred, backflushed, from_wip])
		self.assertEqual([d.stage for d in run_report(item_code=ITEM)], ["To Pack"])

		# Produced and Packed are shown for finished goods to pack only
		to_pack_row = next(d for d in data if d.stage == "To Pack")
		self.assertEqual((to_pack_row.produced_qty, to_pack_row.packed_qty), (8, 5))
		self.assertIsNone(to_pack_row.required_qty)
		fieldnames = [c["fieldname"] for c in execute({"company": "_Test Company"})[0]]
		self.assertIn("produced_qty", fieldnames)
		self.assertIn("packed_qty", fieldnames)
		fieldnames = [c["fieldname"] for c in execute({"company": "_Test Company", "warehouse": SOURCE})[0]]
		self.assertNotIn("produced_qty", fieldnames)
		self.assertNotIn("packed_qty", fieldnames)

	def test_filters(self):
		order = self.make_work_order([{"required_qty": 1}], customer="_Test Customer", sales_order="_T-SO-1")
		other = self.make_work_order([{"required_qty": 1}])

		for filters, expected in [
			({"name": other}, [other]),
			({"company": "_Test Company 1"}, []),
			({"customer": "_Test Customer"}, [order]),
			({"sales_order": "_T-SO-1"}, [order]),
			({"item_code": OTHER_MATERIAL}, []),
		]:
			self.assertEqual([d.work_order for d in run_report(**filters)], expected, filters)

	def test_user_permissions(self):
		self.make_work_order([{"required_qty": 1}], fg_warehouse=WIP)
		allowed = self.make_work_order([{"required_qty": 1}], wip_warehouse=SOURCE)
		self.assertEqual(len(run_report()), 2)

		make_restricted_user(self, ["Manufacturing User"], "Warehouse", SOURCE)
		self.assertEqual([d.work_order for d in run_report()], [allowed])

	def test_cost_center_needs_the_field(self):
		# Standard orders, requests and Work Orders have no cost center: some sites add one as a custom field
		self.assertRaises(frappe.ValidationError, run_report, cost_center="_Test Cost Center - _TC")

	def make_work_order(self, items, docstatus=1, **values):
		# Inserted as they are: the report only reads them
		self.creation = add_to_date(self.creation, seconds=1)
		name = insert_record("Work Order", **{
			"company": "_Test Company", "docstatus": docstatus, "status": "In Process", "production_status": "To Produce",
			"transaction_date": "2026-11-02", "creation": self.creation, "production_item": ITEM, "item_name": ITEM,
			"stock_uom": "Nos", "qty": 1, "producible_qty": 1, "wip_warehouse": WIP,
			**values,
		})
		for idx, item in enumerate(items, 1):
			insert_record("Work Order Item", **{
				"parent": name, "parenttype": "Work Order", "parentfield": "required_items", "idx": idx,
				"docstatus": docstatus, "item_code": MATERIAL, "item_name": MATERIAL, "source_warehouse": SOURCE,
				"uom": "Nos", "stock_uom": "Nos", "conversion_factor": 1, "transferred_qty": 0, "consumed_qty": 0,
				**item,
			})
		return name


def run_report(**filters):
	data = execute({"company": "_Test Company", **filters})[1]
	return [d for d in data if d.item_code in (ITEM, MATERIAL, OTHER_MATERIAL)]
