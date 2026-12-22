# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.buying.doctype.supplier_scorecard_standing.supplier_scorecard_standing import get_scoring_standing
from erpnext.tests.utils import get_user_without_roles


class TestSupplierScorecardStanding(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_supplier_scorecard_standing")
		self.addCleanup(frappe.db.rollback, save_point="before_test_supplier_scorecard_standing")

	def test_get_scoring_standing(self):
		if not frappe.db.exists("Supplier Scorecard Standing", "_Test Standing"):
			frappe.get_doc({
				"doctype": "Supplier Scorecard Standing",
				"standing_name": "_Test Standing",
				"min_grade": 0,
				"max_grade": 100,
			}).insert()

		self.assertEqual(get_scoring_standing("_Test Standing").max_grade, 100)

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_scoring_standing, "_Test Standing")
