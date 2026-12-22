# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.salary_slip.test_salary_slip import make_earning_salary_component


class TestEmployeeIncentive(IntegrationTestCase):
	def setUp(self):
		make_earning_salary_component(setup=True)
		self.employee = make_employee("test_incentive@salary.com")
		frappe.db.set_value("Employee", self.employee, "date_of_joining", "2020-01-01")
		frappe.db.delete("Additional Salary", {"employee": self.employee})

	def test_additional_salary(self):
		first = make_incentive(self.employee, 100, "2020-03-15")
		additional_salary = frappe.get_doc("Additional Salary", first.additional_salary)
		self.assertEqual(additional_salary.docstatus, 1)
		self.assertEqual(additional_salary.amount, 100)
		self.assertEqual(additional_salary.salary_component, "Basic Salary")
		self.assertEqual(str(additional_salary.payroll_date), "2020-03-15")

		# Incentives for the same component and date add to the same Additional Salary
		second = make_incentive(self.employee, 50, "2020-03-15")
		self.assertEqual(second.additional_salary, first.additional_salary)
		self.assertEqual(frappe.db.get_value("Additional Salary", first.additional_salary, "amount"), 150)

		other_date = make_incentive(self.employee, 25, "2020-03-16")
		self.assertNotEqual(other_date.additional_salary, first.additional_salary)

		second.cancel()
		self.assertFalse(second.additional_salary)
		self.assertEqual(frappe.db.get_value("Additional Salary", first.additional_salary, ["amount", "docstatus"]), (100, 1))

		first.cancel()
		self.assertEqual(frappe.db.get_value("Additional Salary", additional_salary.name, "docstatus"), 2)


def make_incentive(employee, amount, payroll_date, salary_component="Basic Salary"):
	incentive = frappe.get_doc({
		"doctype": "Employee Incentive",
		"employee": employee,
		"incentive_amount": amount,
		"payroll_date": payroll_date,
		"salary_component": salary_component,
	})
	incentive.insert()
	incentive.submit()

	return incentive
