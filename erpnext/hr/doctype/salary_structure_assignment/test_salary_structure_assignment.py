# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

import erpnext
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.salary_structure.test_salary_structure import make_salary_structure
from erpnext.hr.doctype.salary_structure_assignment.salary_structure_assignment import (
	DuplicateAssignment,
	get_assigned_salary_structure,
	get_salary_structure_assignment,
)


class TestSalaryStructureAssignment(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.salary_structure = make_salary_structure("_Test Assignment Salary Structure", "Monthly").name
		cls.other_salary_structure = make_salary_structure("_Test Assignment Salary Structure 2", "Monthly").name

	def setUp(self):
		self.employee = make_employee("test_assignment@salary.com")
		frappe.db.set_value("Employee", self.employee, {"date_of_joining": "2020-01-01", "relieving_date": None})
		frappe.db.delete("Salary Structure Assignment", {"employee": self.employee})

	def test_joining_date_required(self):
		frappe.db.set_value("Employee", self.employee, "date_of_joining", None)
		self.assertRaisesRegex(frappe.ValidationError, "Date of Joining",
			make_assignment, self.employee, self.salary_structure, "2020-01-01")

	def test_from_date_within_employment(self):
		self.assertRaisesRegex(frappe.ValidationError, "cannot be before employee's joining Date",
			make_assignment, self.employee, self.salary_structure, "2019-12-31")

		frappe.db.set_value("Employee", self.employee, "relieving_date", "2021-12-31")
		self.assertRaisesRegex(frappe.ValidationError, "cannot be after employee's relieving Date",
			make_assignment, self.employee, self.salary_structure, "2022-01-01")

		# Old employees' assignments are migrated with this flag
		assignment = make_assignment(self.employee, self.salary_structure, "2022-01-01", submit=False, old_employee=True)
		self.assertTrue(assignment.name)

	def test_duplicate_assignment(self):
		make_assignment(self.employee, self.salary_structure, "2020-01-01", submit=False)
		make_assignment(self.employee, self.salary_structure, "2020-01-01")

		self.assertRaises(DuplicateAssignment,
			make_assignment, self.employee, self.other_salary_structure, "2020-01-01", submit=False)

		make_assignment(self.employee, self.other_salary_structure, "2020-01-02")

	def test_assigned_salary_structure(self):
		first = make_assignment(self.employee, self.salary_structure, "2020-01-01")
		make_assignment(self.employee, self.other_salary_structure, "2021-01-01")
		make_assignment(self.employee, self.salary_structure, "2022-01-01", submit=False)
		cancelled = make_assignment(self.employee, self.salary_structure, "2023-01-01")
		cancelled.cancel()

		self.assertIsNone(get_assigned_salary_structure(self.employee, "2019-12-31"))
		self.assertEqual(get_assigned_salary_structure(self.employee, "2020-06-01"), self.salary_structure)
		self.assertEqual(get_assigned_salary_structure(self.employee, "2021-01-01"), self.other_salary_structure)
		self.assertEqual(get_assigned_salary_structure(self.employee, "2024-01-01"), self.other_salary_structure)
		self.assertIsNone(get_assigned_salary_structure(self.employee, None))

		self.assertEqual(get_salary_structure_assignment(self.employee, self.salary_structure, "2024-01-01"), first.name)
		self.assertIsNone(get_salary_structure_assignment(self.employee, self.other_salary_structure, "2020-12-31"))


def make_assignment(employee, salary_structure, from_date, submit=True, old_employee=False):
	assignment = frappe.get_doc({
		"doctype": "Salary Structure Assignment",
		"employee": employee,
		"salary_structure": salary_structure,
		"from_date": from_date,
		"company": erpnext.get_default_company(),
		"base": 50000,
	})
	assignment.flags.old_employee = old_employee
	assignment.insert()
	if submit:
		assignment.submit()

	return assignment
