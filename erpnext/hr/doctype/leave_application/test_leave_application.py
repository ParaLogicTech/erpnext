# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe.permissions import clear_user_permissions_for_doctype
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, getdate, now_datetime, nowdate

from erpnext.hr.doctype.leave_allocation.test_leave_allocation import create_leave_allocation
from erpnext.hr.doctype.leave_application.leave_application import (
	LeaveDayBlockedError,
	NotAnOptionalHoliday,
	OverlapError,
	get_leave_balance_on,
	get_leave_balance_on_for_form,
	get_number_of_leave_days,
)
from erpnext.hr.doctype.leave_type.test_leave_type import create_leave_type
from erpnext.tests.utils import get_user_without_roles

test_dependencies = ["Leave Allocation", "Leave Block List"]

_test_records = [
 {
  "company": "_Test Company",
  "doctype": "Leave Application",
  "employee": "_T-Employee-00001",
  "from_date": "2013-05-01",
  "description": "_Test Reason",
  "leave_type": "_Test Leave Type",
  "posting_date": "2013-01-02",
  "to_date": "2013-05-05",
 },
 {
  "company": "_Test Company",
  "doctype": "Leave Application",
  "employee": "_T-Employee-00002",
  "from_date": "2013-05-01",
  "description": "_Test Reason",
  "leave_type": "_Test Leave Type",
  "posting_date": "2013-01-02",
  "to_date": "2013-05-05",
 },
 {
  "company": "_Test Company",
  "doctype": "Leave Application",
  "employee": "_T-Employee-00001",
  "from_date": "2013-01-15",
  "description": "_Test Reason",
  "leave_type": "_Test Leave Type LWP",
  "posting_date": "2013-01-02",
  "to_date": "2013-01-15",
 },
]


