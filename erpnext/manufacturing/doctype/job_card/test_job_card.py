# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, random_string

from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.manufacturing.doctype.job_card.job_card import (
	OperationMismatchError,
	get_job_details,
	get_operation_details,
	get_operations,
	get_work_order_details,
	make_material_request,
)
from erpnext.manufacturing.doctype.work_order.test_work_order import (
	make_job_cards,
	make_subcontract_order,
	make_wo_order_test_record,
)
from erpnext.manufacturing.doctype.work_order.work_order import create_job_cards, make_job_card
from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry as make_wo_stock_entry
from erpnext.manufacturing.doctype.workstation.test_workstation import make_workstation
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

FG_ITEM = "_Test Job Card Finished Item"
RM_ITEM = "_Test Job Card Raw Material"
WORKSTATION = "_Test Job Card Workstation"
OPERATION = "_Test Job Card Operation 1"
OPERATION_2 = "_Test Job Card Operation 2"
CONSUMPTION_OPERATION = "_Test Job Card Consumption Operation"
SOURCE_WAREHOUSE = "_Test Warehouse - _TC"
COMPANY = "_Test Company"


class TestJobCard(FrappeTestCase):
	def test_job_card(self):
		data = frappe.get_cached_value("BOM",
			{"docstatus": 1, "with_operations": 1, "company": "_Test Company"}, ["name", "item"])

		if data:
			bom, bom_item = data

			work_order = make_wo_order_test_record(item=bom_item, qty=1, bom_no=bom)
			make_job_cards(work_order)

			job_cards = frappe.get_all("Job Card",
				filters={"work_order": work_order.name}, fields=["operation_id", "name"])

			if job_cards:
				job_card = job_cards[0]
				frappe.db.set_value("Job Card", job_card.name, "operation_row_number", job_card.operation_id)

				doc = frappe.get_doc("Job Card", job_card.name)
				doc.operation_id = "Test Data"
				self.assertRaises(OperationMismatchError, doc.save)

	def test_job_card_with_different_work_station(self):
		data = frappe.get_cached_value("BOM",
			{"docstatus": 1, "with_operations": 1, "company": "_Test Company"}, ["name", "item"])

		if data:
			bom, bom_item = data

			# Without transferring materials first, so it's not stopped by the transferred qty check
			work_order = make_wo_order_test_record(item=bom_item, qty=1, bom_no=bom, skip_transfer=1)
			make_job_cards(work_order)

			job_card = frappe.get_all("Job Card",
				filters={"work_order": work_order.name},
				fields=["operation_id", "workstation", "name", "for_quantity"])[0]

			if job_card:
				workstation = frappe.db.get_value("Workstation",
					{"name": ("not in", [job_card.workstation])}, "name")

				if not workstation or job_card.workstation == workstation:
					workstation = make_workstation(workstation_name=random_string(5)).name

				doc = frappe.get_doc("Job Card", job_card.name)
				doc.workstation = workstation
				doc.append("time_logs", {
					"from_time": "2009-01-01 12:06:25",
					"to_time": "2009-01-01 12:37:25",
					"time_in_mins": "31.00002",
					"completed_qty": job_card.for_quantity,
				})
				doc.submit()

				completed_qty = frappe.db.get_value("Work Order Operation", job_card.operation_id, "completed_qty")
				self.assertEqual(completed_qty, job_card.for_quantity)

				doc.cancel()


