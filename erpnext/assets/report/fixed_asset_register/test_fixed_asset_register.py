import frappe
from frappe.tests import IntegrationTestCase

from erpnext.assets.report.fixed_asset_register.fixed_asset_register import execute


class TestFixedAssetRegister(IntegrationTestCase):
	def setUp(self):
		from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry, scrap_asset
		from erpnext.assets.doctype.asset.test_asset import create_asset_data, set_depreciation_settings_in_company

		set_depreciation_settings_in_company()
		create_asset_data()
		frappe.db.savepoint("before_test_fixed_asset_register")
		self.addCleanup(frappe.db.rollback, save_point="before_test_fixed_asset_register")

		self.asset = self.make_asset("_Test Register Asset")
		make_depreciation_entry(self.asset, "2030-03-31")
		self.scrapped_asset = self.make_asset("_Test Register Scrapped Asset")
		scrap_asset(self.scrapped_asset)

	def make_asset(self, asset_name):
		asset = frappe.get_doc({
			"doctype": "Asset",
			"asset_name": asset_name,
			"asset_category": "Computers",
			"item_code": "Macbook Pro",
			"company": "_Test Company",
			"purchase_date": "2030-01-01",
			"available_for_use_date": "2030-01-01",
			"calculate_depreciation": 1,
			"is_existing_asset": 1,
			"gross_purchase_amount": 120000,
			"purchase_receipt_amount": 120000,
			"location": "Test Location",
			"asset_owner": "Company",
			"finance_books": [{
				"depreciation_method": "Straight Line",
				"total_number_of_depreciations": 12,
				"frequency_of_depreciation": 1,
				"depreciation_start_date": "2030-01-31",
			}],
		}).insert()
		asset.submit()
		return asset.name

	def get_rows(self, **filters):
		filters = {"company": "_Test Company", "status": "In Location", **filters}
		return {row["asset_id"]: row for row in execute(filters)[1] if row["asset_id"] in (self.asset, self.scrapped_asset)}

	def test_assets_in_location_by_default(self):
		self.assertEqual(list(self.get_rows(status=None, purchase_date="2030-12-31")), [self.asset])

	def test_assets_in_location(self):
		rows = self.get_rows(purchase_date="2030-12-31")
		self.assertEqual(list(rows), [self.asset])
		self.assertEqual(rows[self.asset]["depreciated_amount"], 30000)
		self.assertEqual(rows[self.asset]["asset_value"], 90000)

	def test_fully_depreciated_asset_is_listed(self):
		from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry

		make_depreciation_entry(self.asset, "2030-12-31")
		rows = self.get_rows(purchase_date="2030-12-31")
		self.assertEqual(rows[self.asset]["asset_value"], 0)
		self.assertEqual(rows[self.asset]["status"], "Fully Depreciated")

	def test_depreciation_up_to_date(self):
		rows = self.get_rows(purchase_date="2030-02-28")
		self.assertEqual(rows[self.asset]["depreciated_amount"], 20000)
		self.assertEqual(rows[self.asset]["asset_value"], 100000)

		# assets bought after the date are left out
		self.assertEqual(self.get_rows(purchase_date="2029-12-31"), {})

	def test_disposed_assets(self):
		rows = self.get_rows(status="Disposed", purchase_date="2030-12-31")
		self.assertEqual(list(rows), [self.scrapped_asset])
		self.assertEqual(rows[self.scrapped_asset]["status"], "Scrapped")
