# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_months, today

import erpnext
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.leave_application.leave_application import get_leave_balance_on
from erpnext.tests.utils import get_user_without_roles

test_dependencies = ["Employee", "Leave Type", "Leave Policy"]


class TestLeavePeriod(IntegrationTestCase):
	def setUp(self):
		frappe.db.sql("delete from `tabLeave Period`")

	def test_leave_grant(self):
		leave_type = "_Test Leave Type"

		# create the leave policy
		leave_policy = frappe.get_doc({
			"doctype": "Leave Policy",
			"leave_policy_details": [{
				"leave_type": leave_type,
				"annual_allocation": 20,
			}],
		}).insert()
		leave_policy.submit()

		# create employee and assign the leave period
		employee = "test_leave_period@employee.com"
		employee_doc_name = make_employee(employee)
		frappe.db.set_value("Employee", employee_doc_name, "leave_policy", leave_policy.name)

		# clear the already allocated leave
		frappe.db.sql("""delete from `tabLeave Allocation` where employee=%s""", "test_leave_period@employee.com")

		# create the leave period
		leave_period = create_leave_period(add_months(today(), -3), add_months(today(), 3))

		# test leave_allocation
		leave_period.grant_leave_allocation(employee=employee_doc_name)
		self.assertEqual(get_leave_balance_on(employee_doc_name, leave_type, today()), 20)

	def test_grant_leave_allocation_permission(self):
		leave_period = create_leave_period(add_months(today(), -3), add_months(today(), 3))
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, leave_period.grant_leave_allocation)


def create_leave_period(from_date, to_date, company=None):
	# Leave periods of a company can't overlap: reuse one that covers these dates, e.g. from another test
	leave_period = frappe.db.get_value("Leave Period", {
		"company": company or erpnext.get_default_company(),
		"from_date": ["<=", from_date],
		"to_date": [">=", to_date],
		"is_active": 1,
	}, "name")
	if leave_period:
		return frappe.get_doc("Leave Period", leave_period)

	leave_period = frappe.get_doc({
		"doctype": "Leave Period",
		"company": company or erpnext.get_default_company(),
		"from_date": from_date,
		"to_date": to_date,
		"is_active": 1,
	}).insert()
	return leave_period