class TestLeaveApplication(IntegrationTestCase):
	def setUp(self):
		for dt in ["Leave Application", "Leave Allocation", "Salary Slip", "Leave Ledger Entry"]:
			frappe.db.sql("DELETE FROM `tab%s`" % dt)  # nosec

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		set_leave_approver()

	def tearDown(self):
		frappe.set_user("Administrator")

	def _clear_roles(self):
		frappe.db.sql("""delete from `tabHas Role` where parent in
			("test@example.com", "test1@example.com", "test2@example.com")""")

	def _clear_applications(self):
		frappe.db.sql("""delete from `tabLeave Application`""")

	def get_application(self, doc):
		application = frappe.copy_doc(doc)
		application.from_date = "2013-01-01"
		application.to_date = "2013-01-05"
		return application

	def test_overwrite_attendance(self):
		"""check attendance is automatically created on leave approval"""
		make_allocation_record()
		application = self.get_application(_test_records[0])
		application.status = "Approved"
		application.from_date = "2018-01-01"
		application.to_date = "2018-01-03"
		application.insert()
		application.submit()

		attendance = frappe.get_all("Attendance", ["name", "status", "attendance_date"],
			dict(attendance_date=("between", ["2018-01-01", "2018-01-03"]), docstatus=("!=", 2)))

		# attendance created for all 3 days
		self.assertEqual(len(attendance), 3)

		# all on leave
		self.assertTrue(all([d.status == "On Leave" for d in attendance]))

		# dates
		dates = [d.attendance_date for d in attendance]
		for d in ("2018-01-01", "2018-01-02", "2018-01-03"):
			self.assertTrue(getdate(d) in dates)

	def test_department_leaves_in_calendar(self):
		from erpnext.hr.doctype.leave_application.leave_application import add_department_leaves

		# _T-Employee-00002 and 00003 are in _Test Department 1, 00001 in another department
		for i, record in enumerate(_test_records[:2]):
			application = frappe.copy_doc(record)
			application.name = f"_Test Department Leave {i}"
			application.status = "Open"
			application.db_insert()

		events = []
		add_department_leaves(events, "2013-05-01", "2013-05-31", "_T-Employee-00003", "_Test Company")
		self.assertEqual([d["name"] for d in events], ["_Test Department Leave 1"])

	def test_holidays_in_calendar(self):
		from erpnext.hr.doctype.holiday_list.test_holiday_list import make_holiday_list
		from erpnext.hr.doctype.leave_application.leave_application import add_holidays

		holiday_list = make_holiday_list("_Test Calendar Holidays", "2013-05-01", "2013-05-31",
			[{"holiday_date": "2013-05-15", "description": "Calendar Holiday"}])
		company = "_Test Company"
		self.addCleanup(set_default_holiday_list, company, frappe.db.get_value("Company", company, "default_holiday_list"))

		# a user without an employee sees the company's holidays
		set_default_holiday_list(company, holiday_list.name)
		events = []
		add_holidays(events, "2013-05-01", "2013-05-31", "", company)
		self.assertEqual([d["from_date"] for d in events], [getdate("2013-05-15")])

		# and none, rather than an error, when the company has no holiday list
		set_default_holiday_list(company, None)
		events = []
		add_holidays(events, "2013-05-01", "2013-05-31", "", company)
		self.assertEqual(events, [])

	def test_block_list(self):
		self._clear_roles()

		from frappe.utils.user import add_role
		add_role("test@example.com", "HR User")
		clear_user_permissions_for_doctype("Employee")

		frappe.db.set_value("Department", "_Test Department - _TC",
			"leave_block_list", "_Test Leave Block List")

		make_allocation_record()

		application = self.get_application(_test_records[0])
		application.insert()
		application.status = "Approved"
		self.assertRaises(LeaveDayBlockedError, application.submit)

		frappe.set_user("test@example.com")

		# clear other applications
		frappe.db.sql("delete from `tabLeave Application`")

		application = self.get_application(_test_records[0])
		self.assertTrue(application.insert())

	def test_overlap(self):
		self._clear_roles()
		self._clear_applications()

		from frappe.utils.user import add_role
		add_role("test@example.com", "Employee")
		frappe.set_user("test@example.com")

		make_allocation_record()

		application = self.get_application(_test_records[0])
		application.insert()

		application = self.get_application(_test_records[0])
		self.assertRaises(OverlapError, application.insert)

	def test_overlap_with_half_day_1(self):
		self._clear_roles()
		self._clear_applications()

		from frappe.utils.user import add_role
		add_role("test@example.com", "Employee")
		frappe.set_user("test@example.com")

		make_allocation_record()

		# leave from 1-5, half day on 3rd
		application = self.get_application(_test_records[0])
		application.half_day = 1
		application.half_day_date = "2013-01-03"
		application.insert()

		# Apply again for a half day leave on 3rd
		application = self.get_application(_test_records[0])
		application.from_date = "2013-01-03"
		application.to_date = "2013-01-03"
		application.half_day = 1
		application.half_day_date = "2013-01-03"
		application.insert()

		# Apply again for a half day leave on 3rd
		application = self.get_application(_test_records[0])
		application.from_date = "2013-01-03"
		application.to_date = "2013-01-03"
		application.half_day = 1
		application.half_day_date = "2013-01-03"

		self.assertRaises(OverlapError, application.insert)

	def test_overlap_with_half_day_2(self):
		self._clear_roles()
		self._clear_applications()

		from frappe.utils.user import add_role
		add_role("test@example.com", "Employee")

		frappe.set_user("test@example.com")

		make_allocation_record()

		# leave from 1-5, no half day
		application = self.get_application(_test_records[0])
		application.insert()

		# Apply again for a half day leave on 1st
		application = self.get_application(_test_records[0])
		application.half_day = 1
		application.half_day_date = application.from_date

		self.assertRaises(OverlapError, application.insert)

	def test_overlap_with_half_day_3(self):
		self._clear_roles()
		self._clear_applications()

		from frappe.utils.user import add_role
		add_role("test@example.com", "Employee")

		frappe.set_user("test@example.com")

		make_allocation_record()

		# leave from 1-5, half day on 5th
		application = self.get_application(_test_records[0])
		application.half_day = 1
		application.half_day_date = "2013-01-05"
		application.insert()

		# Apply leave from 4-7, half day on 5th
		application = self.get_application(_test_records[0])
		application.from_date = "2013-01-04"
		application.to_date = "2013-01-07"
		application.half_day = 1
		application.half_day_date = "2013-01-05"

		self.assertRaises(OverlapError, application.insert)

		# Apply leave from 5-7, half day on 5th
		application = self.get_application(_test_records[0])
		application.from_date = "2013-01-05"
		application.to_date = "2013-01-07"
		application.half_day = 1
		application.half_day_date = "2013-01-05"
		application.insert()

	def test_optional_leave(self):
		leave_period = get_leave_period()
		today = nowdate()
		holiday_list = "Test Holiday List for Optional Holiday"
		# today is the optional holiday, so a list made on an earlier day is brought up to date
		if frappe.db.exists("Holiday List", holiday_list):
			holiday_list_doc = frappe.get_doc("Holiday List", holiday_list)
		else:
			holiday_list_doc = frappe.new_doc("Holiday List")
			holiday_list_doc.holiday_list_name = holiday_list

		holiday_list_doc.from_date = add_months(today, -6)
		holiday_list_doc.to_date = add_months(today, 6)
		holiday_list_doc.set("holidays", [dict(holiday_date=today, description="Test")])
		holiday_list_doc.save()
		employee = get_employee()

		frappe.db.set_value("Leave Period", leave_period.name, "optional_holiday_list", holiday_list)
		leave_type = "Test Optional Type"
		if not frappe.db.exists("Leave Type", leave_type):
			frappe.get_doc(dict(
				leave_type_name=leave_type,
				doctype="Leave Type",
				is_optional_leave=1,
			)).insert()

		allocate_leaves(employee, leave_period, leave_type, 10)

		date = add_days(today, - 1)

		leave_application = frappe.get_doc(dict(
			doctype="Leave Application",
			employee=employee.name,
			company="_Test Company",
			description="_Test Reason",
			leave_type=leave_type,
			from_date=date,
			to_date=date,
		))

		# can only apply on optional holidays
		self.assertRaises(NotAnOptionalHoliday, leave_application.insert)

		leave_application.from_date = today
		leave_application.to_date = today
		leave_application.status = "Approved"
		leave_application.insert()
		leave_application.submit()

		# check leave balance is reduced
		self.assertEqual(get_leave_balance_on(employee.name, leave_type, today), 9)

	def test_leaves_allowed(self):
		employee = get_employee()
		leave_period = get_leave_period()
		frappe.delete_doc_if_exists("Leave Type", "Test Leave Type", force=1)
		leave_type = frappe.get_doc(dict(
			leave_type_name="Test Leave Type",
			doctype="Leave Type",
			max_leaves_allowed=5,
		)).insert()

		date = add_days(nowdate(), -7)

		allocate_leaves(employee, leave_period, leave_type.name, 5)

		leave_application = frappe.get_doc(dict(
			doctype="Leave Application",
			employee=employee.name,
			leave_type=leave_type.name,
			description="_Test Reason",
			from_date=date,
			to_date=add_days(date, 2),
			company="_Test Company",
			docstatus=1,
            status="Approved",
		))
		leave_application.submit()

		leave_application = frappe.get_doc(dict(
			doctype="Leave Application",
			employee=employee.name,
			leave_type=leave_type.name,
			description="_Test Reason",
			from_date=add_days(date, 4),
			to_date=add_days(date, 8),
			company="_Test Company",
			docstatus=1,
            status="Approved",
		))
		self.assertRaises(frappe.ValidationError, leave_application.insert)

	def test_applicable_after(self):
		employee = get_employee()
		leave_period = get_leave_period()
		frappe.delete_doc_if_exists("Leave Type", "Test Leave Type", force=1)
		leave_type = frappe.get_doc(dict(
			leave_type_name="Test Leave Type",
			doctype="Leave Type",
			applicable_after=15,
		)).insert()
		date = add_days(nowdate(), -7)
		frappe.db.set_value("Employee", employee.name, "date_of_joining", date)
		self.addCleanup(frappe.db.set_value, "Employee", employee.name, "date_of_joining", "2010-01-01")
		allocate_leaves(employee, leave_period, leave_type.name, 10)

		leave_application = frappe.get_doc(dict(
			doctype="Leave Application",
			employee=employee.name,
			leave_type=leave_type.name,
			description="_Test Reason",
			from_date=date,
			to_date=add_days(date, 4),
			company="_Test Company",
			docstatus=1,
            status="Approved",
		))

		self.assertRaises(frappe.ValidationError, leave_application.insert)

		frappe.delete_doc_if_exists("Leave Type", "Test Leave Type 1", force=1)
		leave_type_1 = frappe.get_doc(dict(
			leave_type_name="Test Leave Type 1",
			doctype="Leave Type",
		)).insert()

		allocate_leaves(employee, leave_period, leave_type_1.name, 10)

		leave_application = frappe.get_doc(dict(
		doctype="Leave Application",
			employee=employee.name,
			leave_type=leave_type_1.name,
			description="_Test Reason",
			from_date=date,
			to_date=add_days(date, 4),
			company="_Test Company",
			docstatus=1,
            status="Approved",
		))

		self.assertTrue(leave_application.insert())

	def test_max_continuous_leaves(self):
		employee = get_employee()
		leave_period = get_leave_period()
		frappe.delete_doc_if_exists("Leave Type", "Test Leave Type", force=1)
		leave_type = frappe.get_doc(dict(
			leave_type_name="Test Leave Type",
			doctype="Leave Type",
			max_leaves_allowed=15,
			max_continuous_days_allowed=3,
		)).insert()

		date = add_days(nowdate(), -7)

		allocate_leaves(employee, leave_period, leave_type.name, 10)

		leave_application = frappe.get_doc(dict(
			doctype="Leave Application",
			employee=employee.name,
			leave_type=leave_type.name,
			description="_Test Reason",
			from_date=date,
			to_date=add_days(date, 4),
			company="_Test Company",
			docstatus=1,
            status="Approved",
		))

		self.assertRaises(frappe.ValidationError, leave_application.insert)

	def test_leave_balance_near_allocaton_expiry(self):
		employee = get_employee()
		leave_type = create_leave_type(
			leave_type_name="_Test_CF_leave_expiry",
			is_carry_forward=1,
			expire_carry_forwarded_leaves_after_days=90)
		leave_type.submit()

		create_carry_forwarded_allocation(employee, leave_type)

		self.assertEqual(get_leave_balance_on(employee.name, leave_type.name, nowdate(), add_days(nowdate(), 8)), 21)

	def test_earned_leaves_creation(self):
		leave_period = get_leave_period()
		employee = get_employee()
		leave_type = "Test Earned Leave Type"
		if not frappe.db.exists("Leave Type", leave_type):
			frappe.get_doc(dict(
				leave_type_name=leave_type,
				doctype="Leave Type",
				is_earned_leave=1,
				earned_leave_frequency="Monthly",
				rounding=0.5,
				max_leaves_allowed=6,
			)).insert()
		else:
			# The end of this test removes the maximum
			frappe.db.set_value("Leave Type", leave_type, "max_leaves_allowed", 6)
		leave_policy = frappe.get_doc({
			"doctype": "Leave Policy",
			"leave_policy_details": [{"leave_type": leave_type, "annual_allocation": 6}],
		}).insert()
		frappe.db.set_value("Employee", employee.name, "leave_policy", leave_policy.name)

		allocate_leaves(employee, leave_period, leave_type, 0, eligible_leaves=12)

		from erpnext.hr.utils import allocate_earned_leaves
		i = 0
		while (i < 14):
			allocate_earned_leaves()
			i += 1
		self.assertEqual(get_leave_balance_on(employee.name, leave_type, nowdate()), 6)

		# validate earned leaves creation without maximum leaves
		frappe.db.set_value("Leave Type", leave_type, "max_leaves_allowed", 0)
		i = 0
		while (i < 6):
			allocate_earned_leaves()
			i += 1
		self.assertEqual(get_leave_balance_on(employee.name, leave_type, nowdate()), 9)

	# test to not consider current leave in leave balance while submitting
	def test_current_leave_on_submit(self):
		employee = get_employee()
		leave_type = "Sick leave"
		allocation = frappe.get_doc(dict(
			doctype="Leave Allocation",
			employee=employee.name,
			leave_type=leave_type,
			from_date="2018-10-01",
			to_date="2018-10-10",
			new_leaves_allocated=1,
		))
		allocation.insert(ignore_permissions=True)
		allocation.submit()
		leave_application = frappe.get_doc(dict(
			doctype="Leave Application",
			employee=employee.name,
			leave_type=leave_type,
			description="_Test Reason",
			from_date="2018-10-02",
			to_date="2018-10-02",
			company="_Test Company",
			status="Approved",
			leave_approver="test@example.com",
		))
		self.assertTrue(leave_application.insert())
		leave_application.submit()
		self.assertEqual(leave_application.docstatus, 1)

	def test_creation_of_leave_ledger_entry_on_submit(self):
		employee = get_employee()

		leave_type = create_leave_type(leave_type_name="Test Leave Type 1")
		leave_type.save()

		leave_allocation = create_leave_allocation(employee=employee.name, employee_name=employee.employee_name,
			leave_type=leave_type.name)
		leave_allocation.submit()

		leave_application = frappe.get_doc(dict(
			doctype="Leave Application",
			employee=employee.name,
			leave_type=leave_type.name,
			from_date=add_days(nowdate(), 1),
			to_date=add_days(nowdate(), 4),
			description="_Test Reason",
			company="_Test Company",
			docstatus=1,
            status="Approved",
		))
		leave_application.submit()
		leave_ledger_entry = frappe.get_all("Leave Ledger Entry", fields="*", filters=dict(transaction_name=leave_application.name))

		self.assertEqual(leave_ledger_entry[0].employee, leave_application.employee)
		self.assertEqual(leave_ledger_entry[0].leave_type, leave_application.leave_type)
		self.assertEqual(leave_ledger_entry[0].leaves, leave_application.total_leave_days * -1)

		# check if leave ledger entry is deleted on cancellation
		leave_application.cancel()
		self.assertFalse(frappe.db.exists("Leave Ledger Entry", {"transaction_name": leave_application.name}))

	def test_ledger_entry_creation_on_intermediate_allocation_expiry(self):
		employee = get_employee()
		leave_type = create_leave_type(
			leave_type_name="_Test_CF_leave_expiry",
			is_carry_forward=1,
			expire_carry_forwarded_leaves_after_days=90)
		leave_type.submit()

		create_carry_forwarded_allocation(employee, leave_type)

		leave_application = frappe.get_doc(dict(
			doctype="Leave Application",
			employee=employee.name,
			leave_type=leave_type.name,
			from_date=add_days(nowdate(), -3),
			to_date=add_days(nowdate(), 7),
			description="_Test Reason",
			company="_Test Company",
			docstatus=1,
            status="Approved",
		))
		leave_application.submit()

		leave_ledger_entry = frappe.get_all("Leave Ledger Entry", "*", filters=dict(transaction_name=leave_application.name))

		self.assertEqual(len(leave_ledger_entry), 2)
		self.assertEqual(leave_ledger_entry[0].employee, leave_application.employee)
		self.assertEqual(leave_ledger_entry[0].leave_type, leave_application.leave_type)
		self.assertEqual(leave_ledger_entry[0].leaves, -9)
		self.assertEqual(leave_ledger_entry[1].leaves, -2)

	def test_leave_application_creation_after_expiry(self):
		# test leave balance for carry forwarded allocation
		employee = get_employee()
		leave_type = create_leave_type(
			leave_type_name="_Test_CF_leave_expiry",
			is_carry_forward=1,
			expire_carry_forwarded_leaves_after_days=90)
		leave_type.submit()

		create_carry_forwarded_allocation(employee, leave_type)

		self.assertEqual(get_leave_balance_on(employee.name, leave_type.name, add_days(nowdate(), -85), add_days(nowdate(), -84)), 0)

	def test_leave_days_without_employee_permission(self):
		employee = get_employee()
		leave_type = create_leave_type(leave_type_name="Test Leave Type 1")
		leave_type.save()
		create_leave_allocation(employee=employee.name, employee_name=employee.employee_name,
			leave_type=leave_type.name).submit()

		leave_application = frappe.get_doc({
			"doctype": "Leave Application",
			"employee": employee.name,
			"leave_type": leave_type.name,
			"from_date": add_days(nowdate(), 1),
			"to_date": add_days(nowdate(), 4),
			"company": "_Test Company",
		})
		leave_application.flags.ignore_permissions = True

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_leave_balance_on_for_form, employee.name, leave_type.name, nowdate())

		# Saving the application works out the leave days and balance without the user's Employee permission
		leave_application.insert()
		self.assertEqual(leave_application.total_leave_days, 4)

	def test_leave_days_with_holidays(self):
		from erpnext.hr.doctype.holiday_list.test_holiday_list import make_holiday_list

		holiday_list = make_holiday_list("_Test Leave Days Holidays", "2024-06-01", "2024-06-30",
			[{"holiday_date": "2024-06-05", "description": "Test Holiday"}])
		employee = get_employee().name

		# A leave type that excludes holidays doesn't count the Wednesday holiday in a Monday to Friday leave
		for leave_type_name, include_holiday, leave_days in [
			("_Test Leave Type Excluding Holidays", 0, 4),
			("_Test Leave Type Including Holidays", 1, 5),
		]:
			with self.subTest(include_holiday=include_holiday):
				leave_type = create_leave_type(leave_type_name=leave_type_name, include_holiday=include_holiday)
				leave_type.save()
				days = get_number_of_leave_days(employee, leave_type.name, "2024-06-03", "2024-06-07", holiday_list=holiday_list.name)
				self.assertEqual(days, leave_days)


