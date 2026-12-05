# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.report.asset_depreciations_and_balances.asset_depreciations_and_balances import execute
from erpnext.tests.utils import make_restricted_user


class TestAssetDepreciationsAndBalances(FrappeTestCase):
	def setUp(self):
		from erpnext.assets.doctype.asset.test_asset import create_asset

		frappe.db.savepoint("before_test_asset_depreciations_and_balances")
		self.addCleanup(frappe.db.rollback, save_point="before_test_asset_depreciations_and_balances")

		self.asset = create_asset(asset_name="_Test Report Asset", is_existing_asset=1, submit=1)
		frappe.db.set_value("Asset", self.asset.name, "cost_center", "_Test Cost Center - _TC")

	def run_report(self, **filters):
		filters = frappe._dict({"company": "_Test Company", "from_date": "2015-01-01", "to_date": "2015-12-31",
			"group_by": "Asset", **filters})
		return {row.get("asset"): row for row in execute(filters)[1]}

	def test_assets_purchased_in_period(self):
		row = self.run_report()[self.asset.name]
		self.assertEqual(row.value_as_on_from_date, 0)
		self.assertEqual(row.value_of_new_purchase, 100000)
		self.assertEqual(row.value_as_on_to_date, 100000)

		self.assertNotIn(self.asset.name, self.run_report(from_date="2014-01-01", to_date="2014-12-31"))

	def test_cost_center_filter(self):
		self.assertIn(self.asset.name, self.run_report(cost_center="_Test Cost Center - _TC"))
		self.assertNotIn(self.asset.name, self.run_report(cost_center="Main - _TC"))

	def test_user_permissions(self):
		self.assertIn(self.asset.name, self.run_report())

		make_restricted_user(self, ["Accounts User"], "Cost Center", "Main - _TC")
		self.assertNotIn(self.asset.name, self.run_report())

	def test_grouped_by_asset_category(self):
		rows = execute(frappe._dict({"company": "_Test Company", "from_date": "2015-01-01", "to_date": "2015-12-31",
			"group_by": "Asset Category", "cost_center": "_Test Cost Center - _TC"}))[1]
		row = next(d for d in rows if d.get("asset_category") == "Computers")
		self.assertEqual(row.value_of_new_purchase, 100000)
