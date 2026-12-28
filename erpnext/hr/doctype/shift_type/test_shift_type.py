# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_datetime, getdate

import erpnext
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.shift_type.shift_type import update_shift_in_logs
from erpnext.tests.utils import get_user_without_roles

# Monday; the Sundays of March 2026 are holidays in the test holiday list
SHIFT_DATE = getdate("2026-03-02")
SHIFT_HOLIDAY_LIST = "_Test Shift Holiday List"


def make_shift_holiday_list():
	if not frappe.db.exists("Holiday List", SHIFT_HOLIDAY_LIST):
		frappe.get_doc({
			"doctype": "Holiday List",
			"holiday_list_name": SHIFT_HOLIDAY_LIST,
			"from_date": "2026-01-01",
			"to_date": "2026-12-31",
			"holidays": [
				{"holiday_date": d, "description": "Sunday"}
				for d in ("2026-03-01", "2026-03-08", "2026-03-15", "2026-03-22", "2026-03-29")
			],
		}).insert()

	return SHIFT_HOLIDAY_LIST


def make_shift_type(name, start_time, end_time, **kwargs):
	if frappe.db.exists("Shift Type", name):
		doc = frappe.get_doc("Shift Type", name)
	else:
		doc = frappe.new_doc("Shift Type")
		doc.name = name

	doc.update({
		"start_time": start_time,
		"end_time": end_time,
		"holiday_list": make_shift_holiday_list(),
	})
	doc.update(kwargs)
	doc.save()
	return doc


def make_shift_assignment(employee, shift_type, start_date, end_date=None, **kwargs):
	doc = frappe.get_doc({
		"doctype": "Shift Assignment",
		"employee": employee,
		"shift_type": shift_type,
		"company": frappe.db.get_value("Employee", employee, "company") if employee else erpnext.get_default_company(),
		"start_date": start_date,
		"end_date": end_date,
	})
	doc.update(kwargs)
	doc.insert()
	doc.submit()
	return doc


def make_log(employee, time, log_type=None, **kwargs):
	doc = frappe.get_doc({
		"doctype": "Employee Checkin",
		"employee": employee,
		"time": get_datetime(time),
		"log_type": log_type,
	})
	doc.update(kwargs)
	doc.insert()
	return doc


def at(date, time):
	return get_datetime(f"{date} {time}")