def create_carry_forwarded_allocation(employee, leave_type):
		# initial leave allocation
		leave_allocation = create_leave_allocation(
			leave_type="_Test_CF_leave_expiry",
			employee=employee.name,
			employee_name=employee.employee_name,
			from_date=add_months(nowdate(), -24),
			to_date=add_months(nowdate(), -12),
			carry_forward=0)
		leave_allocation.submit()

		leave_allocation = create_leave_allocation(
			leave_type="_Test_CF_leave_expiry",
			employee=employee.name,
			employee_name=employee.employee_name,
			from_date=add_days(nowdate(), -84),
			to_date=add_days(nowdate(), 100),
			carry_forward=1)
		leave_allocation.submit()


def make_allocation_record(employee=None, leave_type=None):
	allocation = frappe.get_doc({
		"doctype": "Leave Allocation",
		"employee": employee or "_T-Employee-00001",
		"leave_type": leave_type or "_Test Leave Type",
		"from_date": "2013-01-01",
		"to_date": "2019-12-31",
		"new_leaves_allocated": 30,
	})

	allocation.insert(ignore_permissions=True)
	allocation.submit()


def get_employee():
	return frappe.get_doc("Employee", "_T-Employee-00001")


def set_leave_approver():
	employee = get_employee()
	dept_doc = frappe.get_doc("Department", employee.department)
	dept_doc.append("leave_approvers", {
		"approver": "test@example.com",
	})
	dept_doc.save(ignore_permissions=True)


