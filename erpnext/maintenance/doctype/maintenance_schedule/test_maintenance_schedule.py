# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, add_months, getdate, now_datetime

from erpnext.maintenance.doctype.maintenance_schedule import maintenance_schedule
from erpnext.maintenance.doctype.maintenance_schedule.maintenance_schedule import (
	MaintenanceSchedule,
	auto_schedule_next_service_templates,
	get_maintenance_reminder_scheduled_time,
	get_maintenance_schedule_from_serial_no,
	get_maintenance_schedule_opportunity,
	get_maintenance_schedules_for_opportunity_creation,
	get_maintenance_schedules_for_reminder_notification,
	get_reminder_date_from_schedule_date,
	make_maintenance_opportunity,
	remove_schedule_for_reference_document,
	schedule_next_service_template,
	schedule_service_templates_after_delivery,
	send_maintenance_schedule_reminder_notifications,
	trigger_maintenance_schedule_opportunities,
)
from erpnext.projects.doctype.task.test_task import make_service_template
from erpnext.stock.doctype.item.test_item import make_item

COMPANY = "_Test Company"
SERIAL_ITEM = "_Test Maintenance Schedule Item"
VARIANT_ITEM = "_Test Maintenance Schedule Variant"
REFERENCE = {"reference_doctype": "Customer", "reference_name": "_Test Customer"}


