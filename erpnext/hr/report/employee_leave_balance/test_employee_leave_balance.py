import frappe
from frappe.tests import IntegrationTestCase

from erpnext.hr.report.employee_leave_balance.employee_leave_balance import execute

USER = "test_leave_balance_report@example.com"
LEAVE_TYPE = "_Test Leave Balance Report Type"


class TestEmployeeLeaveBalance(IntegrationTestCase):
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
		make_leave_application(cls.employee, LEAVE_TYPE, "2026-04-06", "2026-04-07")

	def setUp(self):
		frappe.db.savepoint("before_test_employee_leave_balance")
		self.addCleanup(frappe.db.rollback, save_point="before_test_employee_leave_balance")

	def get_balance(self, from_date, to_date, **filters):
		columns, data = execute(frappe._dict({"company": "_Test Company", "from_date": from_date, "to_date": to_date,
			**filters}))
		labels = [c.split(":")[0] for c in columns]
		rows = {row[0]: row for row in data}
		if self.employee not in rows:
			return None
		start = labels.index(f"{LEAVE_TYPE} Opening")
		return rows[self.employee][start:start + 5]

	def test_balance(self):
		# opening, allocated, taken, expired, balance
		self.assertEqual(self.get_balance("2026-01-01", "2026-05-31"), [0, 10, 5, 0, 5])
		self.assertEqual(self.get_balance("2026-03-01", "2026-06-30"), [7, 0, 2, 0, 5])
		# the unused leaves of an allocation that ends within the period expire
		self.assertEqual(self.get_balance("2026-01-01", "2026-12-31"), [0, 10, 5, 5, 0])

	def test_filters(self):
		self.assertIsNotNone(self.get_balance("2026-01-01", "2026-05-31", employee=self.employee))
		self.assertIsNone(self.get_balance("2026-01-01", "2026-05-31", employee="_T-Employee-00001"))
		self.assertIsNone(self.get_balance("2026-01-01", "2026-05-31", company="_Test Company 1"))
		self.assertRaisesRegex(frappe.ValidationError, "From Date should be less than To Date", self.get_balance,
			"2026-05-31", "2026-01-01")

	def test_own_row(self):
		frappe.set_user(USER)
		self.addCleanup(frappe.set_user, "Administrator")
		data = execute(frappe._dict({"company": "_Test Company", "from_date": "2026-01-01", "to_date": "2026-05-31"}))[1]
		self.assertEqual([row[0] for row in data], [self.employee])

	def test_department_approver(self):
		parent = frappe.get_doc({"doctype": "Department", "department_name": "_Test Leave Balance Division",
			"company": "_Test Company", "is_group": 1, "parent_department": "All Departments"}).insert()
		department = frappe.get_doc({"doctype": "Department", "department_name": "_Test Leave Balance Team",
			"company": "_Test Company", "parent_department": parent.name}).insert()
		department.append("leave_approvers", {"approver": "test1@example.com"})
		department.save()
		frappe.db.set_value("Employee", self.employee, "department", department.name)

		def visible(user, **filters):
			frappe.set_user(user)
			try:
				data = execute(frappe._dict({"company": "_Test Company", "from_date": "2026-01-01", "to_date": "2026-05-31",
					**filters}))[1]
			finally:
				frappe.set_user("Administrator")
			return self.employee in [row[0] for row in data]

		# the department's leave approver sees its employees, with or without the department filter
		self.assertTrue(visible("test1@example.com"))
		self.assertTrue(visible("test1@example.com", department=department.name))
		self.assertFalse(visible("test2@example.com"))