def get_leave_period():
	leave_period_name = frappe.db.exists({
		"doctype": "Leave Period",
		"company": "_Test Company",
	})
	if leave_period_name:
		return frappe.get_doc("Leave Period", leave_period_name)
	else:
		return frappe.get_doc(dict(
				name="Test Leave Period",
				doctype="Leave Period",
				from_date=add_months(nowdate(), -6),
				to_date=add_months(nowdate(), 6),
				company="_Test Company",
				is_active=1,
			)).insert()


def allocate_leaves(employee, leave_period, leave_type, new_leaves_allocated, eligible_leaves=0):
	allocate_leave = frappe.get_doc({
		"doctype": "Leave Allocation",
		"__islocal": 1,
		"employee": employee.name,
		"employee_name": employee.employee_name,
		"leave_type": leave_type,
		"from_date": leave_period.from_date,
		"to_date": leave_period.to_date,
		"new_leaves_allocated": new_leaves_allocated,
		"docstatus": 1,
	}).insert()

	allocate_leave.submit()


def set_default_holiday_list(company, holiday_list):
	frappe.db.set_value("Company", company, "default_holiday_list", holiday_list)
	frappe.clear_document_cache("Company", company)


LEAVE_DAYS_USER = "test_leave_days@example.com"


class TestLeaveDays(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.hr.doctype.employee.test_employee import make_employee

		cls.employee = make_employee(LEAVE_DAYS_USER, company="_Test Company")
		cls.leave_type = create_leave_type(leave_type_name="_Test Leave Days Type", include_holiday=1)
		cls.leave_type.save()

		for from_date, to_date in [("2026-01-01", "2026-06-30"), ("2026-07-01", "2026-12-31")]:
			create_leave_allocation(employee=cls.employee, employee_name=LEAVE_DAYS_USER, leave_type=cls.leave_type.name,
				from_date=from_date, to_date=to_date, new_leaves_allocated=10).submit()

		# Monday 30 March to Thursday 2 April, the first day a half day
		cls.half_day_leave = make_leave_application(cls.employee, cls.leave_type.name, "2026-03-30", "2026-04-02",
			half_day=1, half_day_date="2026-03-30")

	def setUp(self):
		frappe.db.savepoint("before_test_leave_days")
		self.addCleanup(frappe.db.rollback, save_point="before_test_leave_days")

	def test_half_day_leave(self):
		self.assertEqual(self.half_day_leave.total_leave_days, 3.5)

		# a half day leave of one day gets its date
		leave = make_leave_application(self.employee, self.leave_type.name, "2026-05-04", "2026-05-04", half_day=1)
		self.assertEqual((str(leave.half_day_date), leave.total_leave_days), ("2026-05-04", 0.5))

	def test_leaves_for_period(self):
		from erpnext.hr.doctype.leave_application.leave_application import get_leaves_for_period

		def leaves(from_date, to_date):
			return get_leaves_for_period(self.employee, self.leave_type.name, from_date, to_date) * -1

		self.assertEqual(leaves("2026-03-01", "2026-04-30"), 3.5)
		# a period that cuts the leave only counts its own days, and the half day only if it's one of them
		self.assertEqual(leaves("2026-03-01", "2026-03-31"), 1.5)
		self.assertEqual(leaves("2026-04-01", "2026-04-30"), 2)
		self.assertEqual(leaves("2026-03-31", "2026-03-31"), 1)
		self.assertEqual(leaves("2026-03-30", "2026-03-30"), 0.5)
		self.assertEqual(leaves(getdate("2026-04-01"), getdate("2026-04-30")), 2)

	def test_carry_forward_expiry_split(self):
		from erpnext.hr.doctype.holiday_list.test_holiday_list import make_holiday_list

		leave_type = create_leave_type(leave_type_name="_Test Leave Days Carry Forward", include_holiday=0,
			is_carry_forward=1, expire_carry_forwarded_leaves_after_days=60)
		leave_type.save()
		holiday_list = make_holiday_list("_Test Leave Days Carry Forward Holidays", "2025-01-01", "2026-12-31",
			[{"holiday_date": "2026-03-01", "description": "Sunday"}])
		frappe.db.set_value("Employee", self.employee, "holiday_list", holiday_list.name)
		frappe.clear_document_cache("Employee", self.employee)
		self.addCleanup(frappe.clear_document_cache, "Employee", self.employee)

		for from_date, to_date, carry_forward in [("2025-01-01", "2025-12-31", 0), ("2026-01-01", "2026-06-30", 1)]:
			create_leave_allocation(employee=self.employee, employee_name=LEAVE_DAYS_USER, leave_type=leave_type.name,
				from_date=from_date, to_date=to_date, new_leaves_allocated=5, carry_forward=carry_forward).submit()

		# the carried forward leaves expire on Sunday 1 March, within Thursday 26 February to Wednesday 4 March, 27 February a half day;
		# each part leaves out the holiday and has the half day only if it's one of its days
		leave = make_leave_application(self.employee, leave_type.name, "2026-02-26", "2026-03-04",
			half_day=1, half_day_date="2026-02-27")
		entries = frappe.get_all("Leave Ledger Entry", {"transaction_name": leave.name},
			["from_date", "to_date", "leaves"], order_by="from_date")
		self.assertEqual([(str(d.from_date), str(d.to_date), d.leaves) for d in entries],
			[("2026-02-26", "2026-03-01", -2.5), ("2026-03-02", "2026-03-04", -3)])
		self.assertEqual(leave.total_leave_days, 5.5)

	def test_dates(self):
		def make(from_date, to_date, **kwargs):
			return make_leave_application(self.employee, self.leave_type.name, from_date, to_date, submit=False, **kwargs)

		self.assertRaisesRegex(frappe.ValidationError, "To date cannot be before from date", make, "2026-05-05", "2026-05-04")
		self.assertRaisesRegex(frappe.ValidationError, "Half Day Date should be between", make, "2026-05-04", "2026-05-05",
			half_day=1, half_day_date="2026-05-08")
		self.assertRaisesRegex(frappe.ValidationError, "across two allocation records", make, "2026-06-29", "2026-07-02")
		self.assertRaisesRegex(frappe.ValidationError, "outside leave allocation period", make, "2027-01-04", "2027-01-05")

	def test_leave_balance(self):
		# 6.5 left in the first half of the year
		self.assertRaisesRegex(frappe.ValidationError, "not enough leave balance", make_leave_application,
			self.employee, self.leave_type.name, "2026-05-01", "2026-05-07", submit=False)

		frappe.db.set_value("Leave Type", self.leave_type.name, "allow_negative", 1)
		leave = make_leave_application(self.employee, self.leave_type.name, "2026-05-01", "2026-05-07", submit=False)
		self.assertEqual(leave.total_leave_days, 7)

		# leave can always be rejected
		frappe.db.set_value("Leave Type", self.leave_type.name, "allow_negative", 0)
		leave = make_leave_application(self.employee, self.leave_type.name, "2026-05-11", "2026-05-20", submit=False,
			status="Rejected")
		self.assertEqual(leave.total_leave_days, 10)

	def test_leave_details(self):
		from erpnext.hr.doctype.leave_application.leave_application import get_leave_details

		make_leave_application(self.employee, self.leave_type.name, "2026-05-04", "2026-05-05", submit=False, status="Open")
		details = get_leave_details(self.employee, "2026-04-15")["leave_allocation"][self.leave_type.name]
		self.assertEqual(details, {
			"total_leaves": 10, "expired_leaves": 0, "leaves_taken": 3.5, "pending_leaves": 2, "remaining_leaves": 6.5,
		})

	def test_late_deduction(self):
		lwp = create_leave_type(leave_type_name="_Test Late Deduction LWP", is_lwp=1)
		lwp.save()
		policy = frappe.get_doc({
			"doctype": "Leave Policy", "title": "_Test Late Deduction Policy",
			"late_deduction_policy": "No of Late Days as Leave Without Pay", "lwp_per_late_days": 3, "late_lwp_multiplier": 1,
			"leave_policy_details": [{"leave_type": self.leave_type.name, "annual_allocation": 10}],
		}).insert()
		policy.submit()
		frappe.db.set_value("Employee", self.employee, "leave_policy", policy.name)

		for day in range(4, 11):
			frappe.get_doc({
				"doctype": "Attendance", "employee": self.employee, "attendance_date": f"2026-05-{day:02}",
				"status": "Present", "late_entry": 1, "company": "_Test Company",
			}).submit()

		def make(**kwargs):
			return make_leave_application(self.employee, lwp.name, "2026-05-01", "2026-05-31", submit=False,
				late_deduction=1, **kwargs)

		# 7 late days, a day of leave without pay for every 3
		leave = make()
		self.assertEqual((leave.total_late_days, leave.total_late_deduction, leave.total_leave_days, leave.half_day),
			(7, 2, 2, 0))

		self.assertRaisesRegex(frappe.ValidationError, "cannot be greater than Total Late Deduction", make,
			total_leave_days=3)
		self.assertRaisesRegex(frappe.ValidationError, "multiple of 0.5", make, total_leave_days=1.25)


def make_leave_application(employee, leave_type, from_date, to_date, submit=True, **kwargs):
	application = frappe.get_doc({
		"doctype": "Leave Application",
		"employee": employee,
		"leave_type": leave_type,
		"from_date": from_date,
		"to_date": to_date,
		"company": "_Test Company",
		"status": "Approved",
		**kwargs,
	})
	application.insert()
	if submit:
		application.submit()
	return application