class TestMaintenanceSchedule(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(SERIAL_ITEM, {"is_stock_item": 1, "has_serial_no": 1})
		make_item(VARIANT_ITEM, {"is_stock_item": 1, "has_serial_no": 1})

	def setUp(self):
		frappe.db.savepoint("before_test_maintenance_schedule")
		self.addCleanup(frappe.db.rollback, save_point="before_test_maintenance_schedule")

		self.customer = make_customer_with_contact()
		self.serial_no = make_serial_no(SERIAL_ITEM)

	def test_validate(self):
		doc = make_maintenance_schedule(self.serial_no, self.customer, [
			{"scheduled_date": "2030-03-01", "service_type": "Maintenance"},
			{"scheduled_date": "2030-01-01", "service_type": "Maintenance"},
		])

		self.assertEqual((doc.item_code, doc.item_name), (SERIAL_ITEM, SERIAL_ITEM))
		self.assertEqual(doc.contact_person, self.contact_person)
		self.assertEqual(doc.contact_email, "maintenance@example.com")
		self.assertEqual([(d.idx, str(d.scheduled_date)) for d in doc.schedules], [(1, "2030-01-01"), (2, "2030-03-01")])

		# The same date and service type twice is a duplicate, unless the service templates differ
		doc.append("schedules", {"scheduled_date": "2030-01-01", "service_type": "Repair"})
		doc.save()
		doc.append("schedules", {"scheduled_date": "2030-01-01", "service_type": "Maintenance"})
		with patch.object(maintenance_schedule, "_", side_effect=lambda message, *args, **kwargs: message) as translate:
			self.assertRaises(frappe.ValidationError, doc.save)
		translate.assert_any_call("Row {0}: Duplicate schedule found")

	@property
	def contact_person(self):
		return frappe.db.get_value("Dynamic Link", {
			"parenttype": "Contact", "link_doctype": "Customer", "link_name": self.customer,
		}, "parent")

	def test_schedule_service_templates_after_delivery(self):
		later = make_service_template(applies_to_item=SERIAL_ITEM, due_after_delivery_date=12)
		sooner = make_service_template(applies_to_item=SERIAL_ITEM, due_after_delivery_date=6)
		make_service_template(applies_to_item=VARIANT_ITEM, due_after_delivery_date=3)

		args = {**REFERENCE, "reference_date": "2030-01-15", "customer": self.customer}
		self.assertRaises(frappe.ValidationError, schedule_service_templates_after_delivery, self.serial_no, {"customer": self.customer})
		schedule_service_templates_after_delivery(self.serial_no, args)

		schedules = get_maintenance_schedule_from_serial_no(self.serial_no)
		self.assertEqual([(d.service_template, str(d.scheduled_date)) for d in schedules], [
			(sooner.name, "2030-07-15"),
			(later.name, "2031-01-15"),
		])
		self.assertEqual(frappe.db.get_value("Maintenance Schedule", {"serial_no": self.serial_no}, "customer"), self.customer)

		# Scheduling again doesn't add the same templates twice
		schedule_service_templates_after_delivery(self.serial_no, args)
		self.assertEqual(len(get_maintenance_schedule_from_serial_no(self.serial_no)), 2)

	def test_service_templates_of_variant_template(self):
		template_item = make_item("_Test Maintenance Schedule Template", {"is_stock_item": 1, "has_serial_no": 1})
		frappe.db.set_value("Item", VARIANT_ITEM, "variant_of", template_item.name)
		# Item caches outlive the rollback
		self.addCleanup(frappe.db.set_value, "Item", VARIANT_ITEM, "variant_of", None)
		template = make_service_template(applies_to_item=template_item.name, due_after_delivery_date=3)

		serial_no = make_serial_no(VARIANT_ITEM)
		schedule_service_templates_after_delivery(serial_no, {**REFERENCE, "reference_date": "2030-01-15", "customer": self.customer})
		self.assertEqual([d.service_template for d in get_maintenance_schedule_from_serial_no(serial_no)], [template.name])

	def test_holiday_moves_scheduled_date(self):
		holiday_list = make_holiday_list(["2030-07-15", "2030-07-16"])
		make_service_template(applies_to_item=SERIAL_ITEM, due_after_delivery_date=6)
		args = {**REFERENCE, "reference_date": "2030-01-15", "customer": self.customer}

		with change_settings("Projects Settings", {"maintenance_schedule_holiday_list": holiday_list}):
			schedule_service_templates_after_delivery(self.serial_no, args)
		self.assertEqual(str(get_maintenance_schedule_from_serial_no(self.serial_no)[0].scheduled_date), "2030-07-17")

		# Without a holiday list in Projects Settings, the company's default one is used
		doc = frappe.get_doc("Maintenance Schedule", {"serial_no": self.serial_no})
		doc.company = COMPANY
		with patch("erpnext.hr.doctype.holiday_list.holiday_list.get_default_holiday_list", return_value=holiday_list) as get_default:
			self.assertEqual(str(doc.adjust_scheduled_date_for_holiday("2030-07-16")), "2030-07-17")
		get_default.assert_called_once_with(COMPANY)

	def test_schedule_next_service_template(self):
		second = make_service_template()
		first = make_service_template(next_due_after=6, next_service_template=second.name)
		args = {**REFERENCE, "reference_date": "2030-01-15", "customer": self.customer}

		# Templates without a next template aren't followed up
		schedule_next_service_template(second.name, self.serial_no, args=args)
		schedule_next_service_template(None, self.serial_no, args=args)
		self.assertIsNone(get_maintenance_schedule_from_serial_no(self.serial_no))

		schedule_next_service_template(first.name, self.serial_no, args=args)
		schedules = get_maintenance_schedule_from_serial_no(self.serial_no)
		self.assertEqual([(d.service_template, str(d.scheduled_date), d.reference_name) for d in schedules], [
			(second.name, "2030-07-15", "_Test Customer"),
		])

		# The row for the same reference is updated, unless overwriting is off
		schedule_next_service_template(first.name, self.serial_no, args={**args, "reference_date": "2030-02-15"}, overwrite_existing=False)
		self.assertEqual(str(get_maintenance_schedule_from_serial_no(self.serial_no)[0].scheduled_date), "2030-07-15")
		schedule_next_service_template(first.name, self.serial_no, args={**args, "reference_date": "2030-02-15"})
		schedules = get_maintenance_schedule_from_serial_no(self.serial_no)
		self.assertEqual([str(d.scheduled_date) for d in schedules], ["2030-08-15"])

		# Another reference updates the future Maintenance row
		other_reference = {**args, "reference_name": "_Test Customer 1", "reference_date": "2030-03-15"}
		schedule_next_service_template(first.name, self.serial_no, args=other_reference)
		schedules = get_maintenance_schedule_from_serial_no(self.serial_no)
		self.assertEqual([(str(d.scheduled_date), d.reference_name) for d in schedules], [("2030-09-15", "_Test Customer 1")])

	def test_schedule_next_service_template_for_repair(self):
		second = make_service_template()
		first = make_service_template(next_due_after=6, next_service_template=second.name)
		args = {**REFERENCE, "reference_date": "2030-01-15", "customer": self.customer}

		schedule_next_service_template(first.name, self.serial_no, service_type="Repair", args=args)
		schedule_next_service_template(first.name, self.serial_no, service_type="Repair", args={**args, "reference_date": "2030-02-15"})
		schedules = get_maintenance_schedule_from_serial_no(self.serial_no)
		self.assertEqual([(d.service_type, d.service_template, str(d.scheduled_date)) for d in schedules], [
			("Repair", second.name, "2030-08-15"),
		])

	def test_remove_schedule_for_reference_document(self):
		# Nothing to remove from a serial no without a schedule
		remove_schedule_for_reference_document(self.serial_no, "Customer", "_Test Customer")

		make_maintenance_schedule(self.serial_no, self.customer, [
			{"scheduled_date": "2030-01-01", "service_type": "Maintenance", **REFERENCE},
			{"scheduled_date": "2030-02-01", "service_type": "Maintenance"},
		])
		remove_schedule_for_reference_document(self.serial_no, "Customer", "_Test Customer")
		self.assertEqual([str(d.scheduled_date) for d in get_maintenance_schedule_from_serial_no(self.serial_no)], ["2030-02-01"])

	def test_auto_schedule_next_service_templates(self):
		second = make_service_template()
		first = make_service_template(next_due_after=6, next_service_template=second.name)
		yesterday = add_days(getdate(), -1)
		make_maintenance_schedule(self.serial_no, self.customer, [
			{"scheduled_date": yesterday, "service_type": "Maintenance", "service_template": first.name},
		])

		auto_schedule_next_service_templates()
		self.assertEqual(len(get_maintenance_schedule_from_serial_no(self.serial_no)), 1)

		with change_settings("Projects Settings", {"auto_schedule_next_service_templates": 1}):
			auto_schedule_next_service_templates()
		schedules = get_maintenance_schedule_from_serial_no(self.serial_no)
		self.assertEqual([(d.service_template, d.scheduled_date) for d in schedules], [
			(first.name, yesterday),
			(second.name, getdate(add_months(yesterday, 6))),
		])

	def test_maintenance_opportunity(self):
		doc = make_maintenance_schedule(self.serial_no, self.customer, [
			{"scheduled_date": "2030-01-01", "service_type": "Maintenance"},
		])
		row = doc.schedules[0].name
		self.assertRaises(frappe.ValidationError, make_maintenance_opportunity, doc.name, "invalid")

		with change_settings("Projects Settings", {"default_opportunity_type_for_schedule": "Support"}):
			opportunity = get_maintenance_schedule_opportunity(doc.name, row)
		self.assertTrue(opportunity.is_new())
		self.assertEqual((opportunity.opportunity_from, opportunity.party_name), ("Customer", self.customer))
		self.assertEqual((str(opportunity.due_date), opportunity.opportunity_type), ("2030-01-01", "Support"))
		self.assertEqual(opportunity.applies_to_serial_no, self.serial_no)

		# Rows without an Opportunity are triggered, and the setting creates one
		with change_settings("Projects Settings", {"auto_create_opportunity_from_schedule": 1}):
			with patch.object(MaintenanceSchedule, "run_method") as run_method:
				doc.trigger_maintenance_schedule_opportunity("invalid")
				run_method.assert_not_called()
				doc.trigger_maintenance_schedule_opportunity(row)

		context = run_method.call_args.kwargs["context"]
		self.assertEqual(run_method.call_args.args, ("notify_maintenance_opportunity",))
		self.assertEqual(context.child_name, row)
		self.assertFalse(context.opportunity.is_new())
		self.assertEqual(get_maintenance_schedule_opportunity(doc.name, row).name, context.opportunity.name)

		# Only one Opportunity per row
		with patch("erpnext.overrides.opportunity.opportunity_hooks._", side_effect=lambda message, *args, **kwargs: message) as translate:
			self.assertRaises(frappe.ValidationError, doc.create_maintenance_opportunity, row)
		translate.assert_any_call("{0} already exists for this scheduled maintenance")

	def test_trigger_maintenance_schedule_opportunities(self):
		doc = make_maintenance_schedule(self.serial_no, self.customer, [
			{"scheduled_date": add_days(getdate(), 2), "service_type": "Maintenance"},
			{"scheduled_date": add_days(getdate(), 3), "service_type": "Maintenance"},
		])

		self.assertEqual(get_maintenance_schedules_for_opportunity_creation(), [])
		with change_settings("Projects Settings", {"maintenance_opportunity_reminder_days": 2}):
			rows = get_maintenance_schedules_for_opportunity_creation()
			self.assertEqual([d.row_name for d in rows], [doc.schedules[0].name])

			# Customers marked as Do Not Contact are skipped
			frappe.db.set_value("Customer", self.customer, "do_not_contact", 1)
			self.assertEqual(get_maintenance_schedules_for_opportunity_creation(), [])
			frappe.db.set_value("Customer", self.customer, "do_not_contact", 0)

			# Without the setting or a notification, nothing is triggered
			with patch.object(MaintenanceSchedule, "trigger_maintenance_schedule_opportunity") as trigger:
				trigger_maintenance_schedule_opportunities()
				trigger.assert_not_called()

			with change_settings("Projects Settings", {"auto_create_opportunity_from_schedule": 1}):
				# The scheduler commits after each row
				with patch.object(frappe.db, "commit"):
					trigger_maintenance_schedule_opportunities()

			# Rows with an Opportunity aren't triggered again
			self.assertTrue(frappe.db.exists("Opportunity", {"maintenance_schedule_row": doc.schedules[0].name}))
			self.assertEqual(get_maintenance_schedules_for_opportunity_creation(), [])

			# Disabled schedules aren't triggered
			frappe.db.set_value("Maintenance Schedule", doc.name, "status", "Disabled")
			self.assertEqual(get_maintenance_schedules_for_opportunity_creation(add_days(getdate(), 1)), [])

	def test_trigger_error_is_logged(self):
		make_maintenance_schedule(self.serial_no, self.customer, [
			{"scheduled_date": getdate(), "service_type": "Maintenance"},
		])

		with (
			change_settings("Projects Settings", {"auto_create_opportunity_from_schedule": 1}),
			patch.object(MaintenanceSchedule, "trigger_maintenance_schedule_opportunity", side_effect=frappe.ValidationError),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
			patch.object(frappe, "log_error") as log_error,
		):
			trigger_maintenance_schedule_opportunities()

		self.assertEqual(log_error.call_args.kwargs["reference_doctype"], "Maintenance Schedule")

	@change_settings("Projects Settings", {"maintenance_reminder_days_before": 1, "maintenance_reminder_time": "00:00:00"})
	def test_reminder_error_is_logged(self):
		make_maintenance_schedule(self.serial_no, self.customer, [
			{"scheduled_date": add_days(getdate(), 1), "service_type": "Maintenance"},
		])

		with (
			patch.object(maintenance_schedule, "automated_maintenance_reminder_enabled", return_value=True),
			patch.object(MaintenanceSchedule, "send_maintenance_schedule_reminder_notification", side_effect=frappe.ValidationError),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
			patch.object(frappe, "log_error") as log_error,
		):
			send_maintenance_schedule_reminder_notifications()

		self.assertEqual(log_error.call_args.kwargs["reference_doctype"], "Maintenance Schedule")

	def test_validate_notification(self):
		doc = make_maintenance_schedule(self.serial_no, self.customer, [
			{"scheduled_date": add_days(getdate(), -1), "service_type": "Maintenance"},
			{"scheduled_date": add_days(getdate(), 1), "service_type": "Maintenance"},
		])
		past, future = [d.name for d in doc.schedules]

		self.assertTrue(doc.validate_notification("Other"))
		self.assertTrue(doc.validate_notification("Maintenance Reminder", child_name=future))
		self.assertRaises(frappe.ValidationError, doc.validate_notification, "Maintenance Reminder", child_name="invalid")

		self.assertFalse(doc.validate_notification("Maintenance Reminder", child_name=past))
		self.assertRaises(frappe.ValidationError, doc.validate_notification, "Maintenance Reminder", child_name=past, throw=True)

		doc.schedules[1].scheduled_date = None
		self.assertFalse(doc.validate_notification("Maintenance Reminder", child_name=future))
		self.assertRaises(frappe.ValidationError, doc.validate_notification, "Maintenance Reminder", child_name=future, throw=True)

		doc.schedules[1].scheduled_date = add_days(getdate(), 1)
		doc.status = "Disabled"
		self.assertFalse(doc.validate_notification("Maintenance Reminder", child_name=future))
		self.assertRaises(frappe.ValidationError, doc.validate_notification, "Maintenance Reminder", child_name=future, throw=True)

	@change_settings("Projects Settings", {"maintenance_reminder_days_before": 3, "maintenance_reminder_time": "00:00:00"})
	def test_send_maintenance_schedule_reminder_notifications(self):
		doc = make_maintenance_schedule(self.serial_no, self.customer, [
			{"scheduled_date": add_days(getdate(), 3), "service_type": "Maintenance"},
			{"scheduled_date": add_days(getdate(), 4), "service_type": "Maintenance"},
		])
		self.assertEqual([d.row_name for d in get_maintenance_schedules_for_reminder_notification()], [doc.schedules[0].name])

		with patch.object(MaintenanceSchedule, "send_maintenance_schedule_reminder_notification") as send:
			# Without a reminder notification, nothing is sent
			send_maintenance_schedule_reminder_notifications()
			send.assert_not_called()

			with patch.object(maintenance_schedule, "automated_maintenance_reminder_enabled", return_value=True):
				send_maintenance_schedule_reminder_notifications()
				send.assert_called_once_with(doc.schedules[0].name)

				# Reminders go out once a day
				send_maintenance_schedule_reminder_notifications()
				send.assert_called_once()

		with patch.object(MaintenanceSchedule, "run_method") as run_method:
			doc.send_maintenance_schedule_reminder_notification("invalid")
			run_method.assert_not_called()
			doc.send_maintenance_schedule_reminder_notification(doc.schedules[0].name)
		self.assertEqual(run_method.call_args.args, ("notify_maintenance_reminder",))
		self.assertEqual(run_method.call_args.kwargs["context"].child_name, doc.schedules[0].name)

	@change_settings("Projects Settings", {"maintenance_reminder_days_before": 3, "maintenance_reminder_time": "23:59:59"})
	def test_reminders_wait_for_reminder_time(self):
		self.assertEqual(get_reminder_date_from_schedule_date("2030-01-10"), getdate("2030-01-07"))
		self.assertEqual(str(get_maintenance_reminder_scheduled_time("2030-01-07")), "2030-01-07 23:59:59")

		with (
			patch.object(maintenance_schedule, "automated_maintenance_reminder_enabled", return_value=True),
			patch.object(maintenance_schedule, "now_datetime", return_value=now_datetime().replace(hour=12)),
			patch.object(maintenance_schedule, "get_maintenance_schedules_for_reminder_notification") as get_schedules,
		):
			send_maintenance_schedule_reminder_notifications()
		get_schedules.assert_not_called()

	@change_settings("Projects Settings", {"maintenance_reminder_days_before": 0})
	def test_reminders_off_without_days_before(self):
		make_maintenance_schedule(self.serial_no, self.customer, [
			{"scheduled_date": getdate(), "service_type": "Maintenance"},
		])
		self.assertEqual(get_maintenance_schedules_for_reminder_notification(), [])
		self.assertEqual(get_reminder_date_from_schedule_date("2030-01-10"), getdate("2030-01-10"))


def make_customer_with_contact():
	customer = frappe.get_doc({
		"doctype": "Customer",
		"customer_name": "_Test Maintenance Schedule Customer",
		"customer_group": "_Test Customer Group",
		"territory": "_Test Territory",
	}).insert()

	frappe.get_doc({
		"doctype": "Contact",
		"first_name": "_Test Maintenance Contact",
		"email_ids": [{"email_id": "maintenance@example.com", "is_primary": 1}],
		"links": [{"link_doctype": "Customer", "link_name": customer.name}],
	}).insert()

	return customer.name


def make_serial_no(item_code):
	return frappe.get_doc({
		"doctype": "Serial No",
		"serial_no": frappe.generate_hash(length=10).upper(),
		"item_code": item_code,
	}).insert().name


def make_maintenance_schedule(serial_no, customer, schedules):
	return frappe.get_doc({
		"doctype": "Maintenance Schedule",
		"company": COMPANY,
		"serial_no": serial_no,
		"customer": customer,
		"schedules": schedules,
	}).insert()


def make_holiday_list(dates):
	return frappe.get_doc({
		"doctype": "Holiday List",
		"holiday_list_name": f"_Test Maintenance Holidays {frappe.generate_hash(length=6)}",
		"from_date": "2030-01-01",
		"to_date": "2030-12-31",
		"holidays": [{"holiday_date": d, "description": "Holiday"} for d in dates],
	}).insert().name
