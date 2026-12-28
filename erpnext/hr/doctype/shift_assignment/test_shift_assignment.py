# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_datetime, getdate, nowdate

import erpnext
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.shift_assignment.shift_assignment import (
	get_actual_start_end_datetime_of_shift,
	get_employee_shift,
	get_events,
	get_shift_details,
)
from erpnext.hr.doctype.shift_type.test_shift_type import make_shift_assignment, make_shift_type

test_dependencies = ["Shift Type"]


class TestShiftAssignment(IntegrationTestCase):

	def setUp(self):
		frappe.db.sql("delete from `tabShift Assignment`")

	def test_make_shift_assignment(self):
		shift_assignment = frappe.get_doc({
			"doctype": "Shift Assignment",
			"shift_type": "Day Shift",
			"company": "_Test Company",
			"employee": "_T-Employee-00001",
			"start_date": nowdate(),
		}).insert()
		shift_assignment.submit()

		self.assertEqual(shift_assignment.docstatus, 1)

	def test_overlapping_for_ongoing_shift(self):
		# shift should be Ongoing if Only start_date is present and status = Active

		shift_assignment_1 = frappe.get_doc({
			"doctype": "Shift Assignment",
			"shift_type": "Day Shift",
			"company": "_Test Company",
			"employee": "_T-Employee-00001",
			"start_date": nowdate(),
			"status": "Active",
		}).insert()
		shift_assignment_1.submit()

		self.assertEqual(shift_assignment_1.docstatus, 1)

		shift_assignment = frappe.get_doc({
			"doctype": "Shift Assignment",
			"shift_type": "Day Shift",
			"company": "_Test Company",
			"employee": "_T-Employee-00001",
			"start_date": add_days(nowdate(), 2),
		})

		self.assertRaises(frappe.ValidationError, shift_assignment.save)

	def test_overlapping_for_fixed_period_shift(self):
		# shift should is for Fixed period if Only start_date and end_date both are present and status = Active

			shift_assignment_1 = frappe.get_doc({
				"doctype": "Shift Assignment",
				"shift_type": "Day Shift",
				"company": "_Test Company",
				"employee": "_T-Employee-00001",
				"start_date": nowdate(),
				"end_date": add_days(nowdate(), 30),
				"status": "Active",
			}).insert()
			shift_assignment_1.submit()

			# it should not allowed within period of any shift.
			shift_assignment_3 = frappe.get_doc({
				"doctype": "Shift Assignment",
				"shift_type": "Day Shift",
				"company": "_Test Company",
				"employee": "_T-Employee-00001",
				"start_date": add_days(nowdate(), 10),
				"end_date": add_days(nowdate(), 35),
				"status": "Active",
			})

			self.assertRaises(frappe.ValidationError, shift_assignment_3.save)


