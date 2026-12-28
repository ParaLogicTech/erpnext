import frappe
from frappe.tests import IntegrationTestCase

from erpnext.hr.report.employee_leave_balance_summary.employee_leave_balance_summary import execute

USER = "test_leave_balance_summary@example.com"
LEAVE_TYPE = "_Test Leave Balance Summary Type"


class TestEmployeeLeaveBalanceSummary(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.hr.doctype.employee.test_employee import make_employee
		from erpnext.hr.doctype.leave_allocation.test_leave_allocation import create_leave_allocation
		from erpnext.hr.doctype.leave_application.test_leave_application import make_leave_application
		from erpnext.hr.doctype.leave_type.test_leave_type import create_leave_type

		cls.employee = make_employee(USER, company="_Test Company")
		create_leave_type(leave_type_name=LEAVE_TYPE, include_holiday=1).save()
		create_leave_allocation(employee=cls.employee, employee_name=USER, leave_type=LEAVE_TYPE,
			from_date="2026-01-01", to_date="2026-06-30", new_leaves_allocated=10).submit()
		make_leave_application(cls.employee, LEAVE_TYPE, "2026-02-02", "2026-02-04")

		department = frappe.get_doc({"doctype": "Department", "department_name": "_Test Leave Balance Summary Team",
			"company": "_Test Company", "parent_department": "All Departments"})
		department.append("leave_approvers", {"approver": "test1@example.com"})
		cls.department = department.insert().name
		frappe.db.set_value("Employee", cls.employee, "department", cls.department)

	def setUp(self):
		frappe.db.savepoint("before_test_employee_leave_balance_summary")
		self.addCleanup(frappe.db.rollback, save_point="before_test_employee_leave_balance_summary")

	def get_row(self, user="Administrator", **filters):
		frappe.set_user(user)
		try:
			data = execute(frappe._dict({"company": "_Test Company", "from_date": "2026-01-01", "to_date": "2026-05-31",
				**filters}))[1]
		finally:
			frappe.set_user("Administrator")

		start = data.index({"leave_type": LEAVE_TYPE})
		end = next((i for i in range(start + 1, len(data)) if "leave_type" in data[i]), len(data))
		return next((row for row in data[start + 1:end] if row.employee == self.employee), None)

	def test_balance(self):
		row = self.get_row()
		self.assertEqual(
			(row.opening_balance, row.new_allocation, row.leaves_taken, row.expired_leaves, row.closing_balance),
			(0, 10, 3, 0, 7))

	def test_filters(self):
		self.assertIsNotNone(self.get_row(employee=self.employee, department=self.department))
		self.assertIsNone(self.get_row(employee="_T-Employee-00001"))
		self.assertIsNone(self.get_row(company="_Test Company 1"))
		self.assertIsNone(self.get_row(department="_Test Department - _TC"))

	def test_approvers(self):
		self.assertIsNotNone(self.get_row(USER))
		# the department's leave approvers and the employee's own
		self.assertIsNotNone(self.get_row("test1@example.com"))
		self.assertIsNone(self.get_row("test2@example.com"))
		frappe.db.set_value("Employee", self.employee, "leave_approver", "test2@example.com")
		self.assertIsNotNone(self.get_row("test2@example.com"))
