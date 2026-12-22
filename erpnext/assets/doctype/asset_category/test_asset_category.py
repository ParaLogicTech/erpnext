# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase


class TestAssetCategory(IntegrationTestCase):
	def test_mandatory_fields(self):
		asset_category = frappe.new_doc("Asset Category")
		asset_category.asset_category_name = "Computers"

		self.assertRaises(frappe.MandatoryError, asset_category.insert)

		asset_category.total_number_of_depreciations = 3
		asset_category.frequency_of_depreciation = 3
		asset_category.append("accounts", {
			"company_name": "_Test Company",
			"fixed_asset_account": "_Test Fixed Asset - _TC",
			"accumulated_depreciation_account": "_Test Accumulated Depreciations - _TC",
			"depreciation_expense_account": "_Test Depreciations - _TC",
		})

		try:
			asset_category.insert()
		except frappe.DuplicateEntryError:
			pass


class TestAssetCategoryValidation(IntegrationTestCase):
	def setUp(self):
		from erpnext.assets.doctype.asset.test_asset import create_asset_data

		create_asset_data()
		frappe.db.savepoint("before_test_asset_category")
		self.addCleanup(frappe.db.rollback, save_point="before_test_asset_category")
		self.category = frappe.get_doc("Asset Category", "Computers")

	def test_finance_book_needs_depreciations(self):
		self.category.append("finance_books", {
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 0,
			"frequency_of_depreciation": 12,
		})
		self.assertRaisesRegex(frappe.MandatoryError, "Total Number of Depreciations must be greater than 0", self.category.save)

	def test_account_types(self):
		self.category.accounts[0].accumulated_depreciation_account = "_Test Fixed Asset - _TC"
		self.assertRaisesRegex(frappe.ValidationError, "Account Type of .* should be .*Accumulated Depreciation", self.category.save)

	def test_group_change_updates_assets(self):
		from erpnext.accounts.report.test_summarized_financial_statements import account_row, make_group
		from erpnext.assets.doctype.asset.test_asset import create_asset

		for group_name in ("_Test Asset Category Group", "_Test Asset Category Group 2"):
			make_group(group_name, "Balance Sheet", "Asset", [account_row("_Test Fixed Asset - _TC")])

		self.category.asset_category_group = "_Test Asset Category Group"
		self.category.save()
		asset = create_asset(asset_name="_Test Asset Category Group Asset", is_existing_asset=1)
		self.assertEqual(asset.asset_category_group, "_Test Asset Category Group")

		self.category.asset_category_group = "_Test Asset Category Group 2"
		self.category.save()
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "asset_category_group"), "_Test Asset Category Group 2")
