# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from datetime import timedelta

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime, nowdate, to_timedelta

import erpnext
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.employee_checkin.employee_checkin import (
	add_log_based_on_employee_field,
	calculate_working_hours,
	mark_attendance_and_link_log,
)
from erpnext.hr.doctype.shift_type.test_shift_type import at, make_log, make_shift_type


class TestEmployeeCheckin(IntegrationTestCase):
	def test_add_log_based_on_employee_field(self):
		employee = make_employee("test_add_log_based_on_employee_field@example.com")
		employee = frappe.get_doc("Employee", employee)
		employee.attendance_device_id = "3344"
		employee.save()

		time_now = now_datetime().__str__()[:-7]
		employee_checkin = add_log_based_on_employee_field("3344", time_now, "mumbai_first_floor", "IN")
		self.assertEqual(employee_checkin.employee, employee.name)
		self.assertEqual(employee_checkin.time, time_now)
		self.assertEqual(employee_checkin.device_id, "mumbai_first_floor")
		self.assertEqual(employee_checkin.log_type, "IN")
		self.assertFalse(employee_checkin.latitude)
		self.assertFalse(employee_checkin.longitude)

	def test_add_log_with_geolocation(self):
		employee = make_employee("test_add_log_with_geolocation@example.com")
		frappe.db.set_value("Employee", employee, "attendance_device_id", "3345")

		time_now = now_datetime().__str__()[:-7]
		employee_checkin = add_log_based_on_employee_field("3345", time_now, "karachi_office", "IN",
			latitude=24.860735, longitude=67.001137)
		employee_checkin.reload()
		self.assertEqual(employee_checkin.employee, employee)
		self.assertEqual(employee_checkin.latitude, 24.860735)
		self.assertEqual(employee_checkin.longitude, 67.001137)

	def test_mark_attendance_and_link_log(self):
		employee = make_employee("test_mark_attendance_and_link_log@example.com")
		logs = make_n_checkins(employee, 3)
		mark_attendance_and_link_log(logs, "Skip", nowdate())
		log_names = [log.name for log in logs]
		logs_count = frappe.db.count("Employee Checkin", {"name": ["in", log_names], "skip_auto_attendance": 1})
		self.assertEqual(logs_count, 3)

		logs = make_n_checkins(employee, 4, 2)
		now_date = nowdate()
		frappe.db.delete("Attendance", {"employee": employee})
		attendance = mark_attendance_and_link_log(logs, "Present", now_date, 8.2)
		log_names = [log.name for log in logs]
		logs_count = frappe.db.count("Employee Checkin", {"name": ["in", log_names], "attendance": attendance.name})
		self.assertEqual(logs_count, 4)
		attendance_count = frappe.db.count("Attendance", {"status": "Present", "working_hours": 8.2,
			"employee": employee, "attendance_date": now_date})
		self.assertEqual(attendance_count, 1)

	def test_calculate_working_hours(self):
		check_in_out_type = ["Alternating entries as IN and OUT during the same shift",
			"Strictly based on Log Type in Employee Checkin"]
		working_hours_calc_type = ["First Check-in and Last Check-out",
			"Every Valid Check-in and Check-out"]
		logs_type_1 = [
			{"time": now_datetime() - timedelta(minutes=390)},
			{"time": now_datetime() - timedelta(minutes=300)},
			{"time": now_datetime() - timedelta(minutes=270)},
			{"time": now_datetime() - timedelta(minutes=90)},
			{"time": now_datetime() - timedelta(minutes=0)},
			]
		logs_type_2 = [
			{"time": now_datetime() - timedelta(minutes=390), "log_type": "OUT"},
			{"time": now_datetime() - timedelta(minutes=360), "log_type": "IN"},
			{"time": now_datetime() - timedelta(minutes=300), "log_type": "OUT"},
			{"time": now_datetime() - timedelta(minutes=290), "log_type": "IN"},
			{"time": now_datetime() - timedelta(minutes=260), "log_type": "OUT"},
			{"time": now_datetime() - timedelta(minutes=240), "log_type": "IN"},
			{"time": now_datetime() - timedelta(minutes=150), "log_type": "IN"},
			{"time": now_datetime() - timedelta(minutes=60), "log_type": "OUT"},
			]
		logs_type_1 = [frappe._dict(x) for x in logs_type_1]
		logs_type_2 = [frappe._dict(x) for x in logs_type_2]

		working_hours = calculate_working_hours(logs_type_1, check_in_out_type[0], working_hours_calc_type[0])
		self.assertEqual(working_hours, (6.5, logs_type_1[0].time, logs_type_1[-1].time))

		working_hours = calculate_working_hours(logs_type_1, check_in_out_type[0], working_hours_calc_type[1])
		self.assertEqual(working_hours, (4.5, logs_type_1[0].time, logs_type_1[-1].time))

		working_hours = calculate_working_hours(logs_type_2, check_in_out_type[1], working_hours_calc_type[0])
		self.assertEqual(working_hours, (5, logs_type_2[1].time, logs_type_2[-1].time))

		working_hours = calculate_working_hours(logs_type_2, check_in_out_type[1], working_hours_calc_type[1])
		self.assertEqual(working_hours, (4.5, logs_type_2[1].time, logs_type_2[-1].time))

	def test_calculate_working_hours_single_pair(self):
		logs = [
			frappe._dict(time=at("2026-03-02", "09:00"), log_type="IN"),
			frappe._dict(time=at("2026-03-02", "17:00"), log_type="OUT"),
		]
		for calc_type in ("First Check-in and Last Check-out", "Every Valid Check-in and Check-out"):
			with self.subTest(calc_type=calc_type):
				self.assertEqual(calculate_working_hours(logs, "Strictly based on Log Type in Employee Checkin", calc_type),
					(8, logs[0].time, logs[1].time))

		# a single log in alternating mode has no check-out
		self.assertEqual(calculate_working_hours(logs[:1], "Alternating entries as IN and OUT during the same shift",
			"Every Valid Check-in and Check-out"), (0, logs[0].time, None))
		# no OUT log
		self.assertEqual(calculate_working_hours(logs[:1], "Strictly based on Log Type in Employee Checkin",
			"First Check-in and Last Check-out"), (0, None, None))


