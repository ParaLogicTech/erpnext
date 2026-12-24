# Copyright (c) 2024, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.doctype.item.test_item import make_item
from erpnext.vehicles.doctype.vehicle_plate_region.vehicle_plate_region import (
	clear_region_prefixes_cache,
	get_license_plate_with_prefix,
	get_region_prefixes,
)

MOTOR_BIKE_GROUP = "_Test Motor Bike Item Group"
MOTOR_BIKE_ITEM = "_Test Plate Region Motor Bike"
CAR_ITEM = "_Test Plate Region Car"


class TestVehiclePlateRegion(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Item Group", MOTOR_BIKE_GROUP):
			frappe.get_doc({
				"doctype": "Item Group",
				"item_group_name": MOTOR_BIKE_GROUP,
				"parent_item_group": "All Item Groups",
				"is_motor_bike": 1,
			}).insert()

		make_item(MOTOR_BIKE_ITEM, {"item_group": MOTOR_BIKE_GROUP})
		make_item(CAR_ITEM)

	@classmethod
	def tearDownClass(cls):
		super().tearDownClass()
		# The regions are rolled back, but their prefixes stay cached
		clear_region_prefixes_cache()

	def test_prefix_is_cleaned(self):
		region = make_plate_region(prefix=" dxb a ")
		self.assertEqual(region.prefix, "DXBA")

	def test_validate_license_plate(self):
		region = make_plate_region(prefix="DXB", validation_regex="[A-Z][0-9]{1,5}", example_plate_number="DXBA1234")

		region.validate_license_plate("DXBA1234")
		region.validate_license_plate("")
		self.assertRaises(frappe.ValidationError, region.validate_license_plate, "AUHA1234")
		self.assertRaises(frappe.ValidationError, region.validate_license_plate, "DXB1234")
		self.assertRaises(frappe.ValidationError, region.validate_license_plate, "DXBA123456")

		# Without a regex, only the prefix is checked
		region = make_plate_region(prefix="DXB")
		region.validate_license_plate("DXB1")
		self.assertRaises(frappe.ValidationError, region.validate_license_plate, "AUH1")

		region = make_plate_region(validation_regex="[0-9]{4}")
		region.validate_license_plate("1234")
		self.assertRaises(frappe.ValidationError, region.validate_license_plate, "A1234")

	def test_motor_bike_regex(self):
		region = make_plate_region(validation_regex="[0-9]{4}", ignore_regex_for_motor_bike=1)
		region.validate_license_plate("12", MOTOR_BIKE_ITEM)
		self.assertRaises(frappe.ValidationError, region.validate_license_plate, "12", CAR_ITEM)
		self.assertRaises(frappe.ValidationError, region.validate_license_plate, "12")

		region = make_plate_region(validation_regex="[0-9]{4}")
		self.assertRaises(frappe.ValidationError, region.validate_license_plate, "12", MOTOR_BIKE_ITEM)

	def test_license_plate_with_prefix(self):
		dubai = make_plate_region(prefix="DXB" + frappe.generate_hash(length=4).upper())
		abu_dhabi = make_plate_region(prefix="AUH" + frappe.generate_hash(length=4).upper())
		no_prefix = make_plate_region()

		self.assertEqual(get_license_plate_with_prefix(dubai.name, "a 1234"), dubai.prefix + "A1234")
		# Another region's prefix is replaced
		self.assertEqual(get_license_plate_with_prefix(dubai.name, abu_dhabi.prefix + "A1234"), dubai.prefix + "A1234")
		self.assertEqual(get_license_plate_with_prefix(no_prefix.name, dubai.prefix + "A1234"), "A1234")
		self.assertEqual(get_license_plate_with_prefix(None, "a 1234"), "A1234")

	def test_prefix_cache(self):
		region = make_plate_region(prefix="CACHE" + frappe.generate_hash(length=4).upper())
		self.assertIn(region.prefix, get_region_prefixes())

		old_prefix = region.prefix
		region.prefix = "NEW" + frappe.generate_hash(length=4).upper()
		region.save()
		prefixes = get_region_prefixes()
		self.assertIn(region.prefix, prefixes)
		self.assertNotIn(old_prefix, prefixes)


def make_plate_region(**kwargs):
	region = frappe.get_doc({
		"doctype": "Vehicle Plate Region",
		"vehicle_plate_region": "_Test Plate Region " + frappe.generate_hash(length=8),
	})
	region.update(kwargs)
	region.insert()
	return region
