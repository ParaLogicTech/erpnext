# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.hr.report.department_analytics.department_analytics import execute


class TestDepartmentAnalytics(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_department_analytics")
		self.addCleanup(frappe.db.rollback, save_point="before_test_department_analytics")

		self.department = frappe.get_doc({"doctype": "Department", "department_name": "_Test Analytics Department",
			"company": "_Test Company"}).insert().name
		self.employee = make_employee("_Test Analytics Employee", department=self.department)
		self.other_employee = make_employee("_Test Analytics Other Employee")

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


def make_employee(first_name, **kwargs):
	# Without a user: creating one can send a welcome email, which commits
	return frappe.get_doc({
		"doctype": "Employee",
		"naming_series": "EMP-",
		"first_name": first_name,
		"company": "_Test Company",
		"date_of_birth": "1990-05-08",
		"date_of_joining": "2013-01-01",
		"gender": "Female",
		"status": "Active",
		**kwargs,
	}).insert().name
