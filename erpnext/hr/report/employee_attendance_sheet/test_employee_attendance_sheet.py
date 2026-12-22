# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate

from erpnext.hr.report.employee_attendance_sheet.employee_attendance_sheet import (
	execute,
	get_attendance_status_abbr,
	is_in_employment_date,
	shift_ended,
)

LEAVE = "_Test Attendance Sheet Leave"
LWP = "_Test Attendance Sheet LWP"
HOLIDAY_LIST = "_Test Attendance Sheet Holidays"
FROM_DATE = "2026-11-02"
TO_DATE = "2026-11-10"


class TestEmployeeAttendanceSheet(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.hr.doctype.employee.test_employee import make_employee

		cls.employee = make_employee("test_attendance_sheet@example.com", company="_Test Company")
		for leave_type, values in [(LEAVE, {"abbr": "TL", "include_holiday": 1}), (LWP, {"abbr": "LW", "is_lwp": 1})]:
			if not frappe.db.exists("Leave Type", leave_type):
				frappe.get_doc({"doctype": "Leave Type", "leave_type_name": leave_type, **values}).insert()
		if not frappe.db.exists("Holiday List", HOLIDAY_LIST):
			frappe.get_doc({
				"doctype": "Holiday List", "holiday_list_name": HOLIDAY_LIST, "from_date": "2026-01-01", "to_date": "2026-12-31",
				"holidays": [{"holiday_date": "2026-11-08", "description": "Sunday"}, {"holiday_date": "2026-11-09", "description": "Holiday"}],
			}).insert()
		frappe.db.set_value("Employee", cls.employee, {"holiday_list": HOLIDAY_LIST, "leave_policy": None, "grade": None})

	def setUp(self):
		frappe.db.savepoint("before_test_attendance_sheet")
		self.addCleanup(frappe.db.rollback, save_point="before_test_attendance_sheet")
		# Employee caches outlive the rollback
		self.addCleanup(frappe.clear_document_cache, "Employee", self.employee)

	def test_attendance(self):
		mark(self.employee, "2026-11-02", "Present", late_entry=1)
		mark(self.employee, "2026-11-03", "Present", early_exit=1)
		mark(self.employee, "2026-11-04", "Absent")
		mark(self.employee, "2026-11-05", "Half Day")
		mark(self.employee, "2026-11-06", "On Leave", leave_type=LWP)
		mark(self.employee, "2026-11-07", "Half Day", leave_type=LEAVE)

		columns, data = run_report(self.employee)
		days, row = data
		self.assertEqual(days[f"date_{getdate(FROM_DATE)}"], "Mon")
		self.assertEqual([row[f"date_{getdate(f'2026-11-{day:02}')}"] for day in range(2, 11)], [">P", "P<", "A", "HD", "LW", "HD", "H", "H", ""])
		self.assertEqual(row[f"color_date_{getdate('2026-11-04')}"], "red")
		self.assertEqual(
			(row.total_present, row.total_late_entry, row.total_early_exit, row.total_absent, row.total_half_day, row.total_leave),
			(2, 1, 1, 1, 2, 1),
		)
		# Absent 1, Half Day without leave 0.5, Leave Without Pay 1
		self.assertEqual((row.total_lwp, row.total_deduction, row.total_late_deduction), (1, 2.5, 0))
		self.assertEqual((row[leave_fieldname(LWP)], row[leave_fieldname(LEAVE)]), (1, 0.5))

		leave_columns = [c for c in columns if c.get("leave_type")]
		self.assertEqual({(c["leave_type"], c["is_lwp"]) for c in leave_columns}, {(LWP, 1), (LEAVE, 0)})
		self.assertEqual(len([c for c in columns if c.get("date")]), 9)

	def test_leave_on_holiday(self):
		mark(self.employee, "2026-11-08", "On Leave", leave_type=LEAVE)
		mark(self.employee, "2026-11-09", "On Leave", leave_type=LWP)

		row = run_report(self.employee)[1][1]
		# A leave type that includes holidays counts them, others don't
		self.assertEqual((row.total_leave, row[leave_fieldname(LEAVE)], row.get(leave_fieldname(LWP), 0), row.total_lwp), (1, 1, 0, 0))

	def test_late_deductions(self):
		for day in (2, 3, 4):
			mark(self.employee, f"2026-11-{day:02}", "Present", late_entry=1)

		policy = frappe.get_doc({
			"doctype": "Leave Policy",
			"title": "_Test Attendance Sheet Policy",
			"late_deduction_policy": "No of Late Days as Leave Without Pay",
			"lwp_per_late_days": 3,
			"late_lwp_multiplier": 1,
			"leave_policy_details": [{"leave_type": LEAVE, "annual_allocation": 10}],
		}).insert()
		frappe.db.set_value("Employee", self.employee, "leave_policy", policy.name)
		frappe.clear_document_cache("Employee", self.employee)

		row = run_report(self.employee)[1][1]
		self.assertEqual((row.total_late_entry, row.total_late_deduction, row.total_deduction), (3, 1, 1))

		# A late deduction taken from a paid leave isn't deducted
		frappe.get_doc({
			"doctype": "Leave Ledger Entry", "employee": self.employee, "leave_type": LEAVE, "leaves": -0.5,
			"from_date": "2026-11-04", "to_date": "2026-11-04", "is_late_deduction": 1, "docstatus": 1,
			"transaction_type": "Leave Application", "company": "_Test Company",
		}).db_insert()
		row = run_report(self.employee)[1][1]
		self.assertEqual((row[leave_fieldname(LEAVE)], row.total_late_deduction, row.total_deduction), (0.5, 0.5, 0.5))

	def test_validations_and_helpers(self):
		self.assertEqual(run_report(self.employee), (run_report(self.employee)[0], []))
		self.assertRaises(frappe.ValidationError, execute, {"from_date": TO_DATE, "to_date": FROM_DATE, "company": "_Test Company"})
		self.assertRaises(frappe.ValidationError, execute, {"from_date": FROM_DATE, "to_date": TO_DATE})

		self.assertEqual(get_attendance_status_abbr("On Leave"), "L")
		self.assertEqual(get_attendance_status_abbr("Present", late_entry=1, early_exit=1), ">P<")
		self.assertEqual(get_attendance_status_abbr(None), "")
		self.assertFalse(shift_ended(None))

		employee = frappe._dict({"date_of_joining": "2026-01-01", "relieving_date": "2026-06-30"})
		self.assertEqual([is_in_employment_date(d, employee) for d in (None, "2025-12-31", "2026-03-01", "2026-07-01")], [False, False, True, False])


def mark(employee, attendance_date, status, leave_type=None, late_entry=0, early_exit=0):
	# Inserted as they are: leave attendance is otherwise made from a Leave Application
	frappe.get_doc({
		"doctype": "Attendance", "employee": employee, "attendance_date": attendance_date, "status": status,
		"leave_type": leave_type, "late_entry": late_entry, "early_exit": early_exit, "company": "_Test Company",
		"docstatus": 1,
	}).db_insert()


def run_report(employee):
	return execute({"company": "_Test Company", "employee": employee, "from_date": FROM_DATE, "to_date": TO_DATE})


def leave_fieldname(leave_type):
	return "leave_" + frappe.scrub(leave_type)
