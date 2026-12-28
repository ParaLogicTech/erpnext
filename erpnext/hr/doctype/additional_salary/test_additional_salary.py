# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

import erpnext
from erpnext.hr.doctype.additional_salary.additional_salary import get_additional_salary_component
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.salary_slip.test_salary_slip import (
	make_deduction_salary_component,
	make_earning_salary_component,
)


class TestAdditionalSalary(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_earning_salary_component(setup=True)
		make_deduction_salary_component(setup=True)

	def setUp(self):
		self.employee = make_employee("test_additional_salary@salary.com")
		frappe.db.set_value("Employee", self.employee, "date_of_joining", "2020-01-01")
		frappe.db.delete("Additional Salary", {"employee": self.employee})

	def test_validate(self):
		self.assertRaisesRegex(frappe.ValidationError, "less than zero",
			make_additional_salary, self.employee, "Basic Salary", -1, "2020-01-01")

		self.assertRaisesRegex(frappe.ValidationError, "joining date",
			make_additional_salary, self.employee, "Basic Salary", 100, "2019-12-31")

		frappe.db.set_value("Employee", self.employee, "date_of_joining", None)
		self.assertRaisesRegex(frappe.ValidationError, "Date of Joining",
			make_additional_salary, self.employee, "Basic Salary", 100, "2020-01-01")

	def test_duplicate(self):
		make_additional_salary(self.employee, "Basic Salary", 100, "2020-01-01", submit=False)
		make_additional_salary(self.employee, "Basic Salary", 100, "2020-01-01")

		self.assertRaisesRegex(frappe.ValidationError, "Additional Salary Component Exists",
			make_additional_salary, self.employee, "Basic Salary", 100, "2020-01-01", submit=False)

		make_additional_salary(self.employee, "Basic Salary", 200, "2020-01-01")
		make_additional_salary(self.employee, "HRA", 100, "2020-01-01")

	def test_get_additional_salary_component(self):
		make_additional_salary(self.employee, "Basic Salary", 100, "2020-03-01")
		make_additional_salary(self.employee, "Basic Salary", 200, "2020-03-31")
		make_additional_salary(self.employee, "Basic Salary", 50, "2020-03-15", overwrite=1)
		make_additional_salary(self.employee, "HRA", 10, "2020-03-15")
		make_additional_salary(self.employee, "Professional Tax", 20, "2020-03-15")

		# Drafts, cancelled and other periods are left out
		make_additional_salary(self.employee, "Basic Salary", 1000, "2020-03-15", submit=False)
		make_additional_salary(self.employee, "Basic Salary", 2000, "2020-03-15").cancel()
		make_additional_salary(self.employee, "Basic Salary", 3000, "2020-04-01")

		earnings = get_additional_salary_component(self.employee, "2020-03-01", "2020-03-31", "earnings")
		self.assertEqual([(d.struct_row.salary_component, d.amount, d.overwrite, d.type) for d in earnings], [
			("Basic Salary", 300, 0, "Earning"),
			("Basic Salary", 50, 1, "Earning"),
			("HRA", 10, 0, "Earning"),
		])
		self.assertEqual(earnings[0].struct_row.salary_component_abbr, "BS")
		self.assertEqual(earnings[0].struct_row.is_additional_component, 1)

		deductions = get_additional_salary_component(self.employee, "2020-03-01", "2020-03-31", "deductions")
		self.assertEqual([(d.struct_row.salary_component, d.amount, d.type) for d in deductions], [
			("Professional Tax", 20, "Deduction"),
		])


def make_additional_salary(employee, salary_component, amount, payroll_date, overwrite=0, submit=True):
	additional_salary = frappe.get_doc({
		"doctype": "Additional Salary",
		"employee": employee,
		"salary_component": salary_component,
		"amount": amount,
		"payroll_date": payroll_date,
		"overwrite_salary_structure_amount": overwrite,
		"company": erpnext.get_default_company(),
	})
	additional_salary.insert()
	if submit:
		additional_salary.submit()

	return additional_salary
