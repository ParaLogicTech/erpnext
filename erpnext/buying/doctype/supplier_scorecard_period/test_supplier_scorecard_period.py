# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from erpnext.buying.doctype.supplier_scorecard.test_supplier_scorecard import SUPPLIER, make_period, make_scorecard
from erpnext.buying.doctype.supplier_scorecard_variable.supplier_scorecard_variable import VariablePathNotFound
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt

test_dependencies = ["Supplier Group", "Item", "Warehouse"]


class TestSupplierScorecardPeriod(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_supplier_scorecard_period")
		self.addCleanup(frappe.db.rollback, save_point="before_test_supplier_scorecard_period")

	def test_score_from_receipts(self):
		scorecard = make_scorecard()
		make_purchase_receipt(supplier=SUPPLIER, posting_date=add_days(today(), -40), received_qty=10, qty=8)
		# outside the period
		make_purchase_receipt(supplier=SUPPLIER, posting_date=add_days(today(), -20), received_qty=10, qty=2)

		period = make_period(scorecard, add_days(today(), -45), add_days(today(), -35), submit=False)
		variables = {d.param_name: d.value for d in period.variables}
		self.assertEqual((variables["total_received_items"], variables["total_accepted_items"]), (10, 8))
		self.assertEqual((period.criteria[0].score, period.total_score), (80, 80))

	def test_invalid_formula(self):
		scorecard = make_scorecard()
		frappe.db.set_value("Supplier Scorecard Criteria", "_Test Quality", "formula", "{total_received_items} +")
		self.assertRaises(frappe.ValidationError, make_period, scorecard, add_days(today(), -3), add_days(today(), -1))

	def test_variable_path_outside_the_variable_functions(self):
		scorecard = make_scorecard()
		# saved before paths were checked, or written straight to the database
		frappe.db.set_value("Supplier Scorecard Variable", {"param_name": "total_received_items"}, "path", "os.getcwd")
		self.assertRaises(VariablePathNotFound, make_period, scorecard, add_days(today(), -3), add_days(today(), -1))