class TestEmployeeCheckinShift(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.employee = make_employee("test_checkin_shift@example.com")
		cls.shift = make_shift_type("_Test Checkin Shift", "09:00:00", "17:00:00").name
		cls.strict_shift = make_shift_type("_Test Checkin Strict Shift", "09:00:00", "17:00:00",
			determine_check_in_and_check_out="Strictly based on Log Type in Employee Checkin").name

	def setUp(self):
		frappe.db.savepoint("before_test_employee_checkin_shift")
		self.addCleanup(frappe.db.rollback, save_point="before_test_employee_checkin_shift")
		frappe.db.set_value("Employee", self.employee, {"default_shift": self.shift, "attendance_device_id": None})

	def test_fetch_shift(self):
		log = make_log(self.employee, at("2026-03-02", "08:30"))
		self.assertEqual(
			(log.shift, log.shift_start, log.shift_end, log.shift_actual_start, log.shift_actual_end),
			(self.shift, at("2026-03-02", "09:00"), at("2026-03-02", "17:00"), at("2026-03-02", "08:00"), at("2026-03-02", "18:00")),
		)

		# holidays still get the shift, so work on a holiday is recorded
		self.assertEqual(make_log(self.employee, at("2026-03-08", "09:00")).shift, self.shift)

		log = make_log(self.employee, at("2026-03-02", "19:00"))
		self.assertEqual((log.shift, log.shift_start, log.shift_actual_end), (None, None, None))

	def test_log_type_required_for_strict_shift(self):
		frappe.db.set_value("Employee", self.employee, "default_shift", self.strict_shift)

		self.assertRaisesRegex(frappe.ValidationError, "Log Type is required", make_log, self.employee, at("2026-03-02", "09:00"))
		self.assertEqual(make_log(self.employee, at("2026-03-02", "09:00"), "IN").shift, self.strict_shift)
		self.assertEqual(make_log(self.employee, at("2026-03-02", "09:01"), skip_auto_attendance=1).shift, self.strict_shift)
		# outside the shift
		self.assertIsNone(make_log(self.employee, at("2026-03-02", "20:00")).shift)

	def test_mandatory_and_duplicate_logs(self):
		self.assertRaisesRegex(frappe.ValidationError, "Employee or Attendance Device User ID",
			make_log, None, at("2026-03-02", "09:00"))

		log = make_log(self.employee, at("2026-03-02", "09:00"))
		self.assertRaisesRegex(frappe.ValidationError, "same timestamp", make_log, self.employee, at("2026-03-02", "09:00"))
		log.save()

		make_log(None, at("2026-03-02", "09:00"), attendance_device_id="_TEST-DUP")
		self.assertRaisesRegex(frappe.ValidationError, "same timestamp",
			make_log, None, at("2026-03-02", "09:00"), attendance_device_id="_TEST-DUP")

	def test_employee_from_attendance_device_id(self):
		log = make_log(None, at("2026-03-02", "09:00"), attendance_device_id="_TEST-7001")
		self.assertIsNone(log.employee)
		self.assertIsNone(log.shift)
		linked_log = make_log(None, at("2026-03-02", "09:30"), attendance_device_id="_TEST-7001")
		frappe.db.set_value("Employee Checkin", linked_log.name, "attendance", "_Test Attendance")

		employee = frappe.get_doc("Employee", self.employee)
		employee.attendance_device_id = "_TEST-7001"
		employee.save()

		log.reload()
		self.assertEqual((log.employee, log.employee_name, log.shift), (self.employee, employee.employee_name, self.shift))
		self.assertIsNone(frappe.db.get_value("Employee Checkin", linked_log.name, "employee"))

		# new logs from the device find the employee
		self.assertEqual(make_log(None, at("2026-03-02", "17:00"), attendance_device_id="_TEST-7001").employee, self.employee)

		employee.attendance_device_id = "_TEST-7002"
		employee.save()
		log.reload()
		self.assertEqual((log.employee, log.employee_name, log.shift), (None, None, None))

	def test_add_log_by_employee_field(self):
		self.assertRaisesRegex(frappe.ValidationError, "are required", add_log_based_on_employee_field, "", "2026-03-02 09:00:00")
		self.assertRaisesRegex(frappe.ValidationError, "No Employee found",
			add_log_based_on_employee_field, "nobody@example.com", "2026-03-02 09:00:00", employee_fieldname="user_id")

		log = add_log_based_on_employee_field("test_checkin_shift@example.com", "2026-03-02 09:00:00",
			employee_fieldname="user_id", skip_auto_attendance="1")
		self.assertEqual((log.employee, log.attendance_device_id, log.skip_auto_attendance, log.shift),
			(self.employee, None, 1, self.shift))

	def test_link_logs_to_existing_attendance(self):
		logs = [make_log(self.employee, at("2026-03-02", t)) for t in ("09:00", "17:00")]
		self.assertRaisesRegex(frappe.ValidationError, "invalid Attendance Status",
			mark_attendance_and_link_log, logs, "On Leave", "2026-03-02")

		attendance = mark_attendance_and_link_log(logs, "Half Day", "2026-03-02", 4, late_entry=True, shift=self.shift)
		self.assertEqual((attendance.docstatus, attendance.status, attendance.late_entry, attendance.shift, attendance.company),
			(1, "Half Day", 1, self.shift, erpnext.get_default_company()))

		later_logs = [make_log(self.employee, at("2026-03-02", "18:00"))]
		self.assertIsNone(mark_attendance_and_link_log(later_logs, "Present", "2026-03-02"))
		self.assertEqual(frappe.db.get_value("Employee Checkin", later_logs[0].name, ["attendance", "skip_auto_attendance"]), (None, 1))


def make_n_checkins(employee, n, hours_to_reverse=1):
	logs = [make_checkin(employee, now_datetime() - timedelta(hours=hours_to_reverse, minutes=n + 1))]
	for i in range(n - 1):
		logs.append(make_checkin(employee, now_datetime() - timedelta(hours=hours_to_reverse, minutes=n - i)))
	return logs


def make_checkin(employee, time=None):
	time = time or now_datetime()
	log = frappe.get_doc({
		"doctype": "Employee Checkin",
		"employee": employee,
		"time": time,
		"device_id": "device1",
		"log_type": "IN",
		}).insert()
	return log
