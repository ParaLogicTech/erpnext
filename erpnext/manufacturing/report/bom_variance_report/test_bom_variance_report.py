# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.manufacturing.report.bom_variance_report.bom_variance_report import execute

test_dependencies = ["BOM", "Warehouse"]


class TestBOMVarianceReport(IntegrationTestCase):
	def setUp(self):
		from erpnext.manufacturing.doctype.work_order.test_work_order import make_wo_order_test_record

		frappe.db.savepoint("before_test_bom_variance_report")
		self.addCleanup(frappe.db.rollback, save_point="before_test_bom_variance_report")

		self.overproduced = make_wo_order_test_record(qty=10)
		# The report lists Work Orders that produced more than planned
		frappe.db.set_value("Work Order", self.overproduced.name, "completed_qty", 12)
		self.on_plan = make_wo_order_test_record(qty=10)
		frappe.db.set_value("Work Order", self.on_plan.name, "completed_qty", 10)

	def test_overproduced_work_orders_of_bom(self):
		data = execute({"bom_no": self.overproduced.bom_no})[1]
		work_orders = [d.work_order for d in data if d.get("work_order")]
		self.assertIn(self.overproduced.name, work_orders)
		self.assertNotIn(self.on_plan.name, work_orders)

	def test_work_order_with_its_items(self):
		data = execute({"bom_no": self.overproduced.bom_no, "work_order": self.overproduced.name})[1]
		self.assertEqual(data[0].work_order, self.overproduced.name)
		self.assertEqual(data[0].qty, 10)
		self.assertEqual(sorted(d.raw_material_code for d in data[1:]),
			sorted(d.item_code for d in self.overproduced.required_items))
