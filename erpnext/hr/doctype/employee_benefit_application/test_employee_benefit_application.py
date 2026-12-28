# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, getdate, nowdate

import erpnext
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.employee_benefit_application.employee_benefit_application import (
	get_benefit_component_amount,
	get_earning_components,
	get_max_benefits,
	get_max_benefits_for_form,
	get_max_benefits_remaining,
	get_max_benefits_remaining_for_form,
)
from erpnext.hr.doctype.payroll_period.payroll_period import get_payroll_period
from erpnext.hr.doctype.shift_type.test_shift_type import make_shift_holiday_list
from erpnext.tests.utils import get_user_without_roles

BENEFIT_STRUCTURE = "_Test Benefit Salary Structure"
MEAL = "_Test Flexi Meal"  # pro-rata, depends on payment days
FUEL = "_Test Flexi Fuel"  # pro-rata
MEDICAL = "_Test Flexi Medical"  # paid against benefit claims
LWP = "_Test Benefit Leave Without Pay"


def make_flexi_component(name, abbr, max_benefit_amount, **kwargs):
	if frappe.db.exists("Salary Component", name):
		return

	frappe.get_doc({
		"doctype": "Salary Component",
		"salary_component": name,
		"salary_component_abbr": abbr,
		"type": "Earning",
		"is_flexible_benefit": 1,
		"max_benefit_amount": max_benefit_amount,
		**kwargs,
	}).insert()


