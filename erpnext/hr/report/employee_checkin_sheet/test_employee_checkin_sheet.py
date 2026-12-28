# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import format_time, getdate

from erpnext.hr.report.employee_checkin_sheet.employee_checkin_sheet import execute

SHIFT = "_Test Checkin Sheet Shift"
LEAVE = "_Test Checkin Sheet Leave"
LWP = "_Test Checkin Sheet LWP"
HOLIDAY_LIST = "_Test Checkin Sheet Holidays"
FROM_DATE = "2026-11-02"
TO_DATE = "2026-11-10"


class TestEmployeeCheckinSheet(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.hr.doctype.employee.test_employee import make_employee

		cls.employee = make_employee("test_checkin_sheet@example.com", company="_Test Company")
		for leave_type, values in [(LEAVE, {"abbr": "CL", "include_holiday": 1}), (LWP, {"abbr": "CW", "is_lwp": 1})]:
			if not frappe.db.exists("Leave Type", leave_type):
				frappe.get_doc({"doctype": "Leave Type", "leave_type_name": leave_type, **values}).insert()
		if not frappe.db.exists("Holiday List", HOLIDAY_LIST):
			frappe.get_doc({
				"doctype": "Holiday List", "holiday_list_name": HOLIDAY_LIST, "from_date": "2026-01-01", "to_date": "2026-12-31",
				"holidays": [{"holiday_date": "2026-11-08", "description": "Sunday"}, {"holiday_date": "2026-11-09", "description": "Founders Day"}],
			}).insert()
		if not frappe.db.exists("Shift Type", SHIFT):
			frappe.get_doc({
				"doctype": "Shift Type", "name": SHIFT, "start_time": "09:00:00", "end_time": "17:00:00", "break_hours": 1,
				"enable_entry_grace_period": 1, "late_entry_grace_period": 15,
				"enable_exit_grace_period": 1, "early_exit_grace_period": 15,
				"determine_check_in_and_check_out": "Alternating entries as IN and OUT during the same shift",
				"working_hours_calculation_based_on": "First Check-in and Last Check-out",
				"last_sync_of_checkin": "2026-11-20 00:00:00",
			}).insert()
		frappe.db.set_value("Employee", cls.employee, {"holiday_list": HOLIDAY_LIST, "leave_policy": None, "grade": None})

	def setUp(self):
		frappe.db.savepoint("before_test_checkin_sheet")
		self.addCleanup(frappe.db.rollback, save_point="before_test_checkin_sheet")
		self.addCleanup(frappe.clear_document_cache, "Employee", self.employee)

	def test_checkins_and_attendance(self):
		# Late in, early out
		checkin(self.employee, "2026-11-03 09:30:00", "IN")
		checkin(self.employee, "2026-11-03 16:30:00", "OUT")
		mark(self.employee, "2026-11-04", "Present", working_hours=8, break_hours=1, available_hours=7, remarks="Office")
		mark(self.employee, "2026-11-05", "Absent")

		columns, data, _message, _chart, summary = run_report(self.employee)
		rows = {str(d.date): d for d in data}
		self.assertEqual(len(data), 9)

		row = rows["2026-11-03"]
		self.assertEqual((row.shift_type, row.time_in, row.time_out, row.shift_start_fmt, row.shift_end_fmt), (
			SHIFT, format_time("09:30:00"), format_time("16:30:00"), "09:00 AM", "05:00 PM",
		))
		self.assertEqual((row.attendance_status, row.attendance_abbr, row.attendance_marked, row.attendance_color), ("Present", ">P<", 0, "green"))
		self.assertEqual((row.working_hours, row.break_hours, row.available_hours, row.late_entry_hours, row.early_exit_hours), (7, 1, 6, 0.5, 0.5))

		row = rows["2026-11-04"]
		self.assertEqual((row.attendance_status, row.attendance_marked, row.remarks, row.working_hours), ("Present", 1, "Office", 8))
		self.assertEqual((rows["2026-11-05"].attendance_status, rows["2026-11-05"].working_hours), ("Absent", None))
		self.assertEqual((rows["2026-11-09"].attendance_status, rows["2026-11-09"].remarks), ("Holiday", "Founders Day"))
		self.assertIsNone(rows["2026-11-10"].attendance_status)

		totals = columns[0]["totals"]
		self.assertEqual(
			(totals.total_present, totals.total_absent, totals.total_holiday, totals.total_late_entry, totals.total_early_exit),
			(2, 1, 2, 1, 1),
		)
		self.assertEqual((totals.total_working_hours, totals.total_break_hours, totals.total_available_hours), (15, 2, 13))
		self.assertEqual((totals.total_late_entry_hours, totals.total_early_exit_hours, totals.total_deduction, totals.total_net_present), (0.5, 0.5, 1, 4))
		self.assertEqual({d["label"]: d["value"] for d in summary}["Absent"], 1)

		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("time_in", fieldnames)
		self.assertNotIn("employee", fieldnames)

		# Every check-in in its own column, for all employees
		columns, data = execute(filters(show_all_checkins=1))[:2]
		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("checkin_time_2", fieldnames)
		self.assertIn("employee", fieldnames)
		self.assertEqual([d.checkin_time_2 for d in data if d.employee == self.employee and str(d.date) == "2026-11-03"], [format_time("16:30:00")])

	def test_leaves(self):
		mark(self.employee, "2026-11-04", "Half Day")
		mark(self.employee, "2026-11-05", "On Leave", leave_type=LWP)
		mark(self.employee, "2026-11-06", "Half Day", leave_type=LWP)

		totals = run_report(self.employee)[0][0]["totals"]
		self.assertEqual((totals.total_half_day, totals.total_leave, totals.total_lwp), (2, 1, 1.5))
		# Half Day without leave 0.5, Leave Without Pay 1.5
		self.assertEqual(totals.total_deduction, 2)

	def test_leave_on_holiday(self):
		mark(self.employee, "2026-11-08", "On Leave", leave_type=LEAVE)
		mark(self.employee, "2026-11-09", "On Leave", leave_type=LWP)

		totals = run_report(self.employee)[0][0]["totals"]
		# A leave type that includes holidays counts them, others don't
		self.assertEqual((totals.total_leave, totals.total_lwp, totals.total_deduction), (1, 0, 0))

	def test_late_deductions(self):
		for day in (2, 3, 4):
			mark(self.employee, f"2026-11-{day:02}", "Present", late_entry=1)

		policy = frappe.get_doc({
			"doctype": "Leave Policy",
			"title": "_Test Checkin Sheet Policy",
			"late_deduction_policy": "No of Late Days as Leave Without Pay",
			"lwp_per_late_days": 3,
			"late_lwp_multiplier": 1,
			"leave_policy_details": [{"leave_type": LEAVE, "annual_allocation": 10}],
		}).insert()
		frappe.db.set_value("Employee", self.employee, "leave_policy", policy.name)
		frappe.clear_document_cache("Employee", self.employee)

		frappe.get_doc({
			"doctype": "Leave Ledger Entry", "employee": self.employee, "leave_type": LEAVE, "leaves": -0.5,
			"from_date": "2026-11-04", "to_date": "2026-11-04", "is_late_deduction": 1, "docstatus": 1,
			"transaction_type": "Leave Application", "company": "_Test Company",
		}).db_insert()

		totals = run_report(self.employee)[0][0]["totals"]
		# 1 day without pay for 3 late days, half of it taken from a paid leave
		self.assertEqual((totals.total_late_entry, totals.total_late_deduction, totals.total_deduction), (3, 0.5, 0.5))

	def test_validations(self):
		self.assertRaises(frappe.ValidationError, execute, {"from_date": TO_DATE, "to_date": FROM_DATE, "company": "_Test Company"})
		self.assertRaises(frappe.ValidationError, execute, {"from_date": FROM_DATE, "to_date": TO_DATE})
		# Without an employee there are no totals
		self.assertIsNone(execute(filters())[4])


def checkin(employee, time, log_type):
	date = getdate(time)
	frappe.get_doc({
		"doctype": "Employee Checkin", "employee": employee, "time": time, "log_type": log_type, "shift": SHIFT,
		"shift_start": f"{date} 09:00:00", "shift_end": f"{date} 17:00:00",
		"shift_actual_start": f"{date} 08:00:00", "shift_actual_end": f"{date} 18:00:00",
	}).db_insert()


def mark(employee, attendance_date, status, leave_type=None, late_entry=0, early_exit=0, **values):
	# Inserted as they are: leave attendance is otherwise made from a Leave Application
	frappe.get_doc({
		"doctype": "Attendance", "employee": employee, "attendance_date": attendance_date, "status": status,
		"leave_type": leave_type, "late_entry": late_entry, "early_exit": early_exit, "company": "_Test Company",
		"docstatus": 1, **values,
	}).db_insert()


def filters(**values):
	return {"company": "_Test Company", "from_date": FROM_DATE, "to_date": TO_DATE, **values}


def run_report(employee):
	return execute(filters(employee=employee))
