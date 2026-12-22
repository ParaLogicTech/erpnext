# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.report.lc_costing.lc_costing import execute
from erpnext.tests.utils import insert_record, make_restricted_user


class TestLCCosting(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_lc_costing")
		self.addCleanup(frappe.db.rollback, save_point="before_test_lc_costing")

	def test_user_permissions(self):
		make_landed_cost_voucher("_Test Company")
		other = make_landed_cost_voucher("_Test Company 1")
		self.assertEqual(len(get_vouchers()), 2)

		make_restricted_user(self, ["Stock Manager"], "Company", "_Test Company 1")
		self.assertEqual(get_vouchers(), [other])

	def test_valuation_permission(self):
		voucher = make_landed_cost_voucher("_Test Company")
		frappe.db.set_single_value("Stock Settings", "restrict_stock_valuation_to_role", "Accounts Manager")

		# Landed costs are valuation: only the role Stock Settings names may run the report
		make_restricted_user(self, ["Stock Manager"])
		self.assertRaises(frappe.PermissionError, get_vouchers)

		make_restricted_user(self, ["Stock Manager", "Accounts Manager"])
		self.assertIn(voucher, get_vouchers())


def make_landed_cost_voucher(company):
	voucher = insert_record("Landed Cost Voucher", company=company, posting_date="2045-06-15", docstatus=1)
	insert_record(
		"Landed Cost Item",
		parent=voucher,
		parenttype="Landed Cost Voucher",
		parentfield="items",
		item_code="_Test Item",
		qty=1,
		rate=100,
		amount=100,
		applicable_charges=10,
		docstatus=1,
	)
	return voucher


def get_vouchers():
	data = execute({"from_date": "2045-06-01", "to_date": "2045-06-30"})[1]
	return [d.name for d in data]
