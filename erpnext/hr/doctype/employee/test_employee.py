# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from unittest.mock import patch

import frappe
import frappe.utils
from frappe.tests import IntegrationTestCase

import erpnext
from erpnext.hr.doctype.employee.employee import EmployeeLeftValidationError
from erpnext.hr.doctype.leave_application.leave_application import get_leave_details
from erpnext.hr.utils import get_employee_field_property

test_records = frappe.get_test_records("Employee")


class TestEmployee(IntegrationTestCase):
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


class TestEmployeeRecord(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.employee = make_employee("test_employee_record@example.com", company="_Test Company")
		cls.manager = make_employee("test_employee_manager@example.com", company="_Test Company")

	def setUp(self):
		frappe.db.savepoint("before_test_employee_record")
		self.addCleanup(frappe.db.rollback, save_point="before_test_employee_record")

	def new_employee(self, **kwargs):
		return frappe.get_doc({
			"doctype": "Employee", "first_name": "_Test", "middle_name": " Named ", "last_name": "Employee",
			"gender": "Female", "date_of_birth": "1990-05-01", "date_of_joining": "2020-01-01", "company": "_Test Company",
			"status": "Active", "naming_series": "EMP-", **kwargs,
		})

	def test_naming(self):
		self.addCleanup(frappe.db.set_single_value, "HR Settings", "emp_created_by",
			frappe.db.get_single_value("HR Settings", "emp_created_by"))

		frappe.db.set_single_value("HR Settings", "emp_created_by", "Full Name")
		employee = self.new_employee().insert()
		self.assertEqual((employee.name, employee.employee), ("_Test Named Employee", "_Test Named Employee"))

		frappe.db.set_single_value("HR Settings", "emp_created_by", "Employee Number")
		self.assertEqual(self.new_employee(employee_number="_T-EMP-NO-1").insert().name, "_T-EMP-NO-1")

		frappe.db.set_single_value("HR Settings", "emp_created_by", "Naming Series")
		self.assertTrue(self.new_employee().insert().name.startswith("EMP-"))

		frappe.db.set_single_value("HR Settings", "emp_created_by", "")
		self.assertRaisesRegex(frappe.ValidationError, "Employee Naming System", self.new_employee().insert)

	def test_dates(self):
		future = frappe.utils.add_days(frappe.utils.nowdate(), 1)
		for dates, message in [
			({"date_of_birth": future}, "Date of Birth cannot be greater than today"),
			({"date_of_birth": "2020-01-01"}, "Date of Joining must be greater than Date of Birth"),
			({"date_of_retirement": "2019-12-31"}, "Date of Retirement must be greater"),
			({"relieving_date": "2020-01-01"}, "Relieving Date must be greater"),
			({"contract_end_date": "2019-06-01"}, "Contract End Date must be greater"),
		]:
			with self.subTest(dates=dates):
				self.assertRaisesRegex(frappe.ValidationError, message, self.new_employee(**dates).insert)

	def test_retirement_date(self):
		from erpnext.hr.doctype.employee.employee import get_retirement_date

		frappe.db.set_single_value("HR Settings", "retirement_age", 58)
		self.assertEqual(get_retirement_date("1990-05-01"), {"date_of_retirement": "2048-05-01"})
		self.assertEqual(get_retirement_date(None), {})

	def test_user(self):
		from erpnext.hr.doctype.employee.employee import EmployeeUserDisabledError

		employee = frappe.get_doc("Employee", self.employee)
		self.assertRaisesRegex(frappe.ValidationError, "cannot report to", setattr_and_save, employee,
			reports_to=employee.name)
		employee.reload()

		# a user can belong to one active employee
		employee.user_id = "test_employee_manager@example.com"
		self.assertRaises(frappe.DuplicateEntryError, employee.save)
		employee.reload()

		frappe.db.set_value("User", "test_employee_record@example.com", "enabled", 0)
		employee.first_name = "_Test Renamed"
		self.assertRaises(EmployeeUserDisabledError, employee.save)

	def test_user_permissions_follow_user(self):
		def permissions(user):
			return set(frappe.get_all("User Permission", {"user": user}, ["allow", "for_value"], as_list=True))

		employee = frappe.get_doc("Employee", self.employee)
		employee.create_user_permission = 1
		employee.branch = "_Test Branch"
		if not frappe.db.exists("Branch", "_Test Branch"):
			frappe.get_doc({"doctype": "Branch", "branch": "_Test Branch"}).insert()
		employee.save()
		self.assertTrue({("Employee", employee.name), ("Company", "_Test Company"), ("Branch", "_Test Branch")}
			<= permissions(employee.user_id))

		# moving the employee to another user moves the permissions
		old_user = employee.user_id
		frappe.get_doc({
			"doctype": "User", "email": "test_employee_new_user@example.com", "first_name": "New", "send_welcome_email": 0,
		}).insert()
		employee.user_id = "test_employee_new_user@example.com"
		employee.save()
		self.assertFalse(permissions(old_user) & {("Employee", employee.name), ("Branch", "_Test Branch")})
		self.assertIn(("Employee", employee.name), permissions(employee.user_id))

	def test_create_user(self):
		from erpnext.hr.doctype.employee.employee import create_user

		employee = self.new_employee(first_name="_Test", middle_name="Middle", last_name="Long Last").insert()
		# sending the welcome email commits, which would end the test's savepoint
		with patch("frappe.core.doctype.user.user.User.send_welcome_mail_to_user") as send_welcome_mail:
			user = frappe.get_doc("User", create_user(employee.name, email="test_employee_created@example.com"))
		send_welcome_mail.assert_called_once()
		self.assertEqual((user.email, user.first_name, user.middle_name, user.last_name, str(user.birth_date)),
			("test_employee_created@example.com", "_Test", "Middle", "Long Last", "1990-05-01"))

		# only for those who can link it to the employee
		frappe.set_user("test_employee_record@example.com")
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertRaises(frappe.PermissionError, create_user, employee.name, email="test_employee_created_2@example.com")

	def test_tree(self):
		from erpnext.hr.doctype.employee.employee import get_children

		frappe.db.set_value("Employee", self.employee, "reports_to", self.manager)
		roots = {d.value: d.expandable for d in get_children("Employee", company="_Test Company", is_root=True)}
		self.assertEqual(roots.get(self.manager), 1)
		self.assertNotIn(self.employee, roots)

		children = get_children("Employee", parent=self.manager, company="_Test Company")
		self.assertEqual([(d.value, d.expandable) for d in children], [(self.employee, 0)])

	def test_employee_from_user(self):
		from erpnext.hr.doctype.employee.employee import get_employee_from_user

		self.assertEqual(get_employee_from_user("test_employee_record@example.com"), self.employee)
		self.assertIsNone(get_employee_from_user("Guest"))

		frappe.local.cache.pop("get_employee_from_user", None)
		frappe.db.set_value("Employee", self.employee, {"status": "Left", "relieving_date": "2026-01-01"})
		self.assertIsNone(get_employee_from_user("test_employee_record@example.com"))

	def test_holiday_map(self):
		from erpnext.hr.doctype.employee.employee import get_holiday_map_for_employees
		from erpnext.hr.doctype.holiday_list.test_holiday_list import make_holiday_list

		own = make_holiday_list("_Test Employee Holidays", "2026-01-01", "2026-12-31",
			[{"holiday_date": "2026-03-23", "description": "Own"}, {"holiday_date": "2026-08-14", "description": "Own"}])
		frappe.db.set_value("Employee", self.employee, "holiday_list", own.name)
		company_list = frappe.get_cached_value("Company", "_Test Company", "default_holiday_list")

		holidays = get_holiday_map_for_employees([self.employee, self.manager], "2026-01-01", "2026-06-30")
		self.assertEqual([str(d) for d in holidays[self.employee]], ["2026-03-23"])
		# the company's holidays for the other one
		self.assertEqual(len(holidays[self.manager]), frappe.db.count("Holiday", {
			"parent": company_list, "holiday_date": ["between", ["2026-01-01", "2026-06-30"]]}))
		self.assertEqual(get_holiday_map_for_employees([]), {})


def setattr_and_save(doc, **values):
	doc.update(values)
	doc.save()