class TestEmployeeBenefitApplication(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.employee = make_employee("test_benefit_application@example.com")
		cls.employee_without_structure = make_employee("test_benefit_no_structure@example.com")
		cls.company = erpnext.get_default_company()
		make_flexi_component(MEAL, "_TFM", 60000, depends_on_payment_days=1)
		make_flexi_component(FUEL, "_TFF", 40000, depends_on_payment_days=0)
		make_flexi_component(MEDICAL, "_TFMD", 30000, pay_against_benefit_claim=1, depends_on_payment_days=0)

		# other tests may have made a payroll period for the year already
		cls.payroll_period = get_payroll_period("2026-01-01", "2026-12-31", cls.company)
		if not cls.payroll_period:
			cls.payroll_period = frappe.get_doc({
				"doctype": "Payroll Period",
				"name": "_Test Benefit Payroll Period",
				"company": cls.company,
				"start_date": "2026-01-01",
				"end_date": "2026-12-31",
			}).insert()

		if not frappe.db.exists("Salary Structure", BENEFIT_STRUCTURE):
			structure = frappe.get_doc({
				"doctype": "Salary Structure",
				"name": BENEFIT_STRUCTURE,
				"company": cls.company,
				"payroll_frequency": "Monthly",
				"max_benefits": 100000,
				"earnings": [{"salary_component": d} for d in (MEAL, FUEL, MEDICAL)],
			}).insert()
			structure.submit()

		if not frappe.db.exists("Leave Type", LWP):
			frappe.get_doc({"doctype": "Leave Type", "leave_type_name": LWP, "is_lwp": 1}).insert()

		frappe.db.set_value("Employee", cls.employee, "holiday_list", make_shift_holiday_list())

		if not frappe.db.exists("Salary Structure Assignment", {"employee": cls.employee, "docstatus": 1}):
			frappe.get_doc({
				"doctype": "Salary Structure Assignment",
				"employee": cls.employee,
				"salary_structure": BENEFIT_STRUCTURE,
				"company": cls.company,
				"from_date": "2026-01-01",
				"base": 50000,
			}).submit()

	def setUp(self):
		frappe.db.savepoint("before_test_employee_benefit_application")
		self.addCleanup(frappe.db.rollback, save_point="before_test_employee_benefit_application")

	def new_application(self, benefits, employee=None):
		return frappe.get_doc({
			"doctype": "Employee Benefit Application",
			"employee": employee or self.employee,
			"date": "2026-03-31",
			"payroll_period": self.payroll_period.name,
			"employee_benefits": [{"earning_component": c, "amount": amount} for c, amount in benefits],
		})

	def add_salary_slip(self, component, amount, start_date="2026-03-01", end_date="2026-03-31"):
		slip = frappe.get_doc({
			"doctype": "Salary Slip",
			"name": frappe.generate_hash(length=10),
			"employee": self.employee,
			"company": self.company,
			"posting_date": end_date,
			"start_date": start_date,
			"end_date": end_date,
			"docstatus": 1,
		})
		slip.db_insert()
		row = slip.append("earnings", {"salary_component": component, "amount": amount, "is_flexible_benefit": 1})
		row.db_insert()

	def add_leave(self, from_date, to_date, half_day=0, half_day_date=None):
		frappe.get_doc({
			"doctype": "Leave Application",
			"name": frappe.generate_hash(length=10),
			"employee": self.employee,
			"leave_type": LWP,
			"from_date": from_date,
			"to_date": to_date,
			"half_day": half_day,
			"half_day_date": half_day_date,
			"status": "Approved",
			"docstatus": 1,
		}).db_insert()

	def test_max_benefits(self):
		self.assertEqual(get_max_benefits(self.employee, "2026-03-31"), 100000)
		self.assertFalse(get_max_benefits(self.employee, "2025-12-31"))
		self.assertFalse(get_max_benefits(self.employee_without_structure, "2026-03-31"))
		self.assertEqual(get_max_benefits_remaining(self.employee, "2026-03-31", self.payroll_period.name), 100000)

		self.assertRaisesRegex(frappe.ValidationError, "cannot apply for benefits",
			self.new_application([(MEAL, 1000)], self.employee_without_structure).insert)

	def test_application_totals(self):
		application = self.new_application([(MEAL, 50000), (FUEL, 40000), (MEDICAL, 10000)])
		application.insert()
		self.assertEqual(
			(application.max_benefits, application.total_amount, application.pro_rata_dispensed_amount, application.remaining_benefit),
			(100000, 100000, 90000, 0),
		)

	def test_component_and_total_limits(self):
		self.assertRaisesRegex(frappe.ValidationError, f"Maximum benefit amount of component {MEAL} exceeds",
			self.new_application([(MEAL, 70000)]).insert)
		self.assertRaisesRegex(frappe.ValidationError, f"Maximum benefit amount of component {MEAL} exceeds",
			self.new_application([(MEAL, 40000), (MEAL, 30000)]).insert)

		# amounts already paid on salary slips count towards the component's limit
		self.add_salary_slip(MEAL, 20000)
		self.assertRaisesRegex(frappe.ValidationError, f"Maximum benefit amount of component {MEAL} exceeds",
			self.new_application([(MEAL, 50000), (FUEL, 40000)]).insert)

		self.assertRaisesRegex(frappe.ValidationError, "Maximum benefit amount of employee .* exceeds",
			self.new_application([(MEAL, 40000), (FUEL, 40000), (MEDICAL, 30000)]).insert)

	def test_remaining_benefit(self):
		cases = [
			# the components left out can't take the remaining amount
			([(MEAL, 50000)], "You can claim only an amount of 30000"),
			([(MEAL, 50000), (MEDICAL, 30000)], r"remaining benefits 20000(\.0)? to the application as\s+pro-rata component"),
			([(MEAL, 30000), (FUEL, 30000), (MEDICAL, 30000)], r"remaining benefits 10000(\.0)? to any of the existing component"),
		]
		for benefits, message in cases:
			with self.subTest(benefits=benefits):
				self.assertRaisesRegex(frappe.ValidationError, message, self.new_application(benefits).insert)

		# medical claims can take the remaining 10000
		self.new_application([(MEAL, 50000), (FUEL, 40000)]).insert()

	def test_claims_already_made(self):
		frappe.get_doc({
			"doctype": "Employee Benefit Claim",
			"name": frappe.generate_hash(length=10),
			"employee": self.employee,
			"claim_date": "2026-02-15",
			"earning_component": MEDICAL,
			"claimed_amount": 20000,
			"docstatus": 1,
		}).db_insert()

		self.assertRaisesRegex(frappe.ValidationError, f"An amount of 20000(.0)? already claimed for the component {MEDICAL}",
			self.new_application([(MEAL, 60000), (FUEL, 30000), (MEDICAL, 10000)]).insert)
		self.new_application([(MEAL, 50000), (FUEL, 30000), (MEDICAL, 20000)]).insert()

	def test_one_application_per_payroll_period(self):
		self.new_application([(MEAL, 60000), (FUEL, 40000)]).submit()
		self.assertRaisesRegex(frappe.ValidationError, "already submited an apllication",
			self.new_application([(MEAL, 60000), (FUEL, 40000)]).insert)

	def test_max_benefits_remaining_after_salary_slips(self):
		frappe.db.set_single_value("HR Settings", "include_holidays_in_total_working_days", 0)
		self.add_salary_slip(MEAL, 15000)
		self.add_salary_slip(FUEL, 5000)
		# 2 days without the Sunday, and a half day
		self.add_leave("2026-03-07", "2026-03-09")
		self.add_leave("2026-03-16", "2026-03-16", half_day=1)
		self.add_leave("2026-04-06", "2026-04-07")

		# the meal's share of max benefits, 60000 of the 100000 paid pro-rata, per working day of the year
		# (less the 5 holidays), for 2.5 days unpaid
		expected = 100000 - 20000 - 2.5 * 60000 / 360
		self.assertAlmostEqual(get_max_benefits_remaining(self.employee, "2026-03-31", self.payroll_period.name), expected)

	def test_half_day_of_a_longer_leave(self):
		frappe.db.set_single_value("HR Settings", "include_holidays_in_total_working_days", 0)
		self.add_salary_slip(MEAL, 15000)
		# Monday to Wednesday, the Monday a half day: 2.5 days unpaid
		self.add_leave("2026-03-23", "2026-03-25", half_day=1, half_day_date="2026-03-23")

		expected = 100000 - 15000 - 2.5 * 60000 / 360
		self.assertAlmostEqual(get_max_benefits_remaining(self.employee, "2026-03-31", self.payroll_period.name), expected)

	def test_benefit_component_amount(self):
		structure = frappe.get_doc("Salary Structure", BENEFIT_STRUCTURE)

		def component_amount(component):
			return flt(get_benefit_component_amount(self.employee, getdate("2026-03-01"), getdate("2026-03-31"),
				component, structure, "Monthly", self.payroll_period), 2)

		# each component's share of max benefits, per month, or per salary period's days if it depends on payment days
		self.assertEqual(component_amount(FUEL), flt(40000 / 12, 2))
		self.assertEqual(component_amount(MEAL), flt(60000 * 31 / 365, 2))

		# a share above the component's own limit is capped
		structure.max_benefits = 120000
		self.assertEqual(component_amount(FUEL), flt(40000 / 12, 2))
		structure.max_benefits = 100000

		# the amounts applied for
		self.new_application([(MEAL, 30000), (FUEL, 40000), (MEDICAL, 30000)]).submit()
		self.assertEqual(component_amount(FUEL), flt(40000 / 12, 2))
		self.assertEqual(component_amount(MEAL), flt(30000 * 31 / 365, 2))

		frappe.clear_messages()
		self.assertFalse(get_benefit_component_amount(self.employee, getdate("2026-03-01"), getdate("2026-03-31"),
			MEAL, structure, "Monthly", None))
		self.assertIn("not in a valid Payroll Period", frappe.message_log[-1].get("message"))

	def test_earning_components(self):
		args = ("Salary Component", "", "salary_component", 0, 20)
		self.assertEqual(get_earning_components(*args, {"employee": self.employee}), {})
		self.assertCountEqual(get_earning_components(*args, {"employee": self.employee, "date": "2026-03-31"}),
			((MEAL,), (FUEL,), (MEDICAL,)))
		self.assertRaisesRegex(frappe.ValidationError, "Salary Structure not found",
			get_earning_components, *args, {"employee": self.employee, "date": "2025-12-31"})

	def test_permissions(self):
		frappe.set_user(get_user_without_roles())
		self.addCleanup(frappe.set_user, "Administrator")

		self.assertRaises(frappe.PermissionError, get_max_benefits_remaining_for_form, self.employee, nowdate(), self.payroll_period.name)
		self.assertRaises(frappe.PermissionError, get_max_benefits_for_form, self.employee, nowdate())
		self.assertRaises(frappe.PermissionError, get_earning_components,
			"Salary Component", "", "salary_component", 0, 20, {"employee": self.employee, "date": "2026-03-31"})
