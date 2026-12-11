# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.doctype.item_reorder_plan.reorder_planning import get_area_warehouses
from erpnext.stock.doctype.item_reorder_plan.test_reorder_planning import (
	AREA,
	EXCLUDED_WAREHOUSE,
	OUTSIDE_WAREHOUSE,
	WAREHOUSE,
	make_reorder_setup,
)
from erpnext.stock.doctype.reorder_area.reorder_area import recalculate
from erpnext.tests.utils import make_restricted_user


class TestReorderArea(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_reorder_setup()

	def setUp(self):
		self.area = frappe.get_doc("Reorder Area", AREA)

	def test_warehouses(self):
		self.assertEqual(get_area_warehouses(self.area), [WAREHOUSE])

		area = frappe.copy_doc(self.area)
		area.receiving_warehouse = OUTSIDE_WAREHOUSE
		self.assertRaisesRegex(frappe.ValidationError, "must be the Planning Warehouse or inside it", area.validate)

		area = frappe.copy_doc(self.area)
		area.excluded_warehouses[0].warehouse = WAREHOUSE
		self.assertRaisesRegex(frappe.ValidationError, "contains the Receiving Warehouse", area.validate)

		area = frappe.copy_doc(self.area)
		area.append("excluded_warehouses", {"warehouse": EXCLUDED_WAREHOUSE})
		self.assertRaisesRegex(frappe.ValidationError, "excluded more than once", area.validate)

	def test_receiving_warehouse_branch(self):
		frappe.db.savepoint("before_test_receiving_warehouse_branch")
		self.addCleanup(frappe.db.rollback, save_point="before_test_receiving_warehouse_branch")
		for branch in ("_Test Reorder Branch", "_Test Reorder Branch 2"):
			if not frappe.db.exists("Branch", branch):
				frappe.get_doc({"doctype": "Branch", "branch": branch}).insert()

		# As on the Material Requests it receives: the area's branch, or none
		area = frappe.copy_doc(self.area)
		area.branch = "_Test Reorder Branch"
		area.validate()

		frappe.db.set_value("Warehouse", WAREHOUSE, "branch", "_Test Reorder Branch 2")
		frappe.clear_document_cache("Warehouse", WAREHOUSE)
		self.addCleanup(frappe.clear_document_cache, "Warehouse", WAREHOUSE)
		self.assertRaisesRegex(frappe.ValidationError, "does not belong to Branch", area.validate)

	def test_currency(self):
		frappe.db.set_value("Reorder Policy", self.area.reorder_policy, "currency", "USD")
		self.addCleanup(frappe.clear_document_cache, "Reorder Policy", self.area.reorder_policy)
		self.addCleanup(frappe.db.set_value, "Reorder Policy", self.area.reorder_policy, "currency", "INR")
		frappe.clear_document_cache("Reorder Policy", self.area.reorder_policy)
		self.assertRaisesRegex(frappe.ValidationError, "uses INR", self.area.validate)

	def test_item_filters(self):
		area = frappe.copy_doc(self.area)
		area.item_filters = frappe.as_json([["Item", "no_such_field", "=", 1]])
		self.assertRaisesRegex(frappe.ValidationError, "Item has no field", area.validate)

	def test_recalculate(self):
		with patch("erpnext.stock.doctype.item_reorder_plan.reorder_planning.enqueue_area_calculation") as enqueue:
			recalculate(AREA)
		enqueue.assert_called_once_with(AREA)

		frappe.db.set_value("Reorder Area", AREA, "disabled", 1)
		self.addCleanup(frappe.db.set_value, "Reorder Area", AREA, "disabled", 0)
		self.assertRaisesRegex(frappe.ValidationError, "is disabled", recalculate, AREA)

		# Areas are set up by managers: users only read them
		make_restricted_user(self, ["Stock User"])
		self.assertRaises(frappe.PermissionError, recalculate, AREA)
