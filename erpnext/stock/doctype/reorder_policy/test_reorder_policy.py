# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.doctype.item_reorder_plan.test_reorder_planning import AREA, POLICY, make_reorder_setup
from erpnext.stock.doctype.reorder_policy.reorder_policy import recalculate
from erpnext.tests.utils import make_restricted_user


class TestReorderPolicy(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_reorder_setup()

	def setUp(self):
		self.policy = frappe.get_doc("Reorder Policy", POLICY)

	def test_classes(self):
		# Sorted by min picks, highest first, so the first class an item reaches is its class
		self.assertEqual([d.movement_class for d in self.policy.classes], ["Fast", "Slow", "Dead"])
		self.assertEqual(self.policy.get_class(10).movement_class, "Fast")
		self.assertEqual(self.policy.get_class(9.9).movement_class, "Slow")
		self.assertEqual(self.policy.get_class(0).movement_class, "Dead")

		policy = frappe.copy_doc(self.policy)
		policy.classes = [d for d in policy.classes if d.min_picks]
		self.assertRaisesRegex(frappe.ValidationError, "must start at 0 picks", policy.validate)

		policy = frappe.copy_doc(self.policy)
		policy.classes[0].movement_class = "New"
		self.assertRaisesRegex(frappe.ValidationError, "assigned by the system", policy.validate)

		policy = frappe.copy_doc(self.policy)
		policy.classes[0].min_picks = 1
		self.assertRaisesRegex(frappe.ValidationError, "already starts at 1 picks", policy.validate)

		policy = frappe.copy_doc(self.policy)
		policy.classes[0].update({"min_cover_months": 3, "max_cover_months": 2})
		self.assertRaisesRegex(frappe.ValidationError, "can't be less than Min Cover", policy.validate)
		policy.classes[0].max_cover_months = 0
		policy.validate()

	def test_coverage(self):
		self.assertEqual(self.policy.get_extra_cover_months(999.99), 2)
		self.assertEqual(self.policy.get_extra_cover_months(1000), 1)

		policy = frappe.copy_doc(self.policy)
		policy.coverage = [d for d in policy.coverage if d.unit_cost_from]
		self.assertRaisesRegex(frappe.ValidationError, "must start at unit cost 0", policy.validate)

	def test_forecast_weights(self):
		policy = frappe.copy_doc(self.policy)
		policy.forecast_weights = "0.5,0.3 , 0.2"
		policy.validate()
		self.assertEqual(policy.forecast_weights, "0.5, 0.3, 0.2")

		for weights in ("", "0, 0", "0.5, -0.1", "0.5, abc", "0.5, nan", ", ".join(["0.1"] * 11)):
			policy.forecast_weights = weights
			self.assertRaises(frappe.ValidationError, policy.validate)

	def test_recalculate(self):
		with patch("erpnext.stock.doctype.item_reorder_plan.reorder_planning.enqueue_policy_calculation") as enqueue:
			recalculate(POLICY)
		enqueue.assert_called_once_with(POLICY, [AREA])

		frappe.db.set_value("Reorder Area", AREA, "disabled", 1)
		self.addCleanup(frappe.db.set_value, "Reorder Area", AREA, "disabled", 0)
		self.assertRaisesRegex(frappe.ValidationError, "No enabled Reorder Area", recalculate, POLICY)

		# Policies are set up by managers: users only read them
		make_restricted_user(self, ["Purchase User"])
		self.assertRaises(frappe.PermissionError, recalculate, POLICY)
