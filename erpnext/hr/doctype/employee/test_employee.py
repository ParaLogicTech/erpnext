# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
import frappe.utils
from frappe.tests.utils import FrappeTestCase

import erpnext
from erpnext.hr.doctype.employee.employee import EmployeeLeftValidationError
from erpnext.hr.doctype.leave_application.leave_application import get_leave_details
from erpnext.hr.utils import get_employee_field_property

test_records = frappe.get_test_records("Employee")


class TestEmployee(FrappeTestCase):
	def test_birthday_reminders(self):
		employee = frappe.get_doc("Employee", frappe.db.sql_list("select name from tabEmployee where status = 'Active' limit 1")[0])
		employee.date_of_birth = "1992" + frappe.utils.nowdate()[4:]
		employee.company_email = "test@example.com"
		employee.save()

		from erpnext.hr.doctype.employee.employee import get_employees_who_have_birthday_today

		self.assertTrue(employee.name in get_employees_who_have_birthday_today())

	def test_employee_status_left(self):
		employee1 = make_employee("test_employee_1@company.com")
		employee2 = make_employee("test_employee_2@company.com")
		employee1_doc = frappe.get_doc("Employee", employee1)
		employee2_doc = frappe.get_doc("Employee", employee2)
		employee2_doc.reload()
		employee2_doc.reports_to = employee1_doc.name
		employee2_doc.save()
		employee1_doc.reload()
		employee1_doc.status = "Left"
		self.assertRaises(EmployeeLeftValidationError, employee1_doc.save)

	def test_employee_data_needs_employee_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		user = "test_employee_self@company.com"
		own = make_employee(user)
		other = make_employee("test_employee_other@company.com")
		frappe.get_doc("User", user).add_roles("Employee")

		# The user permission made for the employee limits them to their own record
		frappe.set_user(user)
		self.assertEqual(get_employee_field_property(own, "first_name")["value"], user)
		get_leave_details(own, frappe.utils.nowdate())
		self.assertRaises(frappe.PermissionError, get_employee_field_property, other, "first_name")
		self.assertRaises(frappe.PermissionError, get_leave_details, other, frappe.utils.nowdate())


def make_employee(user, company=None):
	if not frappe.db.get_value("User", user):
		frappe.get_doc({
			"doctype": "User",
			"email": user,
			"first_name": user,
			"new_password": "password",
			"roles": [{"doctype": "Has Role", "role": "Employee"}],
		}).insert()

	if not frappe.db.get_value("Employee", {"user_id": user, "company": company or erpnext.get_default_company()}):
		employee = frappe.get_doc({
			"doctype": "Employee",
			"naming_series": "EMP-",
			"first_name": user,
			"company": company or erpnext.get_default_company(),
			"user_id": user,
			"date_of_birth": "1990-05-08",
			"date_of_joining": "2013-01-01",
			"department": frappe.get_all("Department", fields="name")[0].name,
			"gender": "Female",
			"company_email": user,
			"prefered_contact_email": "Company Email",
			"prefered_email": user,
			"status": "Active",
			"employment_type": "Intern",
		}).insert()
		return employee.name
	else:
		return frappe.get_value("Employee", {"employee_name": user}, "name")
