# Copyright (c) 2024, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate

from erpnext.projects.doctype.project.test_project import create_project
from erpnext.vehicles.doctype.vehicle.test_vehicle import make_vehicle, make_vehicle_item, receive_vehicle
from erpnext.vehicles.doctype.vehicle_log.vehicle_log import (
	get_last_customer_log,
	get_project_odometer,
	get_vehicle_odometer,
	make_customer_log,
	make_odometer_log,
	make_vehicle_log,
)


class TestVehicleLog(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_vehicle_item()

	def test_odometer_validations(self):
		vehicle = make_vehicle().name
		today = getdate()

		self.assertRaises(frappe.ValidationError, make_vehicle_log, vehicle, odometer=-1)
		self.assertRaises(frappe.ValidationError, make_vehicle_log, vehicle, odometer=10, date=add_days(today, 1))

		make_vehicle_log(vehicle, odometer=1000, date=add_days(today, -2))
		self.assertRaises(frappe.ValidationError, make_vehicle_log, vehicle, odometer=900, date=add_days(today, -1))

		# A lower reading on the same date as the previous one corrects it
		log = frappe.get_doc("Vehicle Log", make_vehicle_log(vehicle, odometer=900, date=add_days(today, -2)))
		self.assertEqual(log.last_odometer, 0)

		log = frappe.get_doc("Vehicle Log", make_vehicle_log(vehicle, odometer=1200, date=today))
		self.assertEqual(log.last_odometer, 1000)

	def test_vehicle_odometer(self):
		vehicle = make_vehicle().name
		today = getdate()
		project = create_project().name

		make_vehicle_log(vehicle, odometer=1000, date=add_days(today, -3))
		make_vehicle_log(vehicle, odometer=1100, date=add_days(today, -2), project=project)
		log = make_vehicle_log(vehicle, odometer=1300, date=add_days(today, -1), project=project)
		self.assertEqual(frappe.db.get_value("Vehicle", vehicle, "last_odometer"), 1300)

		self.assertEqual(get_vehicle_odometer(vehicle), 1300)
		self.assertEqual(get_vehicle_odometer(vehicle, date=add_days(today, -3)), 1000)
		self.assertEqual(get_vehicle_odometer(vehicle, project=project, ascending=True), 1100)
		self.assertEqual(get_project_odometer(project, vehicle), {"vehicle_first_odometer": 1100, "vehicle_last_odometer": 1300})
		self.assertEqual(get_project_odometer(None, vehicle), {"vehicle_first_odometer": 0, "vehicle_last_odometer": 0})

		frappe.get_doc("Vehicle Log", log).cancel()
		self.assertEqual(frappe.db.get_value("Vehicle", vehicle, "last_odometer"), 1100)

		self.assertEqual(make_odometer_log(vehicle, 1400), 1400)
		self.assertEqual(frappe.db.get_value("Vehicle", vehicle, "last_odometer"), 1400)

	def test_customer_log(self):
		vehicle = make_vehicle().name

		make_vehicle_log(vehicle, customer="_Test Customer", vehicle_owner="_Test Customer 1")
		self.assertEqual(
			frappe.db.get_value("Serial No", vehicle, ["customer", "vehicle_owner"]),
			("_Test Customer", "_Test Customer 1"),
		)
		self.assertEqual(frappe.db.get_value("Vehicle", vehicle, "customer"), "_Test Customer")
		self.assertTrue(frappe.get_doc("Serial No", vehicle).cant_change_customer())

		make_customer_log(vehicle, "_Test Customer 2")
		self.assertEqual(frappe.db.get_value("Serial No", vehicle, "customer"), "_Test Customer 2")

		# A log that unsets the customer (e.g. a loaner vehicle's return) clears it, and keeps the owner
		make_vehicle_log(vehicle, customer="_Test Customer", unset_customer=1)
		self.assertEqual(
			frappe.db.get_value("Serial No", vehicle, ["customer", "vehicle_owner"]),
			(None, "_Test Customer 1"),
		)

	def test_customer_log_before_purchase(self):
		vehicle = make_vehicle().name
		make_vehicle_log(vehicle, customer="_Test Customer", date=add_days(getdate(), -1))
		self.assertEqual(get_last_customer_log(vehicle).customer, "_Test Customer")

		# Logs from before the vehicle was bought don't count
		receive_vehicle(vehicle)
		purchase_date = frappe.db.get_value("Serial No", vehicle, "purchase_date")
		self.assertIsNone(get_last_customer_log(vehicle, purchase_date))

		make_vehicle_log(vehicle, customer="_Test Customer 1")
		self.assertEqual(get_last_customer_log(vehicle, purchase_date).customer, "_Test Customer 1")
		self.assertEqual(frappe.db.get_value("Serial No", vehicle, "customer"), "_Test Customer 1")

	def test_reference(self):
		vehicle = make_vehicle().name
		project = create_project().name

		log = frappe.get_doc("Vehicle Log", make_vehicle_log(vehicle, odometer=10, project=project))
		self.assertEqual((log.reference_type, log.reference_name), ("Project", project))

		log = frappe.get_doc({
			"doctype": "Vehicle Log",
			"vehicle": vehicle,
			"date": getdate(),
			"reference_type": "Project",
			"customer_name": "_Test Stale Name",
			"vehicle_owner_name": "_Test Stale Name",
		}).insert()
		self.assertEqual((log.reference_type, log.reference_name), (None, None))
		self.assertEqual((log.customer_name, log.vehicle_owner_name), (None, None))
