# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import nowdate

from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.employee_benefit_application.employee_benefit_application import (
	get_max_benefits_remaining,
	get_max_benefits_remaining_for_form,
)
from erpnext.tests.utils import get_user_without_roles


class TestEmployeeBenefitApplication(FrappeTestCase):
	def test_get_max_benefits_remaining_needs_read_permission(self):
		employee = make_employee("test_benefit_employee@example.com")

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_max_benefits_remaining_for_form, employee, nowdate(), "_Test Payroll Period")
		frappe.set_user("Administrator")