class TestJobCardFlow(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(FG_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		make_item(RM_ITEM, {"is_stock_item": 1, "stock_uom": "Nos", "valuation_rate": 10})
		make_workstation(workstation_name=WORKSTATION)
		for operation, consumption in ((OPERATION, 0), (OPERATION_2, 0), (CONSUMPTION_OPERATION, 1)):
			if not frappe.db.exists("Operation", operation):
				frappe.get_doc({"doctype": "Operation", "name": operation, "workstation": WORKSTATION,
					"material_consumption_required": consumption}).insert()
			frappe.db.set_value("Operation", operation, {"plan_job_cards": 1, "track_time": 1, "auto_submit_job_card": 0})

		# creating the employee's user commits, so not inside a test's savepoint
		cls.employee = make_employee("test_job_card_flow@example.com", company=COMPANY)
		cls.bom = make_operations_bom([OPERATION, OPERATION_2])
		cls.consumption_bom = make_operations_bom([CONSUMPTION_OPERATION], is_default=0)

	def setUp(self):
		frappe.db.savepoint("before_test_job_card_flow")
		self.addCleanup(frappe.clear_document_cache, "Manufacturing Settings", "Manufacturing Settings")
		self.addCleanup(frappe.db.rollback, save_point="before_test_job_card_flow")

		make_stock_entry(item_code=RM_ITEM, target=SOURCE_WAREHOUSE, qty=100, basic_rate=10)

	def assert_fails(self, regex, method, *args, **kwargs):
		frappe.db.savepoint("before_job_card_error")
		self.assertRaisesRegex(frappe.ValidationError, regex, method, *args, **kwargs)
		frappe.db.rollback(save_point="before_job_card_error")

	def test_operation_status_and_dates(self):
		wo = make_flow_work_order(10, skip_transfer=1)

		submit_job_card(wo, OPERATION, 4, start="2026-01-05 10:00:00")
		wo.reload()
		self.assertEqual((wo.operations[0].completed_qty, wo.operations[0].status), (4, "Work in Progress"))
		self.assertFalse(wo.operations[0].actual_end_time)
		self.assertEqual(wo.operations[1].status, "Pending")
		self.assertEqual(str(wo.actual_start_date), "2026-01-05")
		self.assertFalse(wo.actual_end_date)

		submit_job_card(wo, OPERATION, 5, process_loss_qty=1, start="2026-01-06 10:00:00")
		wo.reload()
		op = wo.operations[0]
		self.assertEqual((op.completed_qty, op.process_loss_qty, op.status), (9, 1, "Completed"))
		self.assertEqual(op.actual_operation_time, 60)
		self.assertEqual(str(op.actual_end_time), "2026-01-06 10:30:00")
		self.assertEqual(wo.operations[1].previous_loss_qty, 1)

		# the first operation's loss is taken off what the next one can complete
		self.assert_fails("cannot be greater than maximum quantity", submit_job_card, wo, OPERATION_2, 10)
		job_card = submit_job_card(wo, OPERATION_2, 9, start="2026-01-07 10:00:00")
		wo.reload()
		self.assertEqual(wo.operations[1].status, "Completed")
		self.assertEqual(str(wo.actual_end_date), "2026-01-07")

		job_card.cancel()
		wo.reload()
		self.assertEqual(wo.operations[1].status, "Pending")
		self.assertFalse(wo.actual_end_date)

		submit_job_card(wo, OPERATION_2, 5, start="2026-01-08 10:00:00")
		self.assert_fails("Operation Completed Qty", make_manufacture_entry, wo, 6)
		make_manufacture_entry(wo, 5)

	def test_completed_qty_against_transferred_qty(self):
		wo = make_flow_work_order(10)
		transfer_materials(wo, 6)

		self.assert_fails("cannot be more than the Material Transferred for Manufacturing",
			submit_job_card, wo, OPERATION, 7)
		submit_job_card(wo, OPERATION, 5, process_loss_qty=1)
		self.assert_fails("Material Transferred less Previous Operations Loss", submit_job_card, wo, OPERATION_2, 6)
		submit_job_card(wo, OPERATION_2, 5)

	def test_job_card_validations(self):
		wo = make_flow_work_order(10, skip_transfer=1)

		self.assert_fails("Qty to Produce must be greater than 0", make_job_card(wo.name, OPERATION, WORKSTATION, 0).insert)

		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 2)
		job_card.process_loss_qty = -1
		self.assert_fails("cannot be negative", job_card.insert)
		job_card.process_loss_qty = 3
		self.assert_fails("cannot be greater than Qty to Produce", job_card.insert)
		job_card.process_loss_qty = 0

		job_card.append("time_logs", {"from_time": "2026-01-05 11:00:00", "to_time": "2026-01-05 10:00:00"})
		self.assert_fails("From time must be less than to time", job_card.insert)

		# a fresh document, as the failed inserts took a name from the rolled back series
		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 2)
		job_card.insert()
		self.assert_fails("Time logs are required", job_card.submit)

		job_card.reload()
		add_time_log(job_card, "2026-01-05 10:00:00", 1)
		self.assert_fails("must be equal to", job_card.submit)

		# one employee can't log overlapping times on two Job Cards
		job_card.reload()
		job_card.employee = self.employee
		add_time_log(job_card, "2026-01-05 10:00:00", 2)
		job_card.save()
		other = make_job_card(wo.name, OPERATION, WORKSTATION, 2)
		other.employee = self.employee
		add_time_log(other, "2026-01-05 10:15:00", 2)
		self.assert_fails("is overlapping with", other.insert)

		job_card.operation_row_number = wo.operations[1].name
		self.assertRaises(OperationMismatchError, job_card.save)

	def test_operation_settings(self):
		self.set_operation_settings(OPERATION, plan_job_cards=0, track_time=0, auto_submit_job_card=1)
		wo = make_flow_work_order(10, skip_transfer=1)
		self.assertEqual([(d.plan_job_cards, d.track_time, d.auto_submit_job_card) for d in wo.operations[:2]],
			[(0, 0, 1), (1, 1, 0)])

		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 3, process_loss_qty=1)
		self.assertEqual(job_card.docstatus, 1)
		self.assertEqual(job_card.total_completed_qty, 3)
		self.assertFalse(job_card.time_logs)
		self.assertTrue(job_card.actual_start_dt)
		self.assertEqual(frappe.db.get_value("Work Order Operation", wo.operations[0].name, "completed_qty"), 3)

		job_card = make_job_card(wo.name, OPERATION_2, WORKSTATION, 3)
		self.assertEqual(job_card.docstatus, 0)
		self.assertEqual((job_card.is_planned, job_card.track_time), (1, 1))
		job_card.insert()
		self.assert_fails("Time logs are required", job_card.submit)

		self.assert_fails("isn't planned", create_job_cards, wo.name, [
			{"operation": OPERATION, "name": wo.operations[0].name, "qty": 1, "pending_qty": 7},
		])

		# A running Work Order keeps the settings it was submitted with
		self.set_operation_settings(OPERATION_2, plan_job_cards=0, track_time=0, auto_submit_job_card=1)
		job_card = make_job_card(wo.name, OPERATION_2, WORKSTATION, 2)
		self.assertEqual(job_card.docstatus, 0)
		self.assertEqual((job_card.is_planned, job_card.track_time), (1, 1))

	def test_start_job_card(self):
		wo = make_flow_work_order(10, skip_transfer=1)
		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 2)
		job_card.insert()

		with patch("erpnext.manufacturing.doctype.job_card.job_card.get_employee_from_user", return_value=self.employee):
			job_card.start_job_card()

		job_card.reload()
		self.assertEqual(len(job_card.time_logs), 1)
		self.assertTrue(job_card.time_logs[0].from_time)
		self.assertFalse(job_card.time_logs[0].to_time)
		self.assertEqual(job_card.employee, self.employee)
		self.assertEqual(job_card.status, "In Progress")
		self.assert_fails("already been started", job_card.start_job_card)

		self.set_operation_settings(OPERATION, plan_job_cards=0, track_time=0, auto_submit_job_card=0)
		wo = make_flow_work_order(10, skip_transfer=1)
		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 2)
		job_card.insert()
		self.assert_fails("Time tracking is off", job_card.start_job_card)

	def test_pause_job_card(self):
		wo = make_flow_work_order(10, skip_transfer=1)
		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 5)
		job_card.insert()

		self.assert_fails("is not running", job_card.pause_job_card, 1)
		job_card.start_job_card()
		self.assert_fails("cannot be negative", job_card.pause_job_card, -1)

		job_card.reload()
		job_card.pause_job_card(3)
		job_card.reload()
		self.assertEqual(job_card.status, "On Hold")
		self.assertTrue(job_card.time_logs[0].to_time)
		self.assertEqual(job_card.time_logs[0].completed_qty, 3)
		self.assertEqual(job_card.total_completed_qty, 3)
		self.assert_fails("is not running", job_card.pause_job_card, 1)

	def test_resume_job_card(self):
		wo = make_flow_work_order(10, skip_transfer=1)
		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 5)
		job_card.insert()

		job_card.start_job_card()
		self.assert_fails("is already running", job_card.resume_job_card)

		job_card.reload()
		job_card.pause_job_card(2)
		job_card.reload()
		job_card.resume_job_card()
		job_card.reload()
		self.assertEqual(job_card.status, "In Progress")
		self.assertEqual(len(job_card.time_logs), 2)
		self.assertFalse(job_card.time_logs[1].to_time)

		job_card.pause_job_card(1)
		job_card.reload()
		self.assertEqual(job_card.total_completed_qty, 3)

	def test_finish_job_card(self):
		wo = make_flow_work_order(10, skip_transfer=1)
		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 5)
		job_card.insert()
		self.assert_fails("has not been started", job_card.finish_job_card, 5)

		job_card.start_job_card()
		job_card.reload()
		self.assert_fails("must be equal to", job_card.finish_job_card, 7)

		job_card.reload()
		job_card.finish_job_card(4, process_loss_qty=1)
		job_card.reload()
		self.assertEqual((job_card.docstatus, job_card.status), (1, "Completed"))
		self.assertTrue(job_card.time_logs[0].to_time)
		self.assertEqual((job_card.total_completed_qty, job_card.process_loss_qty), (4, 1))
		self.assertEqual(frappe.db.get_value("Work Order Operation", wo.operations[0].name, "completed_qty"), 4)

		# Finished short from a pause: the Job Card shrinks to what was made
		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 5)
		job_card.insert()
		job_card.start_job_card()
		job_card.reload()
		job_card.pause_job_card(2)
		job_card.reload()
		job_card.finish_job_card(1)
		job_card.reload()
		self.assertEqual((job_card.docstatus, job_card.status), (1, "Completed"))
		self.assertEqual((job_card.for_quantity, job_card.total_completed_qty), (3, 3))
		self.assertEqual(frappe.db.get_value("Work Order Operation", wo.operations[0].name, "completed_qty"), 7)

	def set_operation_settings(self, operation, **settings):
		frappe.db.set_value("Operation", operation, settings)
		self.addCleanup(frappe.clear_document_cache, "Operation", operation)

	def test_employee_runs_one_job_card_at_a_time(self):
		wo = make_flow_work_order(10, skip_transfer=1)
		first = make_job_card(wo.name, OPERATION, WORKSTATION, 2)
		first.employee = self.employee
		first.insert()
		second = make_job_card(wo.name, OPERATION, WORKSTATION, 2)
		second.employee = self.employee
		second.insert()

		first.start_job_card()
		self.assert_fails("is already working on Job Card", second.start_job_card)

		first.reload()
		first.pause_job_card(1)
		second.reload()
		second.start_job_card()
		first.reload()
		self.assert_fails("is already working on Job Card", first.resume_job_card)

		second.reload()
		second.finish_job_card(2)
		first.reload()
		first.resume_job_card()
		first.reload()
		self.assertEqual(first.status, "In Progress")

	def test_submit_started_job_card(self):
		wo = make_flow_work_order(10, skip_transfer=1)
		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 3)
		job_card.insert()
		job_card.start_job_card()
		job_card.reload()
		job_card.pause_job_card(3)
		job_card.reload()
		job_card.resume_job_card()
		job_card.reload()
		self.assert_fails("is still running", job_card.submit)

		job_card.reload()
		job_card.time_logs[-1].to_time = add_to_date(job_card.time_logs[-1].from_time, minutes=1)
		job_card.status = "On Hold"
		job_card.submit()
		self.assertEqual(job_card.status, "Completed")

	def test_resume_with_closed_time_logs(self):
		# An amended Job Card keeps its time logs, none of them open
		wo = make_flow_work_order(10, skip_transfer=1)
		job_card = make_job_card(wo.name, OPERATION, WORKSTATION, 3)
		add_time_log(job_card, "2026-01-01 10:00:00", 1)
		job_card.insert()
		self.assert_fails("already been started", job_card.start_job_card)
		self.assert_fails("is not running", job_card.pause_job_card, 1)

		job_card.reload()
		job_card.resume_job_card()
		job_card.reload()
		self.assertEqual(len(job_card.time_logs), 2)
		self.assertFalse(job_card.time_logs[1].to_time)

	def test_finish_short_scales_required_qty(self):
		wo = make_flow_work_order(10, bom_no=self.consumption_bom, skip_transfer=1, allow_material_consumption=1)
		make_stock_entry(item_code=RM_ITEM, target=wo.wip_warehouse, qty=10, basic_rate=10)
		job_card = make_job_card(wo.name, CONSUMPTION_OPERATION, WORKSTATION, 4)
		job_card.insert()
		self.assertEqual([d.required_qty for d in job_card.items], [4])

		job_card.start_job_card()
		job_card.reload()
		job_card.pause_job_card(1)
		job_card.reload()
		job_card.finish_job_card(1)
		job_card.reload()
		self.assertEqual((job_card.for_quantity, [d.required_qty for d in job_card.items]), (2, [2]))

	def test_material_consumption(self):
		wo = make_flow_work_order(10, bom_no=self.consumption_bom, skip_transfer=1, allow_material_consumption=1)
		make_stock_entry(item_code=RM_ITEM, target=wo.wip_warehouse, qty=10, basic_rate=10)

		job_card = submit_job_card(wo, CONSUMPTION_OPERATION, 4)
		self.assertTrue(job_card.material_consumption_required)
		consumption = frappe.get_all("Stock Entry", {"job_card": job_card.name, "docstatus": 1},
			["purpose", "fg_completed_qty"])
		self.assertEqual(consumption, [{"purpose": "Material Consumption for Manufacture", "fg_completed_qty": 4}])

		mr = make_material_request(job_card.name)
		self.assertEqual((mr.material_request_type, mr.job_card), ("Material Transfer", job_card.name))
		self.assertEqual([(d.item_code, d.qty, d.warehouse) for d in mr.items], [(RM_ITEM, 4, wo.wip_warehouse)])

		job_card.cancel()
		self.assertFalse(frappe.db.exists("Stock Entry", {"job_card": job_card.name, "docstatus": 1}))

	def test_required_items_after_partial_subcontracting(self):
		wo = make_flow_work_order(10, bom_no=self.consumption_bom, skip_transfer=1, allow_material_consumption=1)
		make_subcontract_order(wo, 6)

		# 4 made in house: 1 raw material each
		job_card = make_job_card(wo.name, CONSUMPTION_OPERATION, WORKSTATION, 2)
		self.assertEqual([(d.item_code, d.required_qty) for d in job_card.items], [(RM_ITEM, 2)])

	def test_queries(self):
		wo = make_flow_work_order(10, skip_transfer=1)
		job_card = submit_job_card(wo, OPERATION, 4, start="2026-01-05 10:00:00")

		self.assertEqual(list(get_operations("Work Order Operation", "", "operation", 0, 20, {"work_order": wo.name})),
			[(OPERATION,), (OPERATION_2,)])
		self.assertEqual(list(get_operations("Work Order Operation", "2", "operation", 0, 20, {"work_order": wo.name})),
			[(OPERATION_2,)])
		self.assertEqual(get_operations("Work Order Operation", "", "operation", 0, 20, {}), [])
		self.assertEqual([d.name for d in get_operation_details(wo.name, OPERATION_2)], [wo.operations[1].name])

		events = get_job_details("2026-01-01", "2026-01-31", [["Job Card", "work_order", "=", wo.name]])
		self.assertEqual([(e["name"], str(e["from_time"]), e["color"]) for e in events],
			[(job_card.name, "2026-01-05 10:00:00", "#cdf5a6")])

		self.assertRaisesRegex(frappe.ValidationError, "does not exist", get_work_order_details, "_Test Missing WO")


