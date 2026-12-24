# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_last_day, now, nowdate

import erpnext
from erpnext.assets.doctype.asset.test_asset import create_asset_data
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos


class TestAssetMovement(IntegrationTestCase):
	def setUp(self):
		create_asset_data()
		make_location()

	def test_movement(self):
		pr = make_purchase_receipt(item_code="Macbook Pro", posting_date="2020-06-06",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.available_for_use_date = "2020-06-06"
		asset.purchase_date = "2020-06-06"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"next_depreciation_date": "2020-12-31",
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": "2020-06-06",
		})

		if asset.docstatus == 0:
			asset.submit()

		# check asset movement is created
		if not frappe.db.exists("Location", "Test Location 2"):
			frappe.get_doc({
				"doctype": "Location",
				"location_name": "Test Location 2",
			}).insert()

		movement1 = create_asset_movement(purpose="Transfer", company=asset.company,
			assets=[{"asset": asset.name, "source_location": "Test Location", "target_location": "Test Location 2"}],
			reference_doctype="Purchase Receipt", reference_name=pr.name)
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "location"), "Test Location 2")

		create_asset_movement(purpose="Transfer", company=asset.company,
			assets=[{"asset": asset.name, "source_location": "Test Location 2", "target_location": "Test Location"}],
			reference_doctype="Purchase Receipt", reference_name=pr.name)
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "location"), "Test Location")

		movement1.cancel()
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "location"), "Test Location")

		employee = make_employee("testassetmovemp@example.com", company="_Test Company")
		create_asset_movement(purpose="Issue", company=asset.company,
			assets=[{"asset": asset.name, "source_location": "Test Location", "to_employee": employee}],
			reference_doctype="Purchase Receipt", reference_name=pr.name)

		# after issuing asset should belong to an employee not at a location
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "location"), None)
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "custodian"), employee)

	def test_make_asset_movement_sets_purpose(self):
		from erpnext.assets.doctype.asset.asset import make_asset_movement

		pr = make_purchase_receipt(item_code="Macbook Pro", qty=1, rate=100000.0, location="Test Location")
		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")

		movement = make_asset_movement([{"name": asset_name}], purpose="Transfer")

		self.assertEqual(movement.purpose, "Transfer")
		self.assertEqual(movement.assets[0].asset, asset_name)

	def test_last_movement_cancellation(self):
		pr = make_purchase_receipt(item_code="Macbook Pro", posting_date="2020-06-06",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.available_for_use_date = "2020-06-06"
		asset.purchase_date = "2020-06-06"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"next_depreciation_date": "2020-12-31",
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": "2020-06-06",
		})
		if asset.docstatus == 0:
			asset.submit()

		if not frappe.db.exists("Location", "Test Location 2"):
			frappe.get_doc({
				"doctype": "Location",
				"location_name": "Test Location 2",
			}).insert()

		movement = frappe.get_doc({"doctype": "Asset Movement", "reference_name": pr.name})
		self.assertRaises(frappe.ValidationError, movement.cancel)

		movement1 = create_asset_movement(purpose="Transfer", company=asset.company,
			assets=[{"asset": asset.name, "source_location": "Test Location", "target_location": "Test Location 2"}],
			reference_doctype="Purchase Receipt", reference_name=pr.name)
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "location"), "Test Location 2")

		movement1.cancel()
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "location"), "Test Location")


class TestAssetMovementValidation(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		create_asset_data()
		make_location()
		cls.employee = make_employee("testassetmovevalidation@example.com", company="_Test Company")
		cls.other_employee = make_employee("testassetmovevalidation1@example.com", company="_Test Company 1")

	def setUp(self):
		from erpnext.assets.doctype.asset.test_asset import create_asset

		frappe.db.savepoint("before_test_asset_movement_validation")
		self.addCleanup(frappe.db.rollback, save_point="before_test_asset_movement_validation")
		self.asset = create_asset(asset_name="_Test Movement Validation Asset", is_existing_asset=1, submit=1)

	def assertMovementFails(self, purpose, message, **row):
		movement = frappe.get_doc({
			"doctype": "Asset Movement",
			"company": "_Test Company",
			"purpose": purpose,
			"transaction_date": now(),
			"assets": [{"asset": self.asset.name, **row}],
		})
		self.assertRaisesRegex(frappe.ValidationError, message, movement.insert)

	def test_transfer(self):
		self.assertMovementFails("Transfer", "Transferring cannot be done to an Employee", target_location="Pune", to_employee=self.employee)
		self.assertMovementFails("Transfer", "Target Location is required while transferring", source_location="Test Location")
		self.assertMovementFails("Transfer", "Source and Target Location cannot be same", target_location="Test Location")
		self.assertMovementFails("Transfer", "does not belongs to the location Pune", source_location="Pune", target_location="Mumbai")

		frappe.db.set_value("Asset", self.asset.name, "status", "Scrapped")
		self.assertMovementFails("Transfer", "Scrapped asset cannot be transferred", target_location="Pune")

	def test_issue(self):
		self.assertMovementFails("Issue", "Issuing cannot be done to a location", target_location="Pune", to_employee=self.employee)
		self.assertMovementFails("Issue", "Employee is required while issuing", source_location="Test Location")
		self.assertMovementFails("Issue", "does not belongs to the company _Test Company", to_employee=self.other_employee)

	def test_receipt(self):
		self.assertMovementFails("Receipt", "Either location or employee must be required")
		self.assertMovementFails("Receipt", "From employee is required", source_location="Test Location", target_location="Pune")
		self.assertMovementFails(
			"Receipt", "Target Location is required while receiving",
			source_location="Test Location", from_employee=self.employee,
		)
		self.assertMovementFails(
			"Receipt", "cannot be received at a location and given to employee",
			source_location="Test Location", from_employee=self.employee, target_location="Pune", to_employee=self.employee,
		)
		# the asset isn't with this employee
		self.assertMovementFails(
			"Receipt", "does not belongs to the custodian",
			source_location="Test Location", from_employee=self.employee, target_location="Pune",
		)

	def test_other_company(self):
		frappe.db.set_value("Asset", self.asset.name, "company", "_Test Company 1")
		self.assertMovementFails("Transfer", "does not belong to company _Test Company", target_location="Pune")


def create_asset_movement(**args):
	args = frappe._dict(args)

	if not args.transaction_date:
		args.transaction_date = now()

	movement = frappe.new_doc("Asset Movement")
	movement.update({
		"assets": args.assets,
		"transaction_date": args.transaction_date,
		"company": args.company,
		"purpose": args.purpose or "Receipt",
		"reference_doctype": args.reference_doctype,
		"reference_name": args.reference_name,
	})

	movement.insert()
	movement.submit()

	return movement


def make_location():
	for location in ["Pune", "Mumbai", "Nagpur"]:
		if not frappe.db.exists("Location", location):
			frappe.get_doc({
				"doctype": "Location",
				"location_name": location,
			}).insert(ignore_permissions=True)
