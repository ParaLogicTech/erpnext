# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.assets.doctype.asset_repair.asset_repair import get_downtime


class TestAssetRepair(IntegrationTestCase):
	def setUp(self):
		from erpnext.assets.doctype.asset.test_asset import create_asset

		frappe.db.savepoint("before_test_asset_repair")
		self.addCleanup(frappe.db.rollback, save_point="before_test_asset_repair")
		self.asset = create_asset(asset_name="_Test Repair Asset", is_existing_asset=1, submit=1)

	def make_repair(self, **kwargs):
		return frappe.get_doc({
			"doctype": "Asset Repair",
			"asset_name": self.asset.name,
			"failure_date": "2030-01-01 10:00:00",
			"description": "Broken screen",
			**kwargs,
		})

	def test_completed_repair_needs_completion_date(self):
		repair = self.make_repair(repair_status="Completed")
		self.assertRaisesRegex(frappe.ValidationError, "Please select Completion Date", repair.insert)

		repair.completion_date = "2030-01-02 14:30:00"
		repair.insert()

	def test_downtime(self):
		self.assertEqual(get_downtime("2030-01-01 10:00:00", "2030-01-02 14:30:00"), 28.5)

	def test_pending_repair_puts_asset_out_of_order(self):
		from erpnext.assets.doctype.asset.asset import update_maintenance_status

		self.make_repair(repair_status="Pending").insert()
		update_maintenance_status()
		self.assertEqual(frappe.db.get_value("Asset", self.asset.name, "status"), "Submitted")

		self.asset.db_set("maintenance_required", 1)
		update_maintenance_status()
		self.assertEqual(frappe.db.get_value("Asset", self.asset.name, "status"), "Out of Order")

		# once the repair is done, the asset is back in use
		repair = frappe.get_last_doc("Asset Repair", {"asset_name": self.asset.name})
		repair.repair_status = "Completed"
		repair.completion_date = "2030-01-02 14:30:00"
		repair.save()
		update_maintenance_status()
		self.assertEqual(frappe.db.get_value("Asset", self.asset.name, "status"), "Submitted")

	def test_disposed_asset_keeps_its_status(self):
		from erpnext.assets.doctype.asset.asset import update_maintenance_status
		from erpnext.assets.doctype.asset.depreciation import scrap_asset

		self.asset.db_set("maintenance_required", 1)
		self.make_repair(repair_status="Pending").insert()
		scrap_asset(self.asset.name)
		update_maintenance_status()
		self.assertEqual(frappe.db.get_value("Asset", self.asset.name, "status"), "Scrapped")
