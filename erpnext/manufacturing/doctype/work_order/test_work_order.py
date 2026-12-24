# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


from unittest.mock import patch

import frappe
from frappe.permissions import add_user_permission
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, cint, flt, now, nowdate, time_diff_in_hours
from rq.timeouts import JobTimeoutException

from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt, make_rm_stock_entry
from erpnext.manufacturing.doctype.production_plan.test_production_plan import make_bom
from erpnext.manufacturing.doctype.work_order.work_order import (
	OverProductionError,
	StockOverProductionError,
	create_bulk_packing_slips,
	create_job_cards,
	create_pick_list,
	create_work_orders,
	finish_multiple_work_orders,
	make_job_card,
	make_packing_slip,
	make_purchase_order,
	make_stock_entry,
	make_stock_entry_against_multiple_work_orders,
	make_work_order,
	stop_unstop,
	stop_unstop_for_form,
)
from erpnext.manufacturing.doctype.workstation.test_workstation import make_workstation
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import set_perpetual_inventory
from erpnext.stock.doctype.stock_entry import test_stock_entry
from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
from erpnext.stock.get_item_details import get_default_bom
from erpnext.stock.utils import get_bin
from erpnext.tests.utils import get_user_without_roles


class TestWorkOrder(IntegrationTestCase):
	def setUp(self):
		set_perpetual_inventory(0)
		self.warehouse = "_Test Warehouse 2 - _TC"
		self.item = "_Test Item"

	def check_planned_qty(self):

		planned0 = frappe.db.get_value("Bin", {"item_code": "_Test FG Item",
			"warehouse": "_Test Warehouse 1 - _TC"}, "planned_qty") or 0

		wo_order = make_wo_order_test_record()

		planned1 = frappe.db.get_value("Bin", {"item_code": "_Test FG Item",
			"warehouse": "_Test Warehouse 1 - _TC"}, "planned_qty")

		self.assertEqual(planned1, planned0 + 10)

		# add raw materials to stores
		test_stock_entry.make_stock_entry(item_code="_Test Item",
			target="Stores - _TC", qty=100, basic_rate=100)
		test_stock_entry.make_stock_entry(item_code="_Test Item Home Desktop 100",
			target="Stores - _TC", qty=100, basic_rate=100)

		# from stores to wip
		s = frappe.get_doc(make_stock_entry(wo_order.name, "Material Transfer for Manufacture", 4))
		for d in s.get("items"):
			d.s_warehouse = "Stores - _TC"
		s.insert()
		s.submit()

		# from wip to fg
		s = frappe.get_doc(make_stock_entry(wo_order.name, "Manufacture", 4))
		s.insert()
		s.submit()

		self.assertEqual(frappe.db.get_value("Work Order", wo_order.name, "produced_qty"), 4)

		planned2 = frappe.db.get_value("Bin", {"item_code": "_Test FG Item",
			"warehouse": "_Test Warehouse 1 - _TC"}, "planned_qty")

		self.assertEqual(planned2, planned0 + 6)

		return wo_order

	def test_over_production(self):
		wo_doc = self.check_planned_qty()

		test_stock_entry.make_stock_entry(item_code="_Test Item",
			target="_Test Warehouse - _TC", qty=100, basic_rate=100)
		test_stock_entry.make_stock_entry(item_code="_Test Item Home Desktop 100",
			target="_Test Warehouse - _TC", qty=100, basic_rate=100)

		def manufacture_more_than_transferred():
			s = frappe.get_doc(make_stock_entry(wo_doc.name, "Manufacture", 7))
			s.insert()
			s.submit()

		# All transferred materials are used up, so this is stopped while the entry's items are added
		self.assertRaises(frappe.ValidationError, manufacture_more_than_transferred)

	def test_planned_operating_cost(self):
		wo_order = make_wo_order_test_record(item="_Test FG Item 2",
			planned_start_date=now(), qty=1, do_not_save=True)
		wo_order.set_work_order_operations()
		cost = wo_order.planned_operating_cost
		wo_order.qty = 2
		wo_order.set_work_order_operations()
		self.assertEqual(wo_order.planned_operating_cost, cost * 2)

	def test_resered_qty_for_partial_completion(self):
		item = "_Test Item"
		warehouse = create_warehouse("Test Warehouse for reserved_qty - _TC")

		bin1_at_start = get_bin(item, warehouse)

		# reset to correct value
		bin1_at_start.update_reserved_qty_for_production()

		wo_order = make_wo_order_test_record(item="_Test FG Item", qty=2,
			source_warehouse=warehouse, skip_transfer=1)

		bin1_on_submit = get_bin(item, warehouse)

		# reserved qty for production is updated
		self.assertEqual(cint(bin1_at_start.reserved_qty_for_production) + 2,
			cint(bin1_on_submit.reserved_qty_for_production))

		test_stock_entry.make_stock_entry(item_code="_Test Item",
			target=warehouse, qty=100, basic_rate=100)
		test_stock_entry.make_stock_entry(item_code="_Test Item Home Desktop 100",
			target=warehouse, qty=100, basic_rate=100)

		s = frappe.get_doc(make_stock_entry(wo_order.name, "Manufacture", 1))
		s.submit()

		bin1_at_completion = get_bin(item, warehouse)

		self.assertEqual(cint(bin1_at_completion.reserved_qty_for_production),
			cint(bin1_on_submit.reserved_qty_for_production) - 1)

	def test_production_item(self):
		wo_order = make_wo_order_test_record(item="_Test FG Item", qty=1, do_not_save=True)
		frappe.db.set_value("Item", "_Test FG Item", "end_of_life", "2000-1-1")

		self.assertRaises(frappe.ValidationError, wo_order.save)

		frappe.db.set_value("Item", "_Test FG Item", "end_of_life", None)
		frappe.db.set_value("Item", "_Test FG Item", "disabled", 1)

		self.assertRaises(frappe.ValidationError, wo_order.save)

		frappe.db.set_value("Item", "_Test FG Item", "disabled", 0)

		wo_order = make_wo_order_test_record(item="_Test Variant Item", qty=1, do_not_save=True)
		# Template items are rejected by validate_is_not_template_item
		self.assertRaises(frappe.ValidationError, wo_order.save)

	def test_stop_needs_permission_on_the_order(self):
		wo_order = make_wo_order_test_record()

		# Can write Work Orders, but only for another company
		user = "test_wo_other_company@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc({"doctype": "User", "email": user, "first_name": "Test WO", "send_welcome_email": 0}).insert()
		frappe.get_doc("User", user).add_roles("Manufacturing User")
		add_user_permission("Company", "_Test Company 1", user)

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(user)
		self.assertTrue(frappe.has_permission("Work Order", "write"))
		self.assertRaises(frappe.PermissionError, stop_unstop_for_form, wo_order.name, "Stopped")

		# Another document's action stopping its Work Orders doesn't need the user's Work Order permission
		self.assertEqual(stop_unstop(wo_order.name, "Stopped"), "Stopped")

	def test_finish_multiple_work_orders_permission(self):
		wo_order = make_wo_order_test_record()
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, finish_multiple_work_orders, [{"work_order": wo_order.name, "finished_qty": 1}])

	def test_reserved_qty_for_production_submit(self):
		self.bin1_at_start = get_bin(self.item, self.warehouse)

		# reset to correct value
		self.bin1_at_start.update_reserved_qty_for_production()

		self.wo_order = make_wo_order_test_record(item="_Test FG Item", qty=2,
			source_warehouse=self.warehouse)

		self.bin1_on_submit = get_bin(self.item, self.warehouse)

		# reserved qty for production is updated
		self.assertEqual(cint(self.bin1_at_start.reserved_qty_for_production) + 2,
			cint(self.bin1_on_submit.reserved_qty_for_production))
		self.assertEqual(cint(self.bin1_at_start.projected_qty),
			cint(self.bin1_on_submit.projected_qty) + 2)

	def test_reserved_qty_for_production_cancel(self):
		self.test_reserved_qty_for_production_submit()

		self.wo_order.cancel()

		bin1_on_cancel = get_bin(self.item, self.warehouse)

		# reserved_qty_for_producion updated
		self.assertEqual(cint(self.bin1_at_start.reserved_qty_for_production),
			cint(bin1_on_cancel.reserved_qty_for_production))
		self.assertEqual(self.bin1_at_start.projected_qty,
			cint(bin1_on_cancel.projected_qty))

	def test_reserved_qty_for_production_on_stock_entry(self):
		test_stock_entry.make_stock_entry(item_code="_Test Item",
			target=self.warehouse, qty=100, basic_rate=100)
		test_stock_entry.make_stock_entry(item_code="_Test Item Home Desktop 100",
			target=self.warehouse, qty=100, basic_rate=100)

		self.test_reserved_qty_for_production_submit()

		s = frappe.get_doc(make_stock_entry(self.wo_order.name,
			"Material Transfer for Manufacture", 2))

		s.submit()

		bin1_on_start_production = get_bin(self.item, self.warehouse)

		# reserved_qty_for_producion updated
		self.assertEqual(cint(self.bin1_at_start.reserved_qty_for_production),
			cint(bin1_on_start_production.reserved_qty_for_production))

		# projected qty will now be 2 less (becuase of item movement)
		self.assertEqual(cint(self.bin1_at_start.projected_qty),
			cint(bin1_on_start_production.projected_qty) + 2)

		s = frappe.get_doc(make_stock_entry(self.wo_order.name, "Manufacture", 2))

		bin1_on_end_production = get_bin(self.item, self.warehouse)

		# no change in reserved / projected
		self.assertEqual(cint(bin1_on_end_production.reserved_qty_for_production),
			cint(bin1_on_start_production.reserved_qty_for_production))
		self.assertEqual(cint(bin1_on_end_production.projected_qty),
			cint(bin1_on_end_production.projected_qty))

	def test_reserved_qty_for_stopped_production(self):
		test_stock_entry.make_stock_entry(item_code="_Test Item",
			target=self.warehouse, qty=100, basic_rate=100)
		test_stock_entry.make_stock_entry(item_code="_Test Item Home Desktop 100",
			target=self.warehouse, qty=100, basic_rate=100)

		# 	0 0 0

		self.test_reserved_qty_for_production_submit()

		# 2 0 -2

		s = frappe.get_doc(make_stock_entry(self.wo_order.name,
			"Material Transfer for Manufacture", 1))

		s.submit()

		# 1 -1 0

		bin1_on_start_production = get_bin(self.item, self.warehouse)

		# reserved_qty_for_producion updated
		self.assertEqual(cint(self.bin1_at_start.reserved_qty_for_production) + 1,
			cint(bin1_on_start_production.reserved_qty_for_production))

		# projected qty will now be 2 less (becuase of item movement)
		self.assertEqual(cint(self.bin1_at_start.projected_qty),
			cint(bin1_on_start_production.projected_qty) + 2)

		# STOP
		stop_unstop(self.wo_order.name, "Stopped")

		bin1_on_stop_production = get_bin(self.item, self.warehouse)

		# no change in reserved / projected
		self.assertEqual(cint(bin1_on_stop_production.reserved_qty_for_production),
			cint(self.bin1_at_start.reserved_qty_for_production))
		self.assertEqual(cint(bin1_on_stop_production.projected_qty) + 1,
			cint(self.bin1_at_start.projected_qty))

	def test_scrap_material_qty(self):
		wo_order = make_wo_order_test_record(planned_start_date=now(), qty=2)

		# add raw materials to stores
		test_stock_entry.make_stock_entry(item_code="_Test Item",
			target="Stores - _TC", qty=10, basic_rate=5000.0)
		test_stock_entry.make_stock_entry(item_code="_Test Item Home Desktop 100",
			target="Stores - _TC", qty=10, basic_rate=1000.0)

		s = frappe.get_doc(make_stock_entry(wo_order.name, "Material Transfer for Manufacture", 2))
		for d in s.get("items"):
			d.s_warehouse = "Stores - _TC"
		s.insert()
		s.submit()

		s = frappe.get_doc(make_stock_entry(wo_order.name, "Manufacture", 2))
		s.insert()
		s.submit()

		wo_order_details = frappe.db.get_value("Work Order", wo_order.name,
			["scrap_warehouse", "qty", "produced_qty", "bom_no"], as_dict=1)

		scrap_item_details = get_scrap_item_details(wo_order_details.bom_no)

		self.assertEqual(wo_order_details.produced_qty, 2)

		for item in s.items:
			if item.bom_no and item.item_code in scrap_item_details:
				self.assertEqual(wo_order_details.scrap_warehouse, item.t_warehouse)
				self.assertEqual(flt(wo_order_details.qty) * flt(scrap_item_details[item.item_code]), item.qty)

	def test_allow_overproduction(self):
		allow_overproduction("overproduction_percentage_for_work_order", 0)
		wo_order = make_wo_order_test_record(planned_start_date=now(), qty=2)
		test_stock_entry.make_stock_entry(item_code="_Test Item",
			target="_Test Warehouse - _TC", qty=10, basic_rate=5000.0)
		test_stock_entry.make_stock_entry(item_code="_Test Item Home Desktop 100",
			target="_Test Warehouse - _TC", qty=10, basic_rate=1000.0)

		s = frappe.get_doc(make_stock_entry(wo_order.name, "Material Transfer for Manufacture", 3))
		s.insert()
		self.assertRaises(StockOverProductionError, s.submit)

		allow_overproduction("overproduction_percentage_for_work_order", 50)
		s.load_from_db()
		s.submit()
		self.assertEqual(s.docstatus, 1)

		allow_overproduction("overproduction_percentage_for_work_order", 0)

	def test_over_production_for_sales_order(self):
		so = make_sales_order(item_code="_Test FG Item", qty=2)

		allow_overproduction("overproduction_percentage_for_sales_order", 0)
		wo_order = make_wo_order_test_record(planned_start_date=now(),
			sales_order=so.name, qty=3, do_not_save=True)

		self.assertRaises(OverProductionError, wo_order.save)

		allow_overproduction("overproduction_percentage_for_sales_order", 50)
		wo_order = make_wo_order_test_record(planned_start_date=now(),
			sales_order=so.name, qty=3)

		wo_order.submit()
		self.assertEqual(wo_order.docstatus, 1)

		allow_overproduction("overproduction_percentage_for_sales_order", 0)

	def test_work_order_with_non_stock_item(self):
		items = {"Finished Good Test Item For non stock": 1, "_Test FG Item": 1, "_Test FG Non Stock Item": 0}
		for item, is_stock_item in items.items():
			make_item(item, {
				"is_stock_item": is_stock_item,
			})

		if not frappe.db.get_value("Item Price", {"item_code": "_Test FG Non Stock Item"}):
			frappe.get_doc({
				"doctype": "Item Price",
				"item_code": "_Test FG Non Stock Item",
				"price_list_rate": 1000,
				"price_list": "Standard Buying",
			}).insert(ignore_permissions=True)

		fg_item = "Finished Good Test Item For non stock"
		test_stock_entry.make_stock_entry(item_code="_Test FG Item",
			target="_Test Warehouse - _TC", qty=1, basic_rate=100)

		if not frappe.db.get_value("BOM", {"item": fg_item}):
			make_bom(item=fg_item, rate=1000, raw_materials=["_Test FG Item", "_Test FG Non Stock Item"])

		wo = make_wo_order_test_record(production_item=fg_item)

		se = frappe.get_doc(make_stock_entry(wo.name, "Material Transfer for Manufacture", 1))
		se.insert()
		se.submit()

		ste = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", 1))
		ste.insert()
		self.assertEqual(len(ste.additional_costs), 1)
		self.assertEqual(ste.total_additional_costs, 1000)

	def test_job_card(self):
		data = frappe.get_cached_value("BOM",
			{"docstatus": 1, "with_operations": 1, "company": "_Test Company"}, ["name", "item"])

		if data:
			bom, bom_item = data

			bom_doc = frappe.get_doc("BOM", bom)
			work_order = make_wo_order_test_record(item=bom_item, qty=1, bom_no=bom)
			make_job_cards(work_order)

			job_cards = frappe.get_all("Job Card", filters={"work_order": work_order.name})
			self.assertEqual(len(job_cards), len(bom_doc.operations))

	def test_work_order_with_non_transfer_item(self):
		items = {"Finished Good Transfer Item": 1, "_Test FG Item": 1, "_Test FG Item 1": 0}
		for item, allow_transfer in items.items():
			make_item(item)
			# make_item doesn't change items that already exist, e.g. from the test records
			frappe.db.set_value("Item", item, "skip_transfer_for_manufacture", cint(not allow_transfer))

		fg_item = "Finished Good Transfer Item"
		test_stock_entry.make_stock_entry(item_code="_Test FG Item",
			target="_Test Warehouse - _TC", qty=1, basic_rate=100)
		test_stock_entry.make_stock_entry(item_code="_Test FG Item 1",
			target="_Test Warehouse - _TC", qty=1, basic_rate=100)

		# a new default BOM, so its rows follow the items' settings above
		make_bom(item=fg_item, raw_materials=["_Test FG Item", "_Test FG Item 1"])

		# Items that skip the transfer are taken from their source warehouse, where the stock entries above put them
		wo = make_wo_order_test_record(production_item=fg_item, source_warehouse="_Test Warehouse - _TC")
		ste = frappe.get_doc(make_stock_entry(wo.name, "Material Transfer for Manufacture", 1))
		ste.insert()
		ste.submit()
		self.assertEqual(len(ste.items), 1)
		ste1 = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", 1))
		self.assertEqual(len(ste1.items), 3)