def make_operations_bom(operations, is_default=1):
	bom = frappe.db.get_value("BOM", {"item": FG_ITEM, "docstatus": 1, "is_active": 1,
		"with_operations": 1, "is_default": is_default})
	if bom and [d.operation for d in frappe.get_doc("BOM", bom).operations] == operations:
		return bom

	bom = frappe.get_doc({
		"doctype": "BOM",
		"item": FG_ITEM,
		"company": COMPANY,
		"currency": "INR",
		"quantity": 1,
		"is_default": is_default,
		"with_operations": 1,
		"operations": [{"operation": d, "workstation": WORKSTATION, "time_in_mins": 30} for d in operations],
		"items": [{"item_code": RM_ITEM, "qty": 1, "operation": operations[0]}],
	})
	bom.insert()
	bom.submit()
	return bom.name


def make_flow_work_order(qty, do_not_submit=False, **fields):
	wo = make_wo_order_test_record(production_item=FG_ITEM, bom_no=fields.pop("bom_no", None)
		or frappe.db.get_value("BOM", {"item": FG_ITEM, "is_default": 1, "docstatus": 1}),
		qty=qty, stock_uom="Nos", source_warehouse=SOURCE_WAREHOUSE, do_not_save=True)
	wo.update(fields)
	wo.insert()
	if not do_not_submit:
		wo.submit()
	return wo


def add_time_log(job_card, start, completed_qty):
	job_card.append("time_logs", {
		"from_time": start,
		"to_time": add_to_date(start, minutes=30),
		"completed_qty": completed_qty,
	})


def submit_job_card(wo, operation, qty, process_loss_qty=0, start="2026-01-05 10:00:00"):
	job_card = make_job_card(wo.name, operation, WORKSTATION, qty, process_loss_qty=process_loss_qty)
	add_time_log(job_card, start, qty)
	job_card.insert()
	job_card.submit()
	return job_card


def transfer_materials(wo, qty):
	se = frappe.get_doc(make_wo_stock_entry(wo.name, "Material Transfer for Manufacture", qty))
	for d in se.items:
		d.s_warehouse = SOURCE_WAREHOUSE
	se.insert()
	se.submit()


def make_manufacture_entry(wo, qty):
	se = frappe.get_doc(make_wo_stock_entry(wo.name, "Manufacture", qty))
	se.insert()
	se.submit()
	return se
