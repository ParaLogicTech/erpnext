# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from erpnext.accounts.report.asset_depreciations_and_balances.asset_depreciations_and_balances import execute
from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry, scrap_asset
from erpnext.assets.doctype.asset.test_asset import create_asset
from erpnext.tests.utils import make_restricted_user


class TestAssetDepreciationsAndBalances(IntegrationTestCase):
	def setUp(self):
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

	def test_asset_filter(self):
		other_asset = create_asset(asset_name="_Test Report Asset 2", is_existing_asset=1, submit=1)

		rows = self.run_report(asset=self.asset.name)
		self.assertIn(self.asset.name, rows)
		self.assertNotIn(other_asset.name, rows)

	def test_asset_disposed_on_to_date(self):
		with patch("erpnext.assets.doctype.asset.depreciation.today", return_value="2016-06-30"):
			scrap_asset(self.asset.name)

		# the scrap entry's credit to the fixed asset account isn't also counted as a value adjustment
		row = self.run_report(from_date="2016-01-01", to_date="2016-06-30")[self.asset.name]
		self.assertEqual(row.value_of_scrapped_asset, 100000)
		self.assertEqual(row.value_as_on_to_date, 0)

		row = self.run_report(from_date="2016-01-01", to_date="2016-06-29")[self.asset.name]
		self.assertEqual(row.value_as_on_to_date, 100000)

	def test_finance_book_filter(self):
		if not frappe.db.exists("Finance Book", "_Test Finance Book"):
			frappe.get_doc({"doctype": "Finance Book", "finance_book_name": "_Test Finance Book"}).insert()

		asset = self.make_depreciated_asset(finance_book="_Test Finance Book")
		other_asset = self.make_depreciated_asset()

		rows = self.run_report(from_date="2030-01-01", to_date="2030-12-31", finance_book="_Test Finance Book")
		self.assertNotIn(other_asset.name, rows)
		self.assertEqual(rows[asset.name].depreciation_amount_during_the_period, 30000)

	def test_depreciation_for_each_group_by(self):
		asset = self.make_depreciated_asset()

		period = {"from_date": "2030-01-01", "to_date": "2030-12-31"}
		row = self.run_report(**period)[asset.name]
		self.assertEqual(row.depreciation_amount_during_the_period, 30000)
		self.assertEqual(row.net_asset_value_as_on_to_date, 90000)

		def get_totals(group_by):
			rows = execute(frappe._dict({"company": "_Test Company", "group_by": group_by, **period}))[1]
			return [
				flt(sum(d.depreciation_amount_during_the_period for d in rows), 2),
				flt(sum(d.net_asset_value_as_on_to_date for d in rows), 2),
			]

		# depreciation accounts come from the Asset Category, whatever the report is grouped by
		asset_totals = get_totals("Asset")
		self.assertEqual(get_totals("Asset Category"), asset_totals)
		self.assertEqual(get_totals("Asset Category Group"), asset_totals)

	def test_depreciation_reversed_before_period(self):
		asset = self.make_depreciated_asset()
		make_depreciation_reversal(asset, "2030-02-15", 5000)

		row = self.run_report(from_date="2030-03-01", to_date="2030-12-31")[asset.name]
		self.assertEqual(row.accumulated_depreciation_as_on_from_date, 15000)
		self.assertEqual(row.depreciation_amount_during_the_period, 10000)
		self.assertEqual(row.depreciation_eliminated_via_reversal, 0)
		self.assertEqual(row.accumulated_depreciation_as_on_to_date, 25000)

		row = self.run_report(from_date="2030-01-01", to_date="2030-12-31")[asset.name]
		self.assertEqual(row.depreciation_eliminated_via_reversal, 5000)
		self.assertEqual(row.accumulated_depreciation_as_on_to_date, 25000)

		# disposal eliminates the depreciation net of the reversal
		with patch("erpnext.assets.doctype.asset.depreciation.today", return_value="2030-03-31"):
			scrap_asset(asset.name)

		row = self.run_report(from_date="2030-03-01", to_date="2030-12-31")[asset.name]
		self.assertEqual(row.depreciation_eliminated_during_the_period, 25000)
		self.assertEqual(row.accumulated_depreciation_as_on_to_date, 0)

	def test_gl_and_opening_depreciation_both_counted(self):
		# 30000 opening accumulated depreciation, then 30000 booked in GL: both parts of the depreciation
		# query give the same figures for April
		asset = self.make_depreciated_asset(opening_accumulated_depreciation=30000, number_of_depreciations_booked=3)

		row = self.run_report(from_date="2030-04-01", to_date="2030-04-15")[asset.name]
		self.assertEqual(row.accumulated_depreciation_as_on_from_date, 60000)
		self.assertEqual(row.net_asset_value_as_on_to_date, 60000)

	def make_depreciated_asset(self, opening_accumulated_depreciation=0, number_of_depreciations_booked=0, **finance_book):
		asset = frappe.get_doc({
			"doctype": "Asset",
			"asset_name": "_Test Report Depreciating Asset",
			"asset_category": "Computers",
			"item_code": "Macbook Pro",
			"company": "_Test Company",
			"purchase_date": "2030-01-01",
			"available_for_use_date": "2030-01-01",
			"calculate_depreciation": 1,
			"is_existing_asset": 1,
			"gross_purchase_amount": 120000,
			"purchase_receipt_amount": 120000,
			"opening_accumulated_depreciation": opening_accumulated_depreciation,
			"number_of_depreciations_booked": number_of_depreciations_booked,
			"location": "Test Location",
			"asset_owner": "Company",
			"finance_books": [{
				"depreciation_method": "Straight Line",
				"total_number_of_depreciations": 12,
				"frequency_of_depreciation": 1,
				"depreciation_start_date": "2030-01-31",
				"expected_value_after_useful_life": 0,
				**finance_book,
			}],
		}).insert()
		asset.submit()
		make_depreciation_entry(asset.name, "2030-03-31")

		return asset


def make_depreciation_reversal(asset, posting_date, amount):
	reference = {"reference_type": "Asset", "reference_name": asset.name, "cost_center": "_Test Cost Center - _TC"}
	frappe.get_doc({
		"doctype": "Journal Entry",
		"company": asset.company,
		"posting_date": posting_date,
		"accounts": [
			{"account": "_Test Accumulated Depreciations - _TC", "debit_in_account_currency": amount, **reference},
			{"account": "_Test Depreciations - _TC", "credit_in_account_currency": amount, **reference},
		],
	}).submit()
