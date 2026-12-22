# Copyright (c) 2024, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from crm.crm.doctype.sales_person.test_sales_person import make_sales_person
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate

from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import make_item, make_item_variant
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.vehicles.doctype.vehicle.vehicle import (
	get_vehicle_image,
	get_vehicle_make_model,
	validate_duplicate_vehicle,
	warn_vehicle_reserved,
	warn_vehicle_reserved_by_sales_person,
)
from erpnext.vehicles.doctype.vehicle_plate_region.test_vehicle_plate_region import make_plate_region
from erpnext.vehicles.utils import format_vehicle_fields, format_vehicle_id, get_vehicle_identifier

VEHICLE_ITEM = "_Test Vehicle Item"
WAREHOUSE = "_Test Warehouse - _TC"


class TestVehicle(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_vehicle_item()

	def test_vehicle_from_item(self):
		vehicle = make_vehicle()
		item = frappe.get_cached_doc("Item", VEHICLE_ITEM)
		self.assertTrue(vehicle.name.startswith("_TVH-"))
		self.assertEqual(
			(vehicle.item_name, vehicle.variant_of, vehicle.brand, vehicle.item_group, vehicle.warranty_period, vehicle.image),
			(item.item_name, VEHICLE_ITEM, "_Test Brand", item.item_group, 365, item.image),
		)
		self.assertEqual(vehicle.status, "Inactive")

		# Each vehicle has a Serial No of the same name
		serial_no = frappe.get_doc("Serial No", vehicle.name)
		self.assertEqual((serial_no.item_code, serial_no.vehicle, serial_no.company), (VEHICLE_ITEM, vehicle.name, "_Test Company"))

		self.assertRaises(frappe.ValidationError, make_vehicle, item_code="_Test Item")

	def test_vehicle_ids(self):
		vehicle = make_vehicle(chassis_no=" ab c123 ", engine_no="en 1", license_plate="x 12")
		self.assertEqual((vehicle.chassis_no, vehicle.engine_no, vehicle.license_plate), ("ABC123", "EN1", "X12"))
		vehicle.save()

		self.assertRaises(frappe.ValidationError, make_vehicle, chassis_no="ABC123")
		self.assertRaises(frappe.ValidationError, make_vehicle, engine_no="EN1")
		self.assertRaises(frappe.ValidationError, make_vehicle, license_plate="X12")
		self.assertRaises(frappe.ValidationError, validate_duplicate_vehicle, "not_a_field", "X12")
		validate_duplicate_vehicle("license_plate", "X12", exclude=vehicle.name, throw=True)

		vehicle.plate_region = make_plate_region().name
		vehicle.unregistered = 1
		vehicle.save()
		self.assertEqual((vehicle.license_plate, vehicle.plate_region), ("", None))

	def test_plate_region(self):
		region = make_plate_region(prefix="DXB", validation_regex="[A-Z][0-9]{1,5}")
		self.assertRaises(frappe.ValidationError, make_vehicle, plate_region=region.name, license_plate="AUHA123")
		vehicle = make_vehicle(plate_region=region.name, license_plate="dxb a123")
		self.assertEqual(vehicle.license_plate, "DXBA123")

	def test_stock_receipt_and_delivery(self):
		vehicle = make_vehicle(chassis_no="_TVH-CHASSIS")
		receipt = receive_vehicle(vehicle.name)

		vehicle.reload()
		self.assertEqual(
			(vehicle.status, vehicle.warehouse, vehicle.purchase_document_type, vehicle.purchase_document_no, vehicle.purchase_rate),
			("Active", WAREHOUSE, "Stock Entry", receipt.name, 1000),
		)

		# Item and chassis no are fixed once the vehicle is in stock
		self.assertTrue(vehicle.get_cant_change_fields().chassis_no)
		vehicle.chassis_no = "_TVH-OTHER"
		self.assertRaises(frappe.ValidationError, vehicle.save)
		vehicle.reload()

		delivery_note = deliver_vehicle(vehicle.name)
		vehicle.reload()
		self.assertEqual(
			(vehicle.status, vehicle.customer, vehicle.delivery_document_type, vehicle.delivery_document_no, vehicle.warehouse),
			("Delivered", "_Test Customer", "Delivery Note", delivery_note.name, None),
		)
		self.assertTrue(vehicle.cant_change_customer())

	def test_new_vehicle_from_stock_receipt(self):
		# Receiving a vehicle item without a Vehicle makes one for the new Serial No
		receipt = make_stock_entry(item_code=VEHICLE_ITEM, target=WAREHOUSE, qty=1, basic_rate=1000, company="_Test Company")
		serial_no = receipt.items[0].serial_no
		self.assertEqual(frappe.db.get_value("Serial No", serial_no, "vehicle"), serial_no)
		self.assertEqual(
			frappe.db.get_value("Vehicle", serial_no, ["status", "warehouse"]),
			("Active", WAREHOUSE),
		)

	def test_warranty_expiry_after_delivery(self):
		vehicle = make_vehicle()
		receive_vehicle(vehicle.name)
		deliver_vehicle(vehicle.name)

		expiry_date = add_days(getdate(), 365)
		self.assertEqual(frappe.db.get_value("Serial No", vehicle.name, "warranty_expiry_date"), expiry_date)
		vehicle.reload()
		self.assertEqual(vehicle.warranty_expiry_date, expiry_date)

		# Saving the vehicle keeps the Serial No's expiry
		vehicle.vehicle_owner = "_Test Customer 1"
		vehicle.save()
		self.assertEqual(frappe.db.get_value("Serial No", vehicle.name, "warranty_expiry_date"), expiry_date)

	def test_sync_with_serial_no(self):
		vehicle = make_vehicle()
		vehicle.update({
			"vehicle_owner": "_Test Customer 1",
			"is_reserved": 1,
			"reserved_customer": "_Test Customer 2",
		})
		vehicle.save()

		self.assertEqual(
			frappe.db.get_value("Serial No", vehicle.name, ["vehicle_owner", "is_reserved", "reserved_customer"]),
			("_Test Customer 1", 1, "_Test Customer 2"),
		)

	def test_status(self):
		vehicle = make_vehicle(warranty_expiry_date=add_days(getdate(), -1))
		self.assertEqual(vehicle.status, "Expired")

		vehicle.warranty_expiry_date = add_days(getdate(), 1)
		vehicle.save()
		self.assertEqual(vehicle.status, "Inactive")

	def test_delete(self):
		vehicle = make_vehicle()
		vehicle.delete()
		self.assertFalse(frappe.db.exists("Serial No", vehicle.name))

	def test_reservations(self):
		vehicle = make_vehicle(is_reserved=1, reserved_customer="_Test Customer")
		warn_vehicle_reserved(vehicle.name, "_Test Customer", throw=True)
		warn_vehicle_reserved(vehicle.name, "_Test Customer 1")
		self.assertRaises(frappe.ValidationError, warn_vehicle_reserved, vehicle.name, "_Test Customer 1", throw=True)
		warn_vehicle_reserved(make_vehicle().name, "_Test Customer 1", throw=True)
		warn_vehicle_reserved("_Test Missing Vehicle", "_Test Customer 1", throw=True)

		sales_person = make_sales_person().name
		vehicle = make_vehicle(is_reserved=1, reserved_sales_person=sales_person)
		warn_vehicle_reserved_by_sales_person(vehicle.name, sales_person, throw=True)
		self.assertRaises(
			frappe.ValidationError,
			warn_vehicle_reserved_by_sales_person,
			vehicle.name,
			make_sales_person().name,
			throw=True,
		)
		warn_vehicle_reserved_by_sales_person(make_vehicle().name, make_sales_person().name, throw=True)

	def test_make_model(self):
		make_item_variant()
		details = get_vehicle_make_model("_Test Variant Item-S")
		self.assertEqual(
			(details.item_name, details.variant_of, details.variant_of_name),
			("_Test Variant Item-S", "_Test Variant Item", frappe.db.get_value("Item", "_Test Variant Item", "item_name")),
		)

		details = get_vehicle_make_model(VEHICLE_ITEM)
		self.assertEqual((details.variant_of, details.brand), (VEHICLE_ITEM, "_Test Brand"))
		self.assertEqual(get_vehicle_make_model(None), {"item_name": None, "variant_of": None, "variant_of_name": None, "brand": None})

	def test_vehicle_image(self):
		item_image = frappe.db.get_value("Item", VEHICLE_ITEM, "image")
		vehicle = make_vehicle(image="/files/_test_vehicle.png")
		self.assertEqual(get_vehicle_image(vehicle.name), "/files/_test_vehicle.png")
		self.assertEqual(get_vehicle_image(item_code=VEHICLE_ITEM), item_image)
		self.assertEqual(get_vehicle_image("_Test Missing Vehicle", VEHICLE_ITEM), item_image)
		self.assertIsNone(get_vehicle_image())

	def test_format_vehicle_fields(self):
		log = frappe.new_doc("Vehicle Log")
		log.update({"vehicle_chassis_no": " ab c1 ", "vehicle_engine_no": "en 1", "vehicle_license_plate": "x 12"})
		format_vehicle_fields(log)
		self.assertEqual((log.vehicle_chassis_no, log.vehicle_engine_no, log.vehicle_license_plate), ("ABC1", "EN1", "X12"))

		# Apps above erpnext add an unregistered flag to their documents
		doc = frappe._dict({"vehicle_unregistered": 1, "vehicle_license_plate": "x 12", "vehicle_chassis_no": "ab 1"})
		doc.meta = frappe._dict({"has_field": lambda fieldname: fieldname != "vehicle_engine_no"})
		format_vehicle_fields(doc)
		self.assertEqual((doc.vehicle_license_plate, doc.vehicle_chassis_no), ("", "AB1"))
		self.assertNotIn("vehicle_engine_no", doc)

	def test_vehicle_identifier(self):
		self.assertEqual(format_vehicle_id(" ab 1\t2 "), "AB12")
		self.assertEqual(format_vehicle_id(None), "")

		vehicle = make_vehicle(chassis_no="_TVH-ID-CHASSIS", license_plate="_TVH-ID-PLATE")
		self.assertEqual(get_vehicle_identifier(vehicle.name), "_TVH-ID-PLATE")
		vehicle = make_vehicle(chassis_no="_TVH-ID-CHASSIS-2")
		self.assertEqual(get_vehicle_identifier(vehicle.name), "_TVH-ID-CHASSIS-2")
		vehicle = make_vehicle()
		self.assertEqual(get_vehicle_identifier(vehicle.name), vehicle.name)
		self.assertEqual(get_vehicle_identifier(None), "")


def make_vehicle_item():
	make_item(VEHICLE_ITEM, {
		"is_vehicle": 1,
		"has_serial_no": 1,
		"serial_no_series": "_TVH-.#####",
		"brand": "_Test Brand",
		"warranty_period": 365,
		"image": "/files/_test_vehicle_item.png",
	})


def make_vehicle(**kwargs):
	vehicle = frappe.get_doc({"doctype": "Vehicle", "item_code": VEHICLE_ITEM, "company": "_Test Company"})
	vehicle.update(kwargs)
	vehicle.insert()
	return vehicle


def receive_vehicle(vehicle):
	receipt = make_stock_entry(item_code=VEHICLE_ITEM, target=WAREHOUSE, qty=1, basic_rate=1000, company="_Test Company", do_not_save=True)
	set_vehicle(receipt.items[0], vehicle)
	receipt.insert()
	receipt.submit()
	return receipt


def deliver_vehicle(vehicle):
	delivery_note = create_delivery_note(item_code=VEHICLE_ITEM, qty=1, rate=1500, warehouse=WAREHOUSE, do_not_save=True)
	set_vehicle(delivery_note.items[0], vehicle)
	delivery_note.insert()
	delivery_note.submit()
	return delivery_note


def set_vehicle(row, vehicle):
	# Forms get is_vehicle with the item's details
	row.is_vehicle = 1
	row.vehicle = vehicle
