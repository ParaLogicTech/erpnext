# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from datetime import date

import frappe
from frappe.tests.utils import FrappeTestCase


class TestAttendanceRequest(FrappeTestCase):
	def setUp(self):
		for doctype in ["Attendance Request", "Attendance"]:
			frappe.db.sql("delete from `tab{doctype}`".format(doctype=doctype))

	def test_attendance_request(self):
		# attendance can't be marked for future dates
		last_year = date.today().year - 1
		employee = get_employee()
		attendance_request = frappe.new_doc("Attendance Request")
		attendance_request.employee = employee.name
		attendance_request.from_date = date(last_year, 1, 1)
		attendance_request.to_date = date(last_year, 1, 2)
		attendance_request.reason = "Work From Home"
		attendance_request.company = "_Test Company"
		attendance_request.insert()
		attendance_request.submit()
		attendance = frappe.get_doc("Attendance", {
			"employee": employee.name,
			"attendance_date": date(last_year, 1, 1),
			"docstatus": 1,
		})
		self.assertEqual(attendance.status, "Present")
		attendance_request.cancel()
		attendance.reload()
		self.assertEqual(attendance.docstatus, 2)


def get_employee():
	return frappe.get_doc("Employee", "_T-Employee-00001")