FG_ITEM = "_Test Work Order Packing FG"
RM_ITEM = "_Test Work Order Packing RM"
WIP_WAREHOUSE = "_Test Warehouse - _TC"
FG_WAREHOUSE = "_Test Warehouse 1 - _TC"


class TestWorkOrderPackingAndSubcontracting(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		from erpnext.stock.doctype.packing_slip.test_packing_slip import (
			PACKAGE_TYPE,
			make_package_type,
			make_test_packing_items,
		)

		super().setUpClass()
		make_item(FG_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		make_item(RM_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		cls.bom = frappe.db.get_value("BOM", {"item": FG_ITEM, "is_active": 1, "is_default": 1}) \
			or make_bom(item=FG_ITEM, raw_materials=[RM_ITEM], rate=10).name

		make_test_packing_items()
		cls.package_type = make_package_type(PACKAGE_TYPE, 1).name

	def setUp(self):
		from erpnext.stock.doctype.packing_slip.test_packing_slip import PACKING_MATERIAL, SOURCE_WAREHOUSE

		frappe.db.savepoint("before_test_work_order_packing")
		self.addCleanup(frappe.db.rollback, save_point="before_test_work_order_packing")

		test_stock_entry.make_stock_entry(item_code=RM_ITEM, target=WIP_WAREHOUSE, qty=100, basic_rate=10)
		test_stock_entry.make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=100, basic_rate=1)

	def test_make_packing_slip(self):
		wo = make_packed_test_work_order(10, produced_qty=6)

		ps = make_packing_slip(frappe.as_json([wo.name]))
		self.assertEqual([(d.work_order, d.item_code, d.qty, d.source_warehouse) for d in ps.items], [(wo.name, FG_ITEM, 6, FG_WAREHOUSE)])
		ps.package_type = self.package_type
		ps.insert()
		ps.submit()

		wo.reload()
		self.assertEqual((wo.packed_qty, wo.per_packed), (6, 60))

		# Nothing left to pack
		self.assertEqual(make_packing_slip([wo.name]).items, [])

		# Qty per Carton limits the qty of a new Packing Slip
		wo = make_packed_test_work_order(10, produced_qty=6)
		wo.db_set("qty_per_carton", 4)
		self.assertEqual([d.qty for d in make_packing_slip([wo.name]).items], [4])

		self.assertRaises(frappe.ValidationError, make_packing_slip, [])

	def test_make_packing_slip_for_multiple_customers(self):
		wo_1 = make_packed_test_work_order(5, produced_qty=5)
		wo_2 = make_packed_test_work_order(5, produced_qty=5)
		wo_1.db_set("customer", "_Test Customer")
		wo_2.db_set("customer", "_Test Customer 1")
		self.assertRaises(frappe.ValidationError, make_packing_slip, [wo_1.name, wo_2.name])

		wo_2.db_set("customer", "_Test Customer")
		ps = make_packing_slip([wo_1.name, wo_2.name])
		self.assertEqual(ps.customer, "_Test Customer")
		self.assertEqual(sorted(d.work_order for d in ps.items), sorted([wo_1.name, wo_2.name]))

	def test_packing_slip_work_order_validations(self):
		from erpnext.projects.doctype.project.test_project import create_project

		wo = make_packed_test_work_order(10, produced_qty=6)
		wo.db_set("customer", "_Test Customer")

		def make_wo_packing_slip():
			ps = make_packing_slip([wo.name])
			ps.package_type = self.package_type
			return ps

		ps = make_wo_packing_slip()
		ps.items[0].item_code = RM_ITEM
		self.assertRaisesRegex(frappe.ValidationError, "Item Code does not match", ps.insert)

		ps = make_wo_packing_slip()
		ps.items[0].work_order = make_wo_order_test_record(production_item=FG_ITEM, bom_no=self.bom, qty=5,
			stock_uom="Nos", do_not_submit=True).name
		self.assertRaisesRegex(frappe.ValidationError, "is not submitted", ps.insert)

		so = make_sales_order(item_code=FG_ITEM, qty=10, rate=100)
		ps = make_wo_packing_slip()
		ps.items[0].sales_order = so.name
		ps.items[0].sales_order_item = so.items[0].name
		self.assertRaisesRegex(frappe.ValidationError, "Sales Order does not match", ps.insert)

		ps = make_wo_packing_slip()
		ps.customer = "_Test Customer 1"
		self.assertRaisesRegex(frappe.ValidationError, "Customer .* does not match", ps.insert)

		# The Work Order's project comes along and must stay
		wo.db_set("project", create_project().name)
		ps = make_wo_packing_slip()
		self.assertEqual(ps.project, wo.project)
		ps.project = None
		self.assertRaisesRegex(frappe.ValidationError, "Project .* does not match", ps.insert)
		ps.project = wo.project
		ps.insert()

	def test_reassigned_packing_slip_can_be_nested_and_unpacked(self):
		from erpnext.stock.doctype.packing_slip.packing_slip import (
			make_unpack_packing_slip,
			reassign_sales_order,
		)
		from erpnext.stock.doctype.packing_slip.test_packing_slip import make_pallet

		wo = make_packed_test_work_order(10, produced_qty=6)
		ps = make_packing_slip([wo.name])
		ps.package_type = self.package_type
		ps.insert()
		ps.submit()

		# Packed for stock, then given to a customer's order
		so = make_sales_order(item_code=FG_ITEM, qty=10, rate=100)
		reassign_sales_order([ps.name], so.name)

		unpack = make_unpack_packing_slip(ps.name)
		self.assertEqual((unpack.items[0].work_order, unpack.items[0].sales_order), (wo.name, so.name))
		unpack.insert()

		pallet = make_pallet(ps.name)
		self.assertEqual((pallet.items[0].work_order, pallet.items[0].sales_order), (wo.name, so.name))
		pallet.insert()

	def test_create_bulk_packing_slips(self):
		wo = make_packed_test_work_order(10, produced_qty=6)

		self.assertRaises(frappe.ValidationError, create_bulk_packing_slips, wo.name, self.package_type, 2, 0)
		self.assertRaises(frappe.ValidationError, create_bulk_packing_slips, wo.name, None, 2, 1)
		# More than what's unpacked
		self.assertRaises(frappe.ValidationError, create_bulk_packing_slips, wo.name, self.package_type, 4, 2)

		names = create_bulk_packing_slips(wo.name, self.package_type, 2, 3)
		self.assertEqual(len(names), 3)
		self.assertEqual([frappe.db.get_value("Packing Slip", name, "docstatus") for name in names], [1, 1, 1])

		wo.reload()
		self.assertEqual(wo.packed_qty, 6)

	def test_make_purchase_order(self):
		wo = make_packed_test_work_order(10)
		draft_wo = make_wo_order_test_record(production_item=FG_ITEM, bom_no=self.bom, qty=5, stock_uom="Nos", do_not_submit=True)

		po = make_purchase_order(frappe.as_json([wo.name, draft_wo.name]), supplier="_Test Supplier")
		self.assertEqual(po.is_subcontracted, 1)
		self.assertEqual(po.supplier, "_Test Supplier")
		self.assertEqual(
			[(d.item_code, d.qty, d.work_order, d.bom, d.warehouse) for d in po.items],
			[(FG_ITEM, 10, wo.name, self.bom, FG_WAREHOUSE)],
		)

		# Only what's not transferred for manufacture yet
		transfer_materials(wo, 4)
		po = make_purchase_order([wo.name])
		self.assertEqual([d.qty for d in po.items], [6])

		self.assertRaises(frappe.ValidationError, make_purchase_order, [])

	def test_create_work_orders(self):
		so = make_sales_order(item_code=FG_ITEM, qty=3, rate=100)

		names = create_work_orders(frappe.as_json([{
			"item_code": FG_ITEM,
			"bom_no": self.bom,
			"production_qty": 3,
			"warehouse": FG_WAREHOUSE,
			"sales_order": so.name,
			"sales_order_item": so.items[0].name,
		}]), "_Test Company")
		wo = frappe.get_doc("Work Order", names[0])
		self.assertEqual((wo.production_item, wo.qty, wo.fg_warehouse), (FG_ITEM, 3, FG_WAREHOUSE))
		self.assertEqual((wo.customer, wo.sales_order, wo.order_line_no), ("_Test Customer", so.name, 1))
		self.assertEqual(wo.expected_delivery_date, so.delivery_date)

		self.assertRaises(frappe.ValidationError, create_work_orders, [{"item_code": FG_ITEM, "production_qty": 1}], "_Test Company")
		self.assertRaises(frappe.ValidationError, create_work_orders, [{"item_code": FG_ITEM, "bom_no": self.bom}], "_Test Company")

		wo = make_work_order(self.bom, FG_ITEM, qty=4)
		self.assertEqual([(d.item_code, d.required_qty) for d in wo.required_items], [(RM_ITEM, 4)])

	def test_create_pick_list(self):
		wo = make_packed_test_work_order(10)
		pick_list = create_pick_list(wo.name, for_qty=5)
		self.assertEqual(pick_list.purpose, "Material Transfer for Manufacture")
		self.assertEqual(pick_list.for_qty, 5)
		self.assertEqual([(d.item_code, d.qty) for d in pick_list.locations], [(RM_ITEM, 5)])


PROJECTED_FG_ITEM = "_Test Work Order Projected FG"
PROJECTED_RM_ITEM = "_Test Work Order Projected RM"
PROJECTED_SOURCE_WAREHOUSE = "_Test Warehouse 2 - _TC"


class TestWorkOrderProjectedQty(IntegrationTestCase):
	"""What a Work Order holds in its WIP warehouse stays reserved, so projected qty only changes where stock goes"""

	@classmethod
	def setUpClass(cls):
		from erpnext.stock.doctype.packing_slip.test_packing_slip import (
			PACKAGE_TYPE,
			make_package_type,
			make_test_packing_items,
		)

		super().setUpClass()
		make_item(PROJECTED_FG_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		make_item(PROJECTED_RM_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		cls.bom = frappe.db.get_value("BOM", {"item": PROJECTED_FG_ITEM, "is_active": 1, "is_default": 1}) \
			or make_bom(item=PROJECTED_FG_ITEM, raw_materials=[PROJECTED_RM_ITEM], rate=10).name

		make_test_packing_items()
		cls.package_type = make_package_type(PACKAGE_TYPE, 1).name

	def setUp(self):
		from erpnext.stock.doctype.packing_slip.test_packing_slip import PACKING_MATERIAL, SOURCE_WAREHOUSE

		frappe.db.savepoint("before_test_work_order_projected_qty")
		self.addCleanup(frappe.db.rollback, save_point="before_test_work_order_projected_qty")

		test_stock_entry.make_stock_entry(item_code=PROJECTED_RM_ITEM, target=PROJECTED_SOURCE_WAREHOUSE, qty=100,
			basic_rate=10)
		test_stock_entry.make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=100, basic_rate=1)

	def test_materials_transferred_to_wip_stay_reserved(self):
		wo = self.make_work_order()
		self.assertBins(PROJECTED_RM_ITEM, {
			PROJECTED_SOURCE_WAREHOUSE: {"actual_qty": 100, "reserved_qty_for_production": 10, "projected_qty": 90},
			WIP_WAREHOUSE: {"actual_qty": 0, "reserved_qty_for_production": 0, "projected_qty": 0},
		})

		self.submit_stock_entry(wo, "Material Transfer for Manufacture", 10)
		self.assertBins(PROJECTED_RM_ITEM, {
			PROJECTED_SOURCE_WAREHOUSE: {"actual_qty": 90, "reserved_qty_for_production": 0, "projected_qty": 90},
			WIP_WAREHOUSE: {"actual_qty": 10, "reserved_qty_for_production": 10, "projected_qty": 0},
		})

		self.submit_stock_entry(wo, "Manufacture", 4)
		self.assertBins(PROJECTED_RM_ITEM, {
			WIP_WAREHOUSE: {"actual_qty": 6, "reserved_qty_for_production": 6, "projected_qty": 0},
		})
		self.assertBins(PROJECTED_FG_ITEM, {
			FG_WAREHOUSE: {"actual_qty": 4, "planned_qty": 6, "projected_qty": 10},
		})

		# What a stopped Work Order leaves in the WIP warehouse is available again
		stop_unstop(wo.name, "Stopped")
		self.assertBins(PROJECTED_RM_ITEM, {
			WIP_WAREHOUSE: {"actual_qty": 6, "reserved_qty_for_production": 0, "projected_qty": 6},
		})

	def test_finished_goods_produced_in_wip_stay_planned_until_packed(self):
		wo = self.make_work_order(skip_transfer=1, packing_slip_required=1, produce_fg_in_wip_warehouse=1)
		self.assertBins(PROJECTED_FG_ITEM, {
			WIP_WAREHOUSE: {"actual_qty": 0, "reserved_qty_for_production": 0, "projected_qty": 0},
			FG_WAREHOUSE: {"actual_qty": 0, "planned_qty": 10, "projected_qty": 10},
		})

		self.submit_stock_entry(wo, "Manufacture", 6)
		produced_6_state = {
			WIP_WAREHOUSE: {"actual_qty": 6, "reserved_qty_for_production": 6, "projected_qty": 0},
			FG_WAREHOUSE: {"actual_qty": 0, "planned_qty": 10, "projected_qty": 10},
		}
		self.assertBins(PROJECTED_FG_ITEM, produced_6_state)

		ps = self.submit_packing_slip(wo)
		self.assertBins(PROJECTED_FG_ITEM, {
			WIP_WAREHOUSE: {"actual_qty": 0, "reserved_qty_for_production": 0, "projected_qty": 0},
			FG_WAREHOUSE: {"actual_qty": 6, "planned_qty": 4, "projected_qty": 10},
		})

		ps.cancel()
		self.assertBins(PROJECTED_FG_ITEM, produced_6_state)

		self.submit_stock_entry(wo, "Manufacture", 4)
		self.assertEqual(frappe.db.get_value("Work Order", wo.name, "status"), "To Pack")
		self.assertBins(PROJECTED_FG_ITEM, {
			WIP_WAREHOUSE: {"actual_qty": 10, "reserved_qty_for_production": 10, "projected_qty": 0},
			FG_WAREHOUSE: {"actual_qty": 0, "planned_qty": 10, "projected_qty": 10},
		})

		self.submit_packing_slip(wo)
		self.assertEqual(frappe.db.get_value("Work Order", wo.name, "status"), "Completed")
		self.assertBins(PROJECTED_FG_ITEM, {
			WIP_WAREHOUSE: {"actual_qty": 0, "reserved_qty_for_production": 0, "projected_qty": 0},
			FG_WAREHOUSE: {"actual_qty": 10, "planned_qty": 0, "projected_qty": 10},
		})

	def test_materials_transferred_over_required_qty_stay_available(self):
		allow_overproduction("overproduction_percentage_for_work_order", 20)

		wo = self.make_work_order()
		self.submit_stock_entry(wo, "Material Transfer for Manufacture", 12)
		self.assertBins(PROJECTED_RM_ITEM, {
			PROJECTED_SOURCE_WAREHOUSE: {"actual_qty": 88, "reserved_qty_for_production": 0, "projected_qty": 88},
			WIP_WAREHOUSE: {"actual_qty": 12, "reserved_qty_for_production": 10, "projected_qty": 2},
		})

	def test_source_reservation_follows_each_work_orders_transfer_setting(self):
		# Rows of Work Orders that transfer and that skip transfer, for the same item and source warehouse
		with_transfer = self.make_work_order()
		self.submit_stock_entry(with_transfer, "Material Transfer for Manufacture", 4)

		without_transfer = self.make_work_order(skip_transfer=1)
		self.submit_stock_entry(without_transfer, "Manufacture", 3)

		# 6 still to be transferred and 7 still to be consumed
		self.assertBins(PROJECTED_RM_ITEM, {
			PROJECTED_SOURCE_WAREHOUSE: {"actual_qty": 93, "reserved_qty_for_production": 13, "projected_qty": 80},
			WIP_WAREHOUSE: {"actual_qty": 4, "reserved_qty_for_production": 4, "projected_qty": 0},
		})

	def test_materials_consumed_from_wip_are_reserved_there(self):
		test_stock_entry.make_stock_entry(item_code=PROJECTED_RM_ITEM, target=WIP_WAREHOUSE, qty=10, basic_rate=10)

		wo = self.make_work_order(skip_transfer=1, from_wip_warehouse=1)
		self.assertBins(PROJECTED_RM_ITEM, {
			PROJECTED_SOURCE_WAREHOUSE: {"actual_qty": 100, "reserved_qty_for_production": 0, "projected_qty": 100},
			WIP_WAREHOUSE: {"actual_qty": 10, "reserved_qty_for_production": 10, "projected_qty": 0},
		})

		self.submit_stock_entry(wo, "Manufacture", 4)
		self.assertBins(PROJECTED_RM_ITEM, {
			PROJECTED_SOURCE_WAREHOUSE: {"actual_qty": 100, "reserved_qty_for_production": 0, "projected_qty": 100},
			WIP_WAREHOUSE: {"actual_qty": 6, "reserved_qty_for_production": 6, "projected_qty": 0},
		})

	def test_rejected_and_lost_finished_goods_leave_wip(self):
		wo = self.make_work_order(skip_transfer=1, packing_slip_required=1, produce_fg_in_wip_warehouse=1)
		self.submit_stock_entry(wo, "Manufacture", 6)

		# Lost finished goods are issued from the WIP warehouse against the Work Order
		se = test_stock_entry.make_stock_entry(item_code=PROJECTED_FG_ITEM, source=WIP_WAREHOUSE, qty=2,
			basic_rate=10, do_not_save=True)
		se.items[0].work_order = wo.name
		se.insert()
		se.submit()
		self.assertEqual(frappe.db.get_value("Work Order", wo.name, "reconciled_qty"), 2)
		self.assertBins(PROJECTED_FG_ITEM, {
			WIP_WAREHOUSE: {"actual_qty": 4, "reserved_qty_for_production": 4, "projected_qty": 0},
			FG_WAREHOUSE: {"actual_qty": 0, "planned_qty": 8, "projected_qty": 8},
		})

		se.cancel()
		self.assertBins(PROJECTED_FG_ITEM, {
			WIP_WAREHOUSE: {"actual_qty": 6, "reserved_qty_for_production": 6, "projected_qty": 0},
			FG_WAREHOUSE: {"actual_qty": 0, "planned_qty": 10, "projected_qty": 10},
		})

	def test_writing_off_finished_goods_updates_status(self):
		wo = self.make_work_order(skip_transfer=1, packing_slip_required=1, produce_fg_in_wip_warehouse=1)
		self.submit_stock_entry(wo, "Manufacture", 8)
		self.submit_packing_slip(wo)
		self.submit_stock_entry(wo, "Manufacture", 2)

		# Losing what is left to pack completes the Work Order
		se = test_stock_entry.make_stock_entry(item_code=PROJECTED_FG_ITEM, source=WIP_WAREHOUSE, qty=2,
			basic_rate=10, do_not_save=True)
		se.items[0].work_order = wo.name
		se.insert()
		se.submit()
		self.assertEqual(frappe.db.get_value("Work Order", wo.name, "status"), "Completed")

		# Cancelling the loss brings it back to be packed, held in the WIP warehouse and planned in the FG warehouse
		se.cancel()
		self.assertEqual(frappe.db.get_value("Work Order", wo.name, "status"), "To Pack")
		self.assertBins(PROJECTED_FG_ITEM, {
			WIP_WAREHOUSE: {"actual_qty": 2, "reserved_qty_for_production": 2, "projected_qty": 0},
			FG_WAREHOUSE: {"actual_qty": 8, "planned_qty": 2, "projected_qty": 10},
		})

	def test_writing_off_all_finished_goods_needs_no_packing(self):
		wo = self.make_work_order(skip_transfer=1, packing_slip_required=1, produce_fg_in_wip_warehouse=1)
		self.submit_stock_entry(wo, "Manufacture", 10)

		# Nothing is packed: 6 are rejected and 4 are lost
		for target, qty in (("_Test Rejected Warehouse - _TC", 6), (None, 4)):
			se = test_stock_entry.make_stock_entry(item_code=PROJECTED_FG_ITEM, source=WIP_WAREHOUSE, target=target,
				qty=qty, basic_rate=10, do_not_save=True)
			se.items[0].work_order = wo.name
			se.insert()
			se.submit()

		wo.reload()
		self.assertEqual((wo.packed_qty, wo.rejected_qty, wo.reconciled_qty), (0, 6, 4))
		self.assertEqual((wo.packing_status, wo.status), ("Not Applicable", "Completed"))

	def test_nothing_planned_or_reserved_once_produced(self):
		frappe.db.set_single_value("Manufacturing Settings", "under_production_allowance", 20)

		# Produced within the allowance, the Work Order waits to be packed and needs no more materials
		wo = self.make_work_order(skip_transfer=1, packing_slip_required=1)
		self.submit_stock_entry(wo, "Manufacture", 9)
		self.assertEqual(frappe.db.get_value("Work Order", wo.name, "status"), "To Pack")
		self.assertBins(PROJECTED_RM_ITEM, {
			PROJECTED_SOURCE_WAREHOUSE: {"actual_qty": 91, "reserved_qty_for_production": 0, "projected_qty": 91},
		})
		self.assertBins(PROJECTED_FG_ITEM, {
			FG_WAREHOUSE: {"actual_qty": 9, "planned_qty": 0, "projected_qty": 9},
		})

	def test_required_items_available_qty(self):
		from erpnext.stock.stock_availability import get_stock_availability

		available_qty = get_stock_availability(PROJECTED_RM_ITEM, PROJECTED_SOURCE_WAREHOUSE).available_qty
		self.make_work_order()

		# Other Work Orders' materials are taken out
		wo = make_wo_order_test_record(production_item=PROJECTED_FG_ITEM, bom_no=self.bom, qty=10, stock_uom="Nos",
			source_warehouse=PROJECTED_SOURCE_WAREHOUSE, wip_warehouse=WIP_WAREHOUSE, fg_warehouse=FG_WAREHOUSE,
			do_not_submit=True)
		wo.set_available_qty()
		row = wo.required_items[0]
		self.assertEqual((row.actual_qty, row.available_qty), (100, available_qty - 10))

		# Once submitted, its own reservation is added back
		wo.submit()
		wo.set_available_qty()
		self.assertEqual(wo.required_items[0].available_qty, available_qty - 10)

		# Loading refreshes the figures only while materials are still needed
		wo.required_items[0].available_qty = 0
		wo.run_method("onload")
		self.assertEqual(wo.required_items[0].available_qty, available_qty - 10)

		stop_unstop(wo.name, "Stopped")
		wo.reload()
		wo.required_items[0].available_qty = 0
		wo.run_method("onload")
		self.assertEqual(wo.required_items[0].available_qty, 0)

	def make_work_order(self, **settings):
		wo = make_wo_order_test_record(production_item=PROJECTED_FG_ITEM, bom_no=self.bom, qty=10, stock_uom="Nos",
			source_warehouse=PROJECTED_SOURCE_WAREHOUSE, wip_warehouse=WIP_WAREHOUSE, fg_warehouse=FG_WAREHOUSE,
			do_not_save=True)
		wo.update(settings)
		wo.insert()
		wo.submit()
		return wo

	def submit_stock_entry(self, wo, purpose, qty):
		se = frappe.get_doc(make_stock_entry(wo.name, purpose, qty))
		se.insert()
		se.submit()
		return se

	def submit_packing_slip(self, wo):
		ps = make_packing_slip([wo.name])
		ps.package_type = self.package_type
		ps.insert()
		ps.submit()
		return ps

	def assertBins(self, item_code, expected):
		for warehouse, qtys in expected.items():
			actual = frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, list(qtys),
				as_dict=True) or {}
			self.assertEqual({k: flt(actual.get(k)) for k in qtys}, qtys, f"{item_code} in {warehouse}")


ASSEMBLY_ITEM = "_Test Work Order Assembly"
SUB_ASSEMBLY_ITEM = "_Test Work Order Sub Assembly"
REQUIRED_OPERATION = "_Test Work Order Required Operation"
OPTIONAL_OPERATION = "_Test Work Order Optional Operation"
SUB_ASSEMBLY_OPERATION = "_Test Work Order Sub Assembly Operation"


class TestWorkOrderActions(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(FG_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		make_item(RM_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		make_item(SUB_ASSEMBLY_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		make_item(ASSEMBLY_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		if not frappe.db.get_value("BOM", {"item": FG_ITEM, "is_active": 1, "is_default": 1}):
			make_bom(item=FG_ITEM, raw_materials=[RM_ITEM], rate=10)

		cls.sub_assembly_bom = get_default_bom(SUB_ASSEMBLY_ITEM) \
			or make_bom(item=SUB_ASSEMBLY_ITEM, raw_materials=[RM_ITEM], rm_qty=2, rate=10).name
		cls.assembly_bom = get_default_bom(ASSEMBLY_ITEM) \
			or make_bom(item=ASSEMBLY_ITEM, raw_materials=[SUB_ASSEMBLY_ITEM, RM_ITEM], rate=10).name

	def setUp(self):
		frappe.db.savepoint("before_test_work_order_actions")
		self.addCleanup(frappe.db.rollback, save_point="before_test_work_order_actions")

		test_stock_entry.make_stock_entry(item_code=RM_ITEM, target=WIP_WAREHOUSE, qty=100, basic_rate=10)

	def test_stock_entry_qty_defaults_to_balance(self):
		def get_default_qty(wo, purpose):
			return make_stock_entry(wo.name, purpose)["fg_completed_qty"]

		wo = make_packed_test_work_order(10)
		self.assertEqual(get_default_qty(wo, "Material Transfer for Manufacture"), 10)

		transfer_materials(wo, 6)
		wo.reload()
		self.assertEqual(get_default_qty(wo, "Material Transfer for Manufacture"), 4)
		self.assertEqual(get_default_qty(wo, "Manufacture"), 6)

		se = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", 3, process_loss_qty=1))
		se.insert()
		se.submit()
		wo.reload()
		self.assertEqual(get_default_qty(wo, "Manufacture"), 2)

		# Without a transfer, all that's left to produce, less process loss
		allow_overproduction("overproduction_percentage_for_work_order", 0)
		wo = make_wo_order_test_record(production_item=FG_ITEM, qty=10, stock_uom="Nos", skip_transfer=1,
			source_warehouse=WIP_WAREHOUSE)
		se = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", 6, process_loss_qty=2))
		se.insert()
		se.submit()
		wo.reload()
		self.assertEqual(get_default_qty(wo, "Manufacture"), 2)

		self.assertEqual([d.qty for d in make_purchase_order([wo.name]).items], [2])

		se = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", 3))
		se.insert()
		self.assertRaisesRegex(StockOverProductionError, "cannot be greater than maximum quantity", se.submit)

	def test_overproduction_with_transfer(self):
		allow_overproduction("overproduction_percentage_for_work_order", 0)
		wo = make_packed_test_work_order(10)
		transfer_materials(wo, 10)

		se = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", 10, process_loss_qty=1))
		se.insert()
		self.assertRaisesRegex(StockOverProductionError, "Material Transferred", se.submit)

	def test_cancel(self):
		wo = make_packed_test_work_order(10, produced_qty=2)
		self.assertRaisesRegex(frappe.ValidationError, "submitted Stock Entry", wo.cancel)

		wo = make_packed_test_work_order(10)
		stop_unstop(wo.name, "Stopped")
		wo.reload()
		self.assertRaisesRegex(frappe.ValidationError, "Unstop it first", wo.cancel)

		wo = make_packed_test_work_order(10)
		wo.cancel()
		self.assertEqual(frappe.db.get_value("Work Order", wo.name, "status"), "Cancelled")

	def test_work_order_validations(self):
		wo = make_wo_order_test_record(production_item=FG_ITEM, qty=1, stock_uom="Nos", do_not_save=True)
		wo.qty = 0
		self.assertRaisesRegex(frappe.ValidationError, "must be greater than 0", wo.insert)

		so = make_sales_order(item_code=FG_ITEM, qty=10, rate=100)
		wo = make_wo_order_test_record(production_item=FG_ITEM, qty=1, stock_uom="Nos", sales_order=so.name,
			do_not_save=True)
		wo.customer = "_Test Customer 1"
		self.assertRaisesRegex(frappe.ValidationError, "Customer does not match", wo.insert)

		wo.customer = None
		wo.production_item = SUB_ASSEMBLY_ITEM
		wo.bom_no = self.sub_assembly_bom
		self.assertRaisesRegex(frappe.ValidationError, "is not valid", wo.insert)

		so.update_status("Closed")
		wo = make_wo_order_test_record(production_item=FG_ITEM, qty=1, stock_uom="Nos", sales_order=so.name,
			do_not_save=True)
		self.assertRaisesRegex(frappe.ValidationError, "is Closed", wo.insert)

	def test_operation_validations(self):
		wo = make_wo_order_test_record(item="_Test FG Item 2", qty=1, do_not_save=True)
		wo.operations[0].time_in_mins = -1
		self.assertRaisesRegex(frappe.ValidationError, "cannot be a negative number", wo.insert)

	def test_warehouses_required_on_submit(self):
		wo = make_wo_order_test_record(production_item=FG_ITEM, qty=1, stock_uom="Nos", do_not_submit=True)
		wo.wip_warehouse = None
		self.assertRaisesRegex(frappe.ValidationError, "Work-in-Progress Warehouse is required", wo.submit)

		wo.reload()
		wo.required_items[0].source_warehouse = None
		self.assertRaisesRegex(frappe.ValidationError, "Source Warehouse is required", wo.submit)

		# The Work Order's source warehouse fills in a row's missing one
		wo.reload()
		wo.required_items[0].source_warehouse = None
		wo.source_warehouse = WIP_WAREHOUSE
		wo.submit()
		self.assertEqual(wo.required_items[0].source_warehouse, WIP_WAREHOUSE)

	def test_make_bom(self):
		wo = make_packed_test_work_order(10, produced_qty=4)
		bom = frappe.get_doc("Work Order", wo.name).make_bom()
		self.assertEqual(bom.item, FG_ITEM)
		self.assertEqual([(d.item_code, d.qty, d.source_warehouse) for d in bom.items], [(RM_ITEM, 4, WIP_WAREHOUSE)])

	def test_sub_assembly_work_orders(self):
		names = create_work_orders([{
			"item_code": ASSEMBLY_ITEM,
			"bom_no": self.assembly_bom,
			"production_qty": 3,
			"warehouse": FG_WAREHOUSE,
			"source_warehouse": WIP_WAREHOUSE,
			"customer": "_Test Customer",
		}], "_Test Company", create_sub_assembly_work_orders=True)
		self.assertEqual(len(names), 2)

		wo, sub_wo = (frappe.get_doc("Work Order", name) for name in names)
		sub_assembly_row = next(d for d in wo.required_items if d.item_code == SUB_ASSEMBLY_ITEM)
		self.assertEqual(
			(sub_wo.production_item, sub_wo.bom_no, sub_wo.qty, sub_wo.fg_warehouse),
			(SUB_ASSEMBLY_ITEM, self.sub_assembly_bom, 3, WIP_WAREHOUSE),
		)
		self.assertEqual((sub_wo.parent_work_order, sub_wo.work_order_item, sub_wo.customer),
			(wo.name, sub_assembly_row.name, "_Test Customer"))

		# Only what doesn't have a Work Order yet, except for a Material Request
		self.assertEqual(wo.get_sub_assembly_items(), [])
		self.assertEqual([(d["item_code"], d["required_qty"]) for d in wo.get_sub_assembly_items(for_raw_material_request=True)],
			[(SUB_ASSEMBLY_ITEM, 3)])

	def test_make_job_card(self):
		wo = make_wo_order_test_record(item="_Test FG Item 2", qty=2, skip_transfer=1)
		operation = wo.operations[0]

		workstation = make_workstation(workstation_name="_Test Work Order Workstation").name
		job_card = make_job_card(wo.name, operation.operation, workstation, 1, process_loss_qty=1)
		self.assertEqual((job_card.operation_id, job_card.for_quantity, job_card.process_loss_qty, job_card.workstation),
			(operation.name, 2, 1, workstation))

		self.assertRaisesRegex(frappe.ValidationError, "not in Work Order", make_job_card, wo.name, "_Test Operation 2",
			None, 1)

		frappe.db.set_value("Work Order Operation", operation.name, "plan_job_cards", 1)
		row = {"name": operation.name, "operation": operation.operation, "pending_qty": 2}
		self.assertRaisesRegex(frappe.ValidationError, "can not be zero", create_job_cards, wo.name, [{**row, "qty": 0}])
		self.assertRaisesRegex(frappe.ValidationError, "can not be greter than pending", create_job_cards, wo.name,
			[{**row, "qty": 3}])

	def test_optional_operations(self):
		workstation = make_workstation(workstation_name="_Test Work Order Workstation").name
		for operation in (REQUIRED_OPERATION, OPTIONAL_OPERATION, SUB_ASSEMBLY_OPERATION):
			if not frappe.db.exists("Operation", operation):
				frappe.get_doc({"doctype": "Operation", "name": operation, "workstation": workstation}).insert()

		sub_bom = make_bom_with_operations(SUB_ASSEMBLY_ITEM, [(RM_ITEM, None)], [(SUB_ASSEMBLY_OPERATION, 1)])
		bom = make_bom_with_operations(ASSEMBLY_ITEM, [(SUB_ASSEMBLY_ITEM, sub_bom.name), (RM_ITEM, None)],
			[(REQUIRED_OPERATION, 0), (OPTIONAL_OPERATION, 1)])

		wo = make_wo_order_test_record(production_item=ASSEMBLY_ITEM, bom_no=bom.name, qty=1, stock_uom="Nos",
			skip_transfer=1, do_not_save=True)
		wo.use_multi_level_bom = 1
		wo.get_items_and_operations_from_bom()
		self.assertEqual([(d.operation, d.bom, d.optional) for d in wo.operations], [
			(SUB_ASSEMBLY_OPERATION, sub_bom.name, 1),
			(REQUIRED_OPERATION, bom.name, 0),
			(OPTIONAL_OPERATION, bom.name, 1),
		])

		wo.remove(wo.operations[1])
		self.assertRaisesRegex(frappe.ValidationError, "is required by BOM", wo.insert)

		# Re-fetching restores removed operations
		wo.get_items_and_operations_from_bom()
		wo.remove(wo.operations[2])
		wo.insert()
		wo.submit()
		self.assertEqual([d.operation for d in wo.operations], [SUB_ASSEMBLY_OPERATION, REQUIRED_OPERATION])
		self.assertRaisesRegex(frappe.ValidationError, "not in Work Order", make_job_card, wo.name,
			OPTIONAL_OPERATION, workstation, 1)

		# Saved without operations: filled in from the BOM
		wo = make_wo_order_test_record(production_item=ASSEMBLY_ITEM, bom_no=bom.name, qty=1, stock_uom="Nos",
			do_not_save=True)
		wo.set("operations", [])
		wo.insert()
		self.assertEqual([d.operation for d in wo.operations], [REQUIRED_OPERATION, OPTIONAL_OPERATION])

	def test_subcontracting_status_and_dates(self):
		wo = make_packed_test_work_order(10)
		po = make_subcontract_order(wo, 6)
		wo.reload()
		self.assertEqual((wo.subcontract_order_qty, wo.producible_qty, wo.subcontracting_status, wo.status),
			(6, 4, "To Receive", "In Process"))

		send_to_subcontractor(po, "2026-01-05")
		wo.reload()
		self.assertEqual(str(wo.actual_start_date), "2026-01-05")

		receive_subcontracted(po, 4, "2026-01-10")
		wo.reload()
		self.assertEqual((wo.subcontract_received_qty, wo.per_subcontract_received, wo.subcontracting_status),
			(4, 66.667, "To Receive"))
		self.assertEqual(wo.completed_qty, 4)

		receive_subcontracted(po, 2, "2026-01-12")
		wo.reload()
		self.assertEqual((wo.subcontract_received_qty, wo.subcontracting_status), (6, "Received"))
		self.assertFalse(wo.actual_end_date)

		# the rest made in house finishes it
		test_stock_entry.make_stock_entry(item_code=RM_ITEM, target=WIP_WAREHOUSE, qty=4, basic_rate=10,
			posting_date="2026-01-07", posting_time="00:00:00")
		transfer_materials(wo, 4, posting_date="2026-01-07")
		make_manufacture_entry(wo, 4, "2026-01-08")
		wo.reload()
		self.assertEqual((wo.production_status, wo.completed_qty), ("Produced", 10))
		# started with the first of sending to the subcontractor and the transfer, finished with the last
		self.assertEqual((str(wo.actual_start_date), str(wo.actual_end_date)), ("2026-01-05", "2026-01-12"))

	def test_fully_subcontracted_work_order(self):
		wo = make_packed_test_work_order(5)
		po = make_subcontract_order(wo, 5)
		send_to_subcontractor(po, "2026-01-05")
		receive_subcontracted(po, 5, "2026-01-10")

		wo.reload()
		self.assertEqual((wo.producible_qty, wo.production_status, wo.subcontracting_status, wo.completed_qty),
			(0, "Not Applicable", "Received", 5))
		self.assertEqual((str(wo.actual_start_date), str(wo.actual_end_date)), ("2026-01-05", "2026-01-10"))

		# stopping after a partial receipt counts it as received
		wo = make_packed_test_work_order(5)
		po = make_subcontract_order(wo, 5)
		send_to_subcontractor(po, "2026-01-05")
		receive_subcontracted(po, 2, "2026-01-10")
		stop_unstop(wo.name, "Stopped")
		wo.reload()
		self.assertEqual(wo.subcontracting_status, "Received")

	def test_subcontracting_start_date_per_purchase_order_line(self):
		work_orders = [make_packed_test_work_order(5) for i in range(2)]
		po = make_subcontract_order(work_orders, 5)
		self.assertEqual([d.work_order for d in po.items], [wo.name for wo in work_orders])

		# raw materials sent for the first line only
		first_line_rm_rows = [d.name for d in po.supplied_items if d.reference_name == po.items[0].name]
		send_to_subcontractor(po, "2026-01-05", supplied_rows=first_line_rm_rows)
		self.assertEqual([str(frappe.db.get_value("Work Order", wo.name, "actual_start_date")) for wo in work_orders],
			["2026-01-05", "None"])

		# a row added by hand without the supplied row counts for every line of that item
		send_to_subcontractor(po, "2026-01-07", unlink_rows=True)
		self.assertEqual([str(frappe.db.get_value("Work Order", wo.name, "actual_start_date")) for wo in work_orders],
			["2026-01-05", "2026-01-07"])

		# so the refresh never meets a cancelled Work Order
		work_orders[1].reload()
		self.assertRaises(frappe.LinkExistsError, work_orders[1].cancel)

	def test_required_qty_after_partial_subcontracting(self):
		wo = make_packed_test_work_order(10)
		make_subcontract_order(wo, 6)

		# 4 made in house: 1 raw material each
		se = frappe.get_doc(make_stock_entry(wo.name, "Material Transfer for Manufacture", 2))
		self.assertEqual([(d.item_code, d.qty) for d in se.items], [(RM_ITEM, 2)])
		pick_list = create_pick_list(wo.name, for_qty=2)
		self.assertEqual([(d.item_code, d.qty) for d in pick_list.locations], [(RM_ITEM, 2)])

	def test_auto_submitted_stock_entries(self):
		self.addCleanup(frappe.clear_document_cache, "Manufacturing Settings", "Manufacturing Settings")
		frappe.db.set_single_value("Manufacturing Settings", "auto_submit_material_transfer_entry", 1)
		frappe.clear_document_cache("Manufacturing Settings", "Manufacturing Settings")

		wo = make_packed_test_work_order(10)
		se = make_stock_entry(wo.name, "Material Transfer for Manufacture", 4, args={"remarks": "Auto"})
		self.assertEqual((se["docstatus"], se["remarks"]), (1, "Auto"))
		self.assertEqual(frappe.db.get_value("Work Order", wo.name, "material_transferred_for_manufacturing"), 4)

		# by the setting, an entry that fails opens as a draft instead; asked for directly, it fails
		self.addCleanup(frappe.clear_document_cache, "Stock Settings", "Stock Settings")
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)
		frappe.clear_document_cache("Stock Settings", "Stock Settings")
		wo = make_wo_order_test_record(production_item=FG_ITEM, qty=5, stock_uom="Nos",
			source_warehouse="_Test Warehouse 2 - _TC")
		with patch.object(frappe.db, "rollback") as rollback:
			se = make_stock_entry(wo.name, "Material Transfer for Manufacture", 5)
		self.assertEqual(se["docstatus"], 0)
		self.assertTrue(rollback.called)
		self.assertRaises(frappe.ValidationError, make_stock_entry, wo.name, "Material Transfer for Manufacture", 5,
			auto_submit=True)

	def finish_work_orders(self, work_orders, args=None):
		"""Commits and rollbacks only go to a savepoint, so that the test can be undone"""
		db = frappe.db
		db.savepoint("work_order_finished")
		rollback = db.rollback

		with (
			patch.object(db, "commit", side_effect=lambda: db.savepoint("work_order_finished")) as commit,
			patch.object(db, "rollback", side_effect=lambda: rollback(save_point="work_order_finished")),
			patch("frappe.publish_realtime") as publish_realtime,
		):
			try:
				make_stock_entry_against_multiple_work_orders([
					{"work_order": wo.name, "finished_qty": qty} for wo, qty in work_orders
				], args=args)
			finally:
				self.commits = commit.call_count
				self.messages = [d.args[1]["message"] for d in publish_realtime.call_args_list if d.args[0] == "msgprint"]

	def make_work_orders_to_finish(self, *quantities):
		return [
			make_wo_order_test_record(production_item=FG_ITEM, qty=qty, stock_uom="Nos", skip_transfer=1,
				source_warehouse=WIP_WAREHOUSE)
			for qty in quantities
		]

	def assert_produced_qty(self, work_orders, quantities):
		self.assertEqual([
			flt(frappe.db.get_value("Work Order", wo.name, "produced_qty")) for wo in work_orders
		], list(quantities))
		self.assertEqual([
			frappe.db.count("Stock Entry", {"work_order": wo.name}) for wo in work_orders
		], [1 if qty else 0 for qty in quantities])

	def test_finish_multiple_work_orders(self):
		self.assertRaisesRegex(frappe.ValidationError, "Work Orders not selected", finish_multiple_work_orders, [])

		work_orders = self.make_work_orders_to_finish(3, 5)
		self.finish_work_orders(zip(work_orders, (3, 2), strict=True), args={"remarks": "Finished together"})

		self.assert_produced_qty(work_orders, (3, 2))
		self.assertEqual(self.commits, 2)
		self.assertEqual(self.messages, [])
		for wo in work_orders:
			self.assertEqual(frappe.db.get_value("Stock Entry", {"work_order": wo.name, "docstatus": 1}, "remarks"),
				"Finished together")

	def test_finish_multiple_work_orders_continues_after_a_failure(self):
		work_orders = self.make_work_orders_to_finish(3, 5, 4)
		self.finish_work_orders(zip(work_orders, (3, 500, 4), strict=True))

		self.assert_produced_qty(work_orders, (3, 0, 4))
		self.assertEqual(len(self.messages), 1)
		self.assertIn("2 of 3 Work Orders finished", self.messages[0])
		self.assertIn(work_orders[1].name, self.messages[0])
		self.assertIn("should not be greater than Work Order quantity 5", self.messages[0])
		self.assertNotIn(work_orders[0].name, self.messages[0])

	def test_finish_multiple_work_orders_retries_only_the_blocked_one(self):
		work_orders = self.make_work_orders_to_finish(3, 5, 4)
		attempts = []

		def get_blocked(times):
			def make_blocked_stock_entry(work_order, *args, **kwargs):
				stock_entry = make_stock_entry(work_order, *args, **kwargs)
				attempts.append(work_order)
				if work_order == work_orders[1].name and attempts.count(work_order) <= times:
					raise frappe.QueryDeadlockError
				return stock_entry

			return patch("erpnext.manufacturing.doctype.work_order.work_order.make_stock_entry", make_blocked_stock_entry)

		names = [wo.name for wo in work_orders]
		with get_blocked(times=1):
			self.finish_work_orders(zip(work_orders, (1, 2, 1), strict=True))
		self.assertEqual(attempts, [names[0], names[1], names[1], names[2]])
		self.assert_produced_qty(work_orders, (1, 2, 1))
		self.assertEqual(self.messages, [])

		attempts.clear()
		with get_blocked(times=10):
			self.finish_work_orders([(work_orders[1], 2)])
		self.assertEqual(attempts, [names[1]] * 3)
		self.assert_produced_qty(work_orders, (1, 2, 1))
		self.assertIn("Other users were changing the same stock", self.messages[0])

	def test_finish_multiple_work_orders_keeps_finished_ones_when_out_of_time(self):
		work_orders = self.make_work_orders_to_finish(3, 5, 4)

		def make_slow_stock_entry(work_order, *args, **kwargs):
			if work_order == work_orders[1].name:
				raise JobTimeoutException
			return make_stock_entry(work_order, *args, **kwargs)

		with patch("erpnext.manufacturing.doctype.work_order.work_order.make_stock_entry", make_slow_stock_entry):
			self.assertRaises(JobTimeoutException, self.finish_work_orders,
				list(zip(work_orders, (3, 5, 4), strict=True)))

		self.assert_produced_qty(work_orders, (3, 0, 0))
		self.assertIn("1 of 3 Work Orders finished", self.messages[0])
		self.assertIn("time limit was reached before the other 2", self.messages[0])

	def test_production_plan_produced_qty(self):
		plan = frappe.get_doc({
			"doctype": "Production Plan",
			"company": "_Test Company",
			"posting_date": nowdate(),
			"po_items": [{"item_code": FG_ITEM, "bom_no": get_default_bom(FG_ITEM), "planned_qty": 10, "stock_uom": "Nos",
				"planned_start_date": now()}],
		}).insert()
		plan.submit()

		def make_plan_work_order(qty):
			wo = make_wo_order_test_record(production_item=FG_ITEM, qty=qty, stock_uom="Nos", skip_transfer=1,
				source_warehouse=WIP_WAREHOUSE, do_not_save=True)
			wo.production_plan = plan.name
			wo.production_plan_item = plan.po_items[0].name
			wo.insert()
			wo.submit()
			se = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", qty))
			se.insert()
			se.submit()
			return se

		make_plan_work_order(4)
		plan.reload()
		self.assertEqual((plan.po_items[0].produced_qty, plan.total_produced_qty, plan.status), (4, 4, "In Process"))

		se = make_plan_work_order(6)
		plan.reload()
		self.assertEqual((plan.total_produced_qty, plan.status), (10, "Completed"))

		se.cancel()
		plan.reload()
		self.assertEqual((plan.po_items[0].produced_qty, plan.status), (4, "In Process"))


def make_bom_with_operations(item, raw_materials, operations):
	bom = frappe.get_doc({
		"doctype": "BOM",
		"item": item,
		"company": "_Test Company",
		"currency": "INR",
		"quantity": 1,
		"is_default": 1,
		"with_operations": 1,
		"items": [{"item_code": item_code, "qty": 1, "rate": 10, "bom_no": bom_no} for item_code, bom_no in raw_materials],
		"operations": [{"operation": operation, "time_in_mins": 10, "optional": optional}
			for operation, optional in operations],
	})
	bom.insert()
	bom.submit()
	return bom


def make_packed_test_work_order(qty, produced_qty=0):
	wo = make_wo_order_test_record(
		production_item=FG_ITEM,
		bom_no=frappe.db.get_value("BOM", {"item": FG_ITEM, "is_active": 1, "is_default": 1}),
		qty=qty,
		stock_uom="Nos",
		wip_warehouse=WIP_WAREHOUSE,
		fg_warehouse=FG_WAREHOUSE,
	)

	if produced_qty:
		transfer_materials(wo, produced_qty)
		se = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", produced_qty))
		se.insert()
		se.submit()
		wo.reload()

	return wo


def make_subcontract_order(work_orders, qty):
	work_orders = work_orders if isinstance(work_orders, list) else [work_orders]
	frappe.db.set_value("Item", work_orders[0].production_item, "is_sub_contracted_item", 1)
	po = make_purchase_order([wo.name for wo in work_orders], supplier="_Test Supplier")
	po.company = "_Test Company"
	po.supplier_warehouse = "_Test Warehouse 2 - _TC"
	for d in po.items:
		d.qty = qty
		d.rate = 50
	po.insert()
	po.submit()
	return po


def send_to_subcontractor(po, posting_date, supplied_rows=None, unlink_rows=False):
	se = frappe.get_doc(make_rm_stock_entry(po.name))
	se.set_posting_time = 1
	se.posting_date = posting_date
	if supplied_rows:
		se.items = [d for d in se.items if d.purchase_order_item in supplied_rows]
	for d in se.items:
		d.s_warehouse = WIP_WAREHOUSE
		if unlink_rows:
			d.purchase_order_item = None
		# the raw materials are in stock on the back date
		test_stock_entry.make_stock_entry(item_code=d.item_code, target=WIP_WAREHOUSE, qty=d.qty, basic_rate=10,
			posting_date=posting_date, posting_time="00:00:00")
	se.insert()
	se.submit()


def receive_subcontracted(po, qty, posting_date):
	pr = frappe.get_doc(make_purchase_receipt(po.name))
	pr.set_posting_time = 1
	pr.posting_date = posting_date
	pr.items[0].qty = pr.items[0].received_qty = qty
	pr.insert()
	pr.submit()


def make_manufacture_entry(wo, qty, posting_date):
	se = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", qty))
	se.set_posting_time = 1
	se.posting_date = posting_date
	se.insert()
	se.submit()


def transfer_materials(wo, qty, posting_date=None):
	se = frappe.get_doc(make_stock_entry(wo.name, "Material Transfer for Manufacture", qty))
	if posting_date:
		se.set_posting_time = 1
		se.posting_date = posting_date
	for d in se.items:
		d.s_warehouse = WIP_WAREHOUSE
	se.insert()
	se.submit()


def get_scrap_item_details(bom_no):
	scrap_items = {}
	for item in frappe.db.sql("""select item_code, stock_qty from `tabBOM Scrap Item`
		where parent = %s""", bom_no, as_dict=1):
		scrap_items[item.item_code] = item.stock_qty

	return scrap_items


def allow_overproduction(fieldname, percentage):
	doc = frappe.get_doc("Manufacturing Settings")
	doc.update({
		fieldname: percentage,
	})
	doc.save()


def make_wo_order_test_record(**args):
	args = frappe._dict(args)

	wo_order = frappe.new_doc("Work Order")
	wo_order.production_item = args.production_item or args.item or args.item_code or "_Test FG Item"
	wo_order.bom_no = args.bom_no or frappe.db.get_value("BOM", {"item": wo_order.production_item,
		"is_active": 1, "is_default": 1})
	wo_order.qty = args.qty or 10
	wo_order.wip_warehouse = args.wip_warehouse or "_Test Warehouse - _TC"
	wo_order.fg_warehouse = args.fg_warehouse or "_Test Warehouse 1 - _TC"
	wo_order.scrap_warehouse = args.fg_warehouse or "_Test Scrap Warehouse - _TC"
	wo_order.company = args.company or "_Test Company"
	wo_order.stock_uom = args.stock_uom or "_Test UOM"
	wo_order.use_multi_level_bom = 0
	wo_order.skip_transfer = args.skip_transfer or 0
	wo_order.get_items_and_operations_from_bom()
	wo_order.sales_order = args.sales_order or None

	if args.source_warehouse:
		for item in wo_order.get("required_items"):
			item.source_warehouse = args.source_warehouse

	if args.planned_start_date:
		wo_order.planned_start_date = args.planned_start_date

	if not args.do_not_save:
		wo_order.insert()

		if not args.do_not_submit:
			wo_order.submit()
	return wo_order


test_records = frappe.get_test_records("Work Order")


def make_job_cards(work_order):
	"""Job Cards are created from the Work Order's Create Job Card button, for the pending qty of each operation"""
	operations = []
	for row in work_order.operations:
		pending_qty = flt(work_order.qty) - flt(row.completed_qty)
		if pending_qty > 0:
			# The button only creates Job Cards ahead for planned operations
			frappe.db.set_value("Work Order Operation", row.name, "plan_job_cards", 1)
			row.plan_job_cards = 1
			operations.append({
				"name": row.name,
				"operation": row.operation,
				"workstation": row.workstation,
				"qty": pending_qty,
				"pending_qty": pending_qty,
			})

	create_job_cards(work_order.name, operations)