class TestEmployeeShift(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.employee = make_employee("test_shift_lookup@example.com")
		cls.default_employee = make_employee("test_shift_lookup_default@example.com")
		cls.day_shift = make_shift_type("_Test Lookup Day Shift", "09:00:00", "17:00:00").name
		cls.night_shift = make_shift_type("_Test Lookup Night Shift", "22:00:00", "06:00:00").name
		cls.wide_shift = make_shift_type("_Test Lookup Wide Shift", "09:00:00", "17:00:00",
			begin_check_in_before_shift_start_time=1080, allow_check_out_after_shift_end_time=720).name

	def setUp(self):
		frappe.db.savepoint("before_test_employee_shift")
		self.addCleanup(frappe.db.rollback, save_point="before_test_employee_shift")
		frappe.db.set_value("Employee", self.employee, "default_shift", None)
		frappe.db.set_value("Employee", self.default_employee, "default_shift", self.day_shift)

	def get_shift(self, employee, date, *args, **kwargs):
		shift = get_employee_shift(employee, date, *args, **kwargs)
		return (shift.shift_type.name, shift.start_datetime.date()) if shift else None

	def test_assigned_and_default_shift(self):
		make_shift_assignment(self.employee, self.night_shift, "2026-03-02", "2026-03-10")
		make_shift_assignment(self.default_employee, self.night_shift, "2026-03-02", "2026-03-03")

		self.assertEqual(self.get_shift(self.employee, "2026-03-02"), (self.night_shift, getdate("2026-03-02")))
		self.assertIsNone(self.get_shift(self.employee, "2026-03-11", True))
		self.assertIsNone(self.get_shift(self.default_employee, "2026-03-04"))
		self.assertEqual(self.get_shift(self.default_employee, "2026-03-04", True), (self.day_shift, getdate("2026-03-04")))
		self.assertEqual(self.get_shift(self.default_employee, "2026-03-03", True), (self.night_shift, getdate("2026-03-03")))

		# Sunday is a holiday in the shift's holiday list
		self.assertIsNone(self.get_shift(self.employee, "2026-03-08"))
		self.assertEqual(self.get_shift(self.employee, "2026-03-08", ignore_holidays=True), (self.night_shift, getdate("2026-03-08")))

	def test_global_shift(self):
		make_shift_assignment(None, self.night_shift, "2026-03-02", "2026-03-06", global_shift=1)

		# applies only to employees who have a default shift
		self.assertEqual(self.get_shift(self.default_employee, "2026-03-02", True), (self.night_shift, getdate("2026-03-02")))
		self.assertEqual(self.get_shift(self.default_employee, "2026-03-09", True), (self.day_shift, getdate("2026-03-09")))
		self.assertIsNone(self.get_shift(self.default_employee, "2026-03-02"))
		self.assertIsNone(self.get_shift(self.employee, "2026-03-02", True))

		# an employee's own assignment comes first
		make_shift_assignment(self.default_employee, self.wide_shift, "2026-03-02", "2026-03-02")
		self.assertEqual(self.get_shift(self.default_employee, "2026-03-02", True), (self.wide_shift, getdate("2026-03-02")))

	def test_next_shift_with_default_shift(self):
		self.assertEqual(self.get_shift(self.default_employee, "2026-03-08", True, "forward"), (self.day_shift, getdate("2026-03-09")))
		self.assertEqual(self.get_shift(self.default_employee, "2026-03-08", True, "reverse"), (self.day_shift, getdate("2026-03-07")))

	def test_next_shift_with_assignments_only(self):
		make_shift_assignment(self.employee, self.day_shift, "2026-03-02", "2026-03-06")
		make_shift_assignment(self.employee, self.night_shift, "2026-03-16", "2026-03-20")
		make_shift_assignment(self.employee, self.wide_shift, "2026-03-23", "2026-03-23", status="Inactive")
		make_shift_assignment(self.employee, self.day_shift, "2026-03-30")

		self.assertEqual(self.get_shift(self.employee, "2026-03-10", True, "forward"), (self.night_shift, getdate("2026-03-16")))
		self.assertEqual(self.get_shift(self.employee, "2026-03-10", True, "reverse"), (self.day_shift, getdate("2026-03-06")))
		# skips the inactive assignment
		self.assertEqual(self.get_shift(self.employee, "2026-03-21", True, "forward"), (self.day_shift, getdate("2026-03-30")))
		# Sunday, inside the night shift's assignment
		self.assertEqual(self.get_shift(self.employee, "2026-03-15", True, "forward"), (self.night_shift, getdate("2026-03-16")))
		self.assertEqual(self.get_shift(self.employee, "2026-03-15", True, "reverse"), (self.day_shift, getdate("2026-03-06")))

	def test_shift_details(self):
		self.assertIsNone(get_shift_details(None))

		night = get_shift_details(self.night_shift, "2026-03-02")
		self.assertEqual(night.start_datetime, get_datetime("2026-03-02 22:00"))
		self.assertEqual(night.end_datetime, get_datetime("2026-03-03 06:00"))
		self.assertEqual(night.actual_start, get_datetime("2026-03-02 21:00"))
		self.assertEqual(night.actual_end, get_datetime("2026-03-03 07:00"))

	def test_actual_start_end_of_shift(self):
		start, end, shift = get_actual_start_end_datetime_of_shift(self.default_employee, "2026-03-02 08:30", True)
		self.assertEqual((start, end), (get_datetime("2026-03-02 08:00"), get_datetime("2026-03-02 18:00")))
		self.assertEqual(shift.start_datetime, get_datetime("2026-03-02 09:00"))

		# between shifts: no actual timings, but the next shift's details
		start, end, shift = get_actual_start_end_datetime_of_shift(self.default_employee, "2026-03-02 19:00", True)
		self.assertEqual((start, end), (None, None))
		self.assertEqual(shift.start_datetime, get_datetime("2026-03-03 09:00"))

		self.assertEqual(get_actual_start_end_datetime_of_shift(self.default_employee, "2026-03-02 08:30"), (None, None, None))

	def test_actual_start_end_of_overlapping_windows(self):
		# check-in opens 18 hours before the shift: each shift's window starts when the previous shift ends
		frappe.db.set_value("Employee", self.default_employee, "default_shift", self.wide_shift)

		start, end, shift = get_actual_start_end_datetime_of_shift(self.default_employee, "2026-03-03 16:00", True)
		self.assertEqual(shift.start_datetime, get_datetime("2026-03-03 09:00"))
		self.assertEqual((start, end), (get_datetime("2026-03-02 17:00"), get_datetime("2026-03-03 17:00")))

		start, end, shift = get_actual_start_end_datetime_of_shift(self.default_employee, "2026-03-03 18:00", True)
		self.assertEqual(shift.start_datetime, get_datetime("2026-03-04 09:00"))
		self.assertEqual(start, get_datetime("2026-03-03 17:00"))


class TestShiftAssignmentValidation(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.employee = make_employee("test_shift_overlap@example.com")
		cls.other_employee = make_employee("test_shift_overlap_other@example.com")
		cls.shift = make_shift_type("_Test Lookup Day Shift", "09:00:00", "17:00:00").name

	def setUp(self):
		frappe.db.savepoint("before_test_shift_assignment_validation")
		self.addCleanup(frappe.db.rollback, save_point="before_test_shift_assignment_validation")

	def new_assignment(self, start_date, end_date=None, employee=None, **kwargs):
		return frappe.get_doc({
			"doctype": "Shift Assignment",
			"employee": employee,
			"shift_type": self.shift,
			"company": erpnext.get_default_company(),
			"start_date": start_date,
			"end_date": end_date,
			**kwargs,
		})

	def test_employee_and_dates(self):
		self.assertRaisesRegex(frappe.ValidationError, "Employee is mandatory", self.new_assignment("2026-03-02").insert)
		self.assertRaises(frappe.ValidationError, self.new_assignment("2026-03-02", "2026-03-01", self.employee).insert)

		doc = self.new_assignment("2026-03-02", employee=self.employee, global_shift=1)
		doc.insert()
		self.assertIsNone(doc.employee)

	def test_overlapping_assignments(self):
		make_shift_assignment(self.employee, self.shift, "2026-03-10", "2026-03-20")
		make_shift_assignment(self.employee, self.shift, "2026-04-01")
		make_shift_assignment(self.employee, self.shift, "2026-02-01", "2026-02-10", status="Inactive")

		for start_date, end_date in (
			("2026-03-05", "2026-03-10"),
			("2026-03-20", "2026-03-25"),
			("2026-03-05", "2026-03-25"),
			("2026-03-12", "2026-03-15"),
			("2026-03-15", None),
			("2026-04-05", "2026-04-10"),
		):
			with self.subTest(start_date=start_date, end_date=end_date):
				self.assertRaisesRegex(frappe.ValidationError, "already has Active Shift",
					self.new_assignment(start_date, end_date, self.employee).insert)

		self.new_assignment("2026-03-21", "2026-03-31", self.employee).insert()
		self.new_assignment("2026-02-01", "2026-02-10", self.employee).insert()
		self.new_assignment("2026-03-12", "2026-03-15", self.other_employee).insert()

	def test_overlapping_open_ended_assignments(self):
		make_shift_assignment(self.employee, self.shift, "2026-04-01")
		self.new_assignment("2026-03-01", "2026-03-31", self.employee).insert()

		make_shift_assignment(self.other_employee, self.shift, "2026-04-01", "2026-04-30")
		self.assertRaisesRegex(frappe.ValidationError, "already has Active Shift",
			self.new_assignment("2026-03-01", None, self.other_employee).insert)

	def test_overlapping_global_shifts(self):
		make_shift_assignment(None, self.shift, "2026-03-01", "2026-03-31", global_shift=1)

		self.assertRaisesRegex(frappe.ValidationError, "already a global Active Shift",
			self.new_assignment("2026-03-15", "2026-04-15", global_shift=1).insert)
		# an employee's own assignment can override the global one
		self.new_assignment("2026-03-15", "2026-04-15", self.employee).insert()

	def test_calendar_events(self):
		make_shift_assignment(self.employee, self.shift, "2026-03-02", "2026-03-04")
		make_shift_assignment(self.other_employee, self.shift, "2026-03-02", "2026-03-02")

		events = get_events("2026-03-01", "2026-03-31", filters=json.dumps([["Shift Assignment", "employee", "=", self.employee]]))
		self.assertEqual([(e["start_date"], e["end_date"]) for e in events], [
			(get_datetime(f"2026-03-0{d} 09:00"), get_datetime(f"2026-03-0{d} 17:00")) for d in (2, 3, 4)
		])
		self.assertEqual(events[0]["title"], f"test_shift_overlap@example.com: {self.shift}")
