# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.reorder.planning import get_area_warehouses
from erpnext.stock.reorder.test_planning import (
	AREA,
	EXCLUDED_WAREHOUSE,
	OUTSIDE_WAREHOUSE,
	WAREHOUSE,
	make_reorder_setup,
)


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
		with patch("erpnext.stock.reorder.planning.enqueue_area_calculation") as enqueue:
			self.area.recalculate()
		enqueue.assert_called_once_with(AREA)

		# Read isn't enough
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertRaises(frappe.PermissionError, self.area.recalculate)
		frappe.set_user("Administrator")

		self.area.disabled = 1
		self.assertRaisesRegex(frappe.ValidationError, "is disabled", self.area.recalculate)
