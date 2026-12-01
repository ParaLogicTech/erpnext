# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.report.department_analytics.department_analytics import execute


class TestDepartmentAnalytics(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_department_analytics")
		self.addCleanup(frappe.db.rollback, save_point="before_test_department_analytics")

		self.department = frappe.get_doc({"doctype": "Department", "department_name": "_Test Analytics Department",
			"company": "_Test Company"}).insert().name
		self.employee = make_employee("test_department_analytics@example.com", company="_Test Company")
		frappe.db.set_value("Employee", self.employee, "department", self.department)
		self.other_employee = make_employee("test_department_analytics_other@example.com", company="_Test Company")

	def test_employees_of_department(self):
		_columns, data, _message, chart = execute({"company": "_Test Company", "department": self.department})
		self.assertEqual([(row[0], row[4], row[7]) for row in data], [(self.employee, self.department, "_Test Company")])

		# Labels are the department query's rows
		self.assertIn([self.department], chart["data"]["labels"])

	def test_employees_of_company(self):
		employees = [row[0] for row in execute({"company": "_Test Company"})[1]]
		self.assertIn(self.employee, employees)
		self.assertIn(self.other_employee, employees)

		employees = [row[0] for row in execute({"company": "_Test Company 1"})[1]]
		self.assertNotIn(self.employee, employees)