class TestShiftType(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.employee = make_employee("test_shift_type_rules@example.com")
		cls.auto_employee = make_employee("test_shift_type_auto@example.com")
		cls.default_employee = make_employee("test_shift_type_default@example.com")
		cls.shift = make_shift_type(
			"_Test Attendance Rules Shift", "09:00:00", "17:00:00",
			enable_entry_grace_period=1, late_entry_grace_period=15,
			enable_exit_grace_period=1, early_exit_grace_period=15,
			half_day_if_late_minutes=60, half_day_if_exit_minutes=60,
			working_hours_threshold_for_half_day=6, working_hours_threshold_for_absent=3,
		)

	def setUp(self):
		frappe.db.savepoint("before_test_shift_type")
		self.addCleanup(frappe.db.rollback, save_point="before_test_shift_type")

	def get_attendance(self, shift, date, *times, **logs_kwargs):
		date = getdate(date)
		logs = [frappe._dict({
			"employee": self.employee,
			"time": at(date, t),
			"shift_start": at(date, shift.start_time),
			"shift_end": at(date, shift.end_time),
			**logs_kwargs,
		}) for t in times]
		return shift.get_attendance(logs)

	def test_working_hours(self):
		self.assertEqual(self.shift.working_hours, 8)

		overnight = make_shift_type("_Test Overnight Hours Shift", "22:00:00", "06:30:00")
		self.assertEqual(overnight.working_hours, 8.5)

		overnight.end_time = None
		overnight.set_working_hours()
		self.assertEqual(overnight.working_hours, 0)

	def test_attendance_status(self):
		cases = [
			# times, status, working hours, late entry, early exit
			(("09:10", "17:00"), "Present", 7.8, False, False),
			(("09:20", "17:00"), "Present", 7.7, True, False),
			(("10:30", "17:00"), "Half Day", 6.5, True, False),
			(("09:00", "16:30"), "Present", 7.5, False, True),
			(("09:00", "15:30"), "Half Day", 6.5, False, True),
			(("08:30", "14:30"), "Half Day", 6, False, True),
			(("09:00", "11:00"), "Absent", 2, False, True),
		]
		for times, status, hours, late_entry, early_exit in cases:
			with self.subTest(times=times):
				self.assertEqual(self.get_attendance(self.shift, SHIFT_DATE, *times), (status, hours, late_entry, early_exit))

		# no rules apply on a holiday
		self.assertEqual(self.get_attendance(self.shift, "2026-03-08", "11:00", "12:00"), ("Present", 1, False, False))

	def test_attendance_with_missing_check_out(self):
		self.assertEqual(self.get_attendance(self.shift, SHIFT_DATE, "10:30"), ("Absent", 0, True, False))

		self.shift.missing_checkin_no_absent = 1
		self.assertEqual(self.get_attendance(self.shift, SHIFT_DATE, "10:30"), ("Half Day", 0, True, False))

		self.shift.missing_checkin_no_half_day = 1
		self.assertEqual(self.get_attendance(self.shift, SHIFT_DATE, "10:30"), ("Present", 0, True, False))

		self.shift.missing_checkin_no_late_entry = 1
		self.assertEqual(self.get_attendance(self.shift, SHIFT_DATE, "10:30"), ("Present", 0, False, False))

	def test_half_day_on_monthly_early_exit_count(self):
		shift = frappe.get_doc("Shift Type", self.shift.name)
		shift.half_day_if_monthly_early_exit_count = 2

		for date in ("2026-03-02", "2026-03-03"):
			frappe.get_doc({
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": date,
				"status": "Present",
				"company": erpnext.get_default_company(),
				"early_exit": 1,
			}).submit()

		# a single early exit earlier in the month
		self.assertEqual(self.get_attendance(shift, "2026-03-03", "09:00", "15:45"), ("Present", 6.8, False, True))
		# two earlier in the month
		self.assertEqual(self.get_attendance(shift, "2026-03-04", "09:00", "15:45"), ("Half Day", 6.8, False, True))
		# none counted on the first of the month
		self.assertFalse(shift.is_half_day_on_multiple_early_exit_applicable(self.employee, getdate("2026-04-01")))

	def test_process_auto_attendance(self):
		shift = make_shift_type(
			"_Test Auto Attendance Shift", "09:00:00", "17:00:00",
			enable_entry_grace_period=1, late_entry_grace_period=15, half_day_if_late_minutes=60,
			process_attendance_after="2026-03-02", last_sync_of_checkin="2026-03-07 12:00:00",
		)
		make_shift_assignment(self.auto_employee, shift.name, "2026-03-02")

		present = [make_log(self.auto_employee, at("2026-03-02", t)) for t in ("08:55", "17:05")]
		half_day = [make_log(self.auto_employee, at("2026-03-03", t)) for t in ("10:30", "17:00")]
		already_marked = [make_log(self.auto_employee, at("2026-03-05", t)) for t in ("09:00", "17:00")]
		skipped = make_log(self.auto_employee, at("2026-03-06", "09:00"), skip_auto_attendance=1)
		after_last_sync = make_log(self.auto_employee, at("2026-03-07", "09:00"))

		frappe.get_doc({
			"doctype": "Attendance",
			"employee": self.auto_employee,
			"attendance_date": "2026-03-05",
			"status": "Present",
			"company": erpnext.get_default_company(),
		}).submit()

		shift.process_auto_attendance()

		attendance = {
			str(d.attendance_date): d
			for d in frappe.get_all("Attendance", {"employee": self.auto_employee, "docstatus": 1},
				["name", "attendance_date", "status", "late_entry", "shift", "working_hours"])
		}
		self.assertEqual({date: d.status for date, d in attendance.items()}, {
			"2026-03-02": "Present",
			"2026-03-03": "Half Day",
			"2026-03-04": "Absent",
			"2026-03-05": "Present",
			"2026-03-06": "Absent",
		})
		self.assertEqual(attendance["2026-03-02"].shift, shift.name)
		self.assertEqual(attendance["2026-03-02"].working_hours, 8.2)
		self.assertTrue(attendance["2026-03-03"].late_entry)

		def log_values(log):
			return frappe.db.get_value("Employee Checkin", log.name, ["attendance", "skip_auto_attendance"])

		for log in present:
			self.assertEqual(log_values(log), (attendance["2026-03-02"].name, 0))
		for log in half_day:
			self.assertEqual(log_values(log), (attendance["2026-03-03"].name, 0))
		for log in already_marked:
			self.assertEqual(log_values(log), (None, 1))
		self.assertEqual(log_values(skipped), (None, 1))
		self.assertEqual(log_values(after_last_sync), (None, 0))

	def test_process_auto_attendance_needs_dates(self):
		shift = make_shift_type("_Test Auto Attendance Shift", "09:00:00", "17:00:00",
			process_attendance_after=None, last_sync_of_checkin=None)

		with patch("erpnext.hr.doctype.shift_type.shift_type.update_shift_in_logs") as update_logs:
			shift.process_auto_attendance()
			shift.process_attendance_after = "2026-03-02"
			shift.process_auto_attendance()
			update_logs.assert_not_called()

		with patch.object(type(shift), "queue_action") as queue_action:
			for process_attendance_after, last_sync_of_checkin, message in (
				(None, None, "Process Attendance After"),
				("2026-03-02", None, "Last Sync of Checkin"),
			):
				shift.process_attendance_after = process_attendance_after
				shift.last_sync_of_checkin = last_sync_of_checkin
				frappe.clear_messages()
				shift.enqueue_auto_attendance()
				self.assertIn(message, frappe.message_log[-1].get("message"))

			queue_action.assert_not_called()

			shift.last_sync_of_checkin = "2026-03-07 12:00:00"
			shift.enqueue_auto_attendance()
			queue_action.assert_called_once_with("process_auto_attendance", timeout=600)

	def test_get_assigned_employees(self):
		shift = make_shift_type("_Test Assigned Employees Shift", "09:00:00", "17:00:00")
		other_shift = make_shift_type("_Test Assigned Employees Other Shift", "09:00:00", "17:00:00")

		make_shift_assignment(self.employee, shift.name, "2026-03-02")
		make_shift_assignment(self.auto_employee, shift.name, "2026-02-01", "2026-02-28")
		frappe.db.set_value("Employee", self.default_employee, "default_shift", shift.name)

		self.assertEqual(shift.get_assigned_employees("2026-03-01"), [self.employee])
		self.assertCountEqual(shift.get_assigned_employees(), [self.employee, self.auto_employee])
		self.assertCountEqual(shift.get_assigned_employees("2026-03-01", True), [self.employee, self.default_employee])

		# a global shift covers every employee of the company who has a default shift
		frappe.db.set_value("Employee", self.default_employee, "default_shift", other_shift.name)
		self.assertNotIn(self.default_employee, shift.get_assigned_employees("2026-03-01", True))
		make_shift_assignment(None, shift.name, "2026-03-02", global_shift=1)
		self.assertIn(self.default_employee, shift.get_assigned_employees("2026-03-01", True))

	def test_update_shift_in_logs(self):
		day_shift = make_shift_type("_Test Log Update Day Shift", "09:00:00", "17:00:00")
		early_shift = make_shift_type("_Test Log Update Early Shift", "07:00:00", "15:00:00")
		frappe.db.set_value("Employee", self.default_employee, "default_shift", day_shift.name)

		log = make_log(self.default_employee, at(SHIFT_DATE, "08:55"))
		linked_log = make_log(self.default_employee, at(add_days(SHIFT_DATE, 1), "08:55"))
		frappe.db.set_value("Employee Checkin", linked_log.name, "attendance", "_Test Attendance")
		self.assertEqual(log.shift, day_shift.name)

		make_shift_assignment(self.default_employee, early_shift.name, SHIFT_DATE, add_days(SHIFT_DATE, 1))

		frappe.set_user(get_user_without_roles())
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertRaises(frappe.PermissionError, update_shift_in_logs, SHIFT_DATE)
		frappe.set_user("Administrator")

		update_shift_in_logs(SHIFT_DATE, publish_progress=False)
		log.reload()
		self.assertEqual(log.shift, early_shift.name)
		self.assertEqual(log.shift_start, at(SHIFT_DATE, "07:00"))
		self.assertEqual(log.shift_actual_end, at(SHIFT_DATE, "16:00"))
		self.assertEqual(frappe.db.get_value("Employee Checkin", linked_log.name, "shift"), day_shift.name)
