# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

import erpnext
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.salary_slip.test_salary_slip import make_earning_salary_component


class TestRetentionBonus(IntegrationTestCase):
	def setUp(self):
		make_earning_salary_component(setup=True)
		self.employee = make_employee("test_retention_bonus@salary.com")
		frappe.db.set_value("Employee", self.employee, {"date_of_joining": "2020-01-01", "status": "Active"})
		frappe.db.delete("Additional Salary", {"employee": self.employee})

	def test_validate(self):
		self.assertRaisesRegex(frappe.ValidationError, "past date",
			make_retention_bonus, self.employee, 100, add_days(nowdate(), -1))

		frappe.db.set_value("Employee", self.employee, "status", "Left")
		self.assertRaisesRegex(frappe.ValidationError, "left Employees",
			make_retention_bonus, self.employee, 100, nowdate())

	def test_additional_salary(self):
		payment_date = add_days(nowdate(), 30)
		first = make_retention_bonus(self.employee, 100, payment_date)
		additional_salary = frappe.get_doc("Additional Salary", first.additional_salary)
		self.assertEqual(additional_salary.docstatus, 1)
		self.assertEqual(additional_salary.amount, 100)
		self.assertEqual(str(additional_salary.payroll_date), payment_date)

		# Bonuses for the same component and date add to the same Additional Salary
		second = make_retention_bonus(self.employee, 50, payment_date)
		self.assertEqual(second.additional_salary, first.additional_salary)
		self.assertEqual(frappe.db.get_value("Additional Salary", first.additional_salary, "amount"), 150)

		second.cancel()
		self.assertFalse(second.additional_salary)
		self.assertEqual(frappe.db.get_value("Additional Salary", first.additional_salary, ["amount", "docstatus"]), (100, 1))

		first.cancel()
		self.assertEqual(frappe.db.get_value("Additional Salary", additional_salary.name, "docstatus"), 2)


def make_retention_bonus(employee, amount, payment_date, salary_component="Basic Salary"):
	retention_bonus = frappe.get_doc({
		"doctype": "Retention Bonus",
		"company": erpnext.get_default_company(),
		"employee": employee,
		"bonus_amount": amount,
		"bonus_payment_date": payment_date,
		"salary_component": salary_component,
	})
	retention_bonus.insert()
	retention_bonus.submit()

	return retention_bonus
