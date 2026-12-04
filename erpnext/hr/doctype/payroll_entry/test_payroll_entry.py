# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from collections import defaultdict

import frappe
from dateutil.relativedelta import relativedelta
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt

import erpnext
from erpnext.accounts.utils import get_fiscal_year, getdate, nowdate
from erpnext.hr.doctype.additional_salary.test_additional_salary import make_additional_salary
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.employee_advance.test_employee_advance import make_advance, pay_advance
from erpnext.hr.doctype.loan.test_loan import create_loan, create_loan_type, make_loan
from erpnext.hr.doctype.payroll_entry.payroll_entry import (
	get_end_date,
	get_month_details,
	get_payroll_entries_for_jv,
	get_start_end_dates,
)
from erpnext.hr.doctype.salary_slip.test_salary_slip import (
	create_account,
	get_salary_component_account,
	make_deduction_salary_component,
	make_earning_salary_component,
)
from erpnext.hr.doctype.salary_structure.test_salary_structure import (
	create_salary_structure_assignment,
	make_salary_structure,
)

PAYROLL_BRANCH = "_Test Payroll Entry Branch"
PAYROLL_STRUCTURE = "_Test Payroll Entry Salary Structure"


class TestPayrollEntry(FrappeTestCase):
	def setUp(self):
		# submitting salary slips sets it for the rest of the request, which is the whole test run here
		self.addCleanup(setattr, frappe.flags, "via_payroll_entry", False)
		for dt in ["Salary Slip", "Salary Component", "Salary Component Account", "Payroll Entry", "Loan"]:
			frappe.db.sql("delete from `tab%s`" % dt)

		make_earning_salary_component(setup=True)
		make_deduction_salary_component(setup=True)

		# Employees left by other tests may have no holiday list of their own
		holiday_list = make_holiday("Payroll Entry Test Holiday List")
		frappe.db.set_value("Company", erpnext.get_default_company(), "default_holiday_list", holiday_list)
		frappe.db.set_single_value("HR Settings", "email_salary_slip_to_employee", 0)

	def test_payroll_entry(self):  # pylint: disable=no-self-use
		company = erpnext.get_default_company()
		for data in frappe.get_all("Salary Component", fields=["name"]):
			if not frappe.db.get_value("Salary Component Account",
				{"parent": data.name, "company": company}, "name"):
				get_salary_component_account(data.name)

		employee = frappe.db.get_value("Employee", {"company": company})
		make_salary_structure("_Test Salary Structure", "Monthly", employee)
		dates = get_start_end_dates("Monthly", nowdate())
		if not frappe.db.get_value("Salary Slip", {"start_date": dates.start_date, "end_date": dates.end_date}):
			make_payroll_entry(start_date=dates.start_date, end_date=dates.end_date)

	def test_get_end_date(self):
		self.assertEqual(get_end_date("2017-01-01", "monthly"), {"end_date": "2017-01-31"})
		self.assertEqual(get_end_date("2017-02-01", "monthly"), {"end_date": "2017-02-28"})
		self.assertEqual(get_end_date("2017-02-01", "fortnightly"), {"end_date": "2017-02-14"})
		self.assertEqual(get_end_date("2017-02-01", "bimonthly"), {"end_date": ""})
		self.assertEqual(get_end_date("2017-01-01", "bimonthly"), {"end_date": ""})
		self.assertEqual(get_end_date("2020-02-15", "bimonthly"), {"end_date": ""})
		self.assertEqual(get_end_date("2017-02-15", "monthly"), {"end_date": "2017-03-14"})
		self.assertEqual(get_end_date("2017-02-15", "daily"), {"end_date": "2017-02-15"})

	def test_loan(self):

		branch = "Test Employee Branch"
		applicant = make_employee("test_employee@loan.com")
		company = erpnext.get_default_company()
		holiday_list = make_holiday("test holiday for loan")

		company_doc = frappe.get_doc("Company", company)
		if not company_doc.default_payroll_payable_account:
			company_doc.default_payroll_payable_account = frappe.db.get_value("Account",
				{"company": company, "root_type": "Liability", "account_type": ""}, "name")
			company_doc.save()

		if not frappe.db.exists("Branch", branch):
			frappe.get_doc({
				"doctype": "Branch",
				"branch": branch,
			}).insert()

		employee_doc = frappe.get_doc("Employee", applicant)
		employee_doc.branch = branch
		employee_doc.holiday_list = holiday_list
		employee_doc.save()

		loan = create_loan(applicant,
			"Personal Loan", 280000, "Repay Over Number of Periods", 20)
		loan.repay_from_salary = 1
		loan.submit()
		salary_structure = "Test Salary Structure for Loan"
		make_salary_structure(salary_structure, "Monthly", employee_doc.name)

		dates = get_start_end_dates("Monthly", nowdate())
		make_payroll_entry(start_date=dates.start_date,
			end_date=dates.end_date, branch=branch)

		name = frappe.db.get_value("Salary Slip",
			{"posting_date": nowdate(), "employee": applicant}, "name")

		salary_slip = frappe.get_doc("Salary Slip", name)
		for row in salary_slip.loans:
			if row.loan == loan.name:
				interest_amount = (280000 * 8.4) / (12 * 100)
				principal_amount = loan.monthly_repayment_amount - interest_amount
				self.assertEqual(row.interest_amount, interest_amount)
				self.assertEqual(row.principal_amount, principal_amount)
				self.assertEqual(row.repayment_amount,
					interest_amount + principal_amount)

		if salary_slip.docstatus == 0:
			frappe.delete_doc("Salary Slip", name)

	def test_employee_selection(self):
		structure = setup_payroll()
		dates = get_start_end_dates("Monthly", nowdate())

		included = make_payroll_employee("pe_included@payroll.com", structure)
		make_payroll_employee("pe_other_branch@payroll.com", structure, branch=None)
		make_payroll_employee("pe_joins_after@payroll.com", structure, date_of_joining=add_days(dates.end_date, 1))
		make_payroll_employee("pe_relieved_before@payroll.com", structure, relieving_date=add_days(dates.start_date, -1))
		make_payroll_employee("pe_inactive@payroll.com", structure, status="Inactive")
		make_payroll_employee("pe_later_assignment@payroll.com", structure, assignment_from=add_days(dates.end_date, 1))
		make_payroll_employee("pe_no_assignment@payroll.com", None)

		payroll_entry = new_payroll_entry(dates)
		payroll_entry.fill_employee_details()
		self.assertEqual([d.employee for d in payroll_entry.employees], [included])
		self.assertEqual(payroll_entry.number_of_employees, 1)

		payroll_entry.department = frappe.db.get_value("Department",
			{"name": ("!=", frappe.db.get_value("Employee", included, "department"))})
		self.assertRaisesRegex(frappe.ValidationError, "No Employees for the mentioned criteria", payroll_entry.fill_employee_details)

		payroll_entry.department = None
		payroll_entry.start_date = None
		self.assertRaisesRegex(frappe.ValidationError, "Please set Start Date", payroll_entry.fill_employee_details)

	def test_salary_slips_and_accrual(self):
		structure = setup_payroll()
		dates = get_start_end_dates("Monthly", nowdate())
		employees = [
			make_payroll_employee("pe_first@payroll.com", structure),
			make_payroll_employee("pe_second@payroll.com", structure),
		]
		negative_pay = make_payroll_employee("pe_negative_pay@payroll.com", structure)
		make_additional_salary(negative_pay, "Professional Tax", 10000000, dates.start_date)

		payroll_entry = submit_payroll_entry(dates)
		self.assertTrue(payroll_entry.salary_slips_created)
		self.assertEqual(get_salary_slips(payroll_entry), {employee: 0 for employee in [*employees, negative_pay]})

		# Employees who have a slip for the period don't get another one
		payroll_entry.create_salary_slips()
		self.assertEqual(len(get_salary_slips(payroll_entry)), 3)

		payroll_entry.submit_salary_slips()
		payroll_entry.reload()
		self.assertTrue(payroll_entry.salary_slips_submitted)
		self.assertEqual(get_salary_slips(payroll_entry), {employees[0]: 1, employees[1]: 1, negative_pay: 0})

		salary_slips = [frappe.get_doc("Salary Slip", {"payroll_entry": payroll_entry.name, "employee": d}) for d in employees]
		journal_entry = frappe.get_doc("Journal Entry", salary_slips[0].journal_entry)
		self.assertEqual(journal_entry.docstatus, 1)
		self.assertEqual(salary_slips[1].journal_entry, journal_entry.name)

		for component_type, amount_field in (("earnings", "debit_in_account_currency"), ("deductions", "credit_in_account_currency")):
			expected = defaultdict(float)
			for salary_slip in salary_slips:
				for d in salary_slip.get(component_type):
					if not d.do_not_include_in_total:
						expected[f"{d.salary_component} Salary Component"] += d.amount

			actual = defaultdict(float)
			for d in journal_entry.accounts:
				if d.user_remark in expected:
					actual[d.user_remark] += d.get(amount_field)

			self.assertEqual({k: flt(v, 2) for k, v in actual.items()}, {k: flt(v, 2) for k, v in expected.items()})

		payable_account = frappe.get_cached_value("Company", payroll_entry.company, "default_payroll_payable_account")
		payable = sum(d.credit_in_account_currency for d in journal_entry.accounts if d.account == payable_account)
		self.assertEqual(flt(payable, 2), flt(sum(d.rounded_total for d in salary_slips), 2))

		payroll_entry.cancel()
		self.assertEqual(get_salary_slips(payroll_entry), {employees[0]: 2, employees[1]: 2})
		self.assertEqual(frappe.db.get_value("Journal Entry", journal_entry.name, "docstatus"), 2)

	def test_salary_slips_created_outside_entry(self):
		structure = setup_payroll()
		dates = get_start_end_dates("Monthly", nowdate())
		own = make_payroll_employee("pe_own@payroll.com", structure)
		draft = make_salary_slip_for_period(make_payroll_employee("pe_manual_draft@payroll.com", structure), dates)
		submitted = make_salary_slip_for_period(make_payroll_employee("pe_manual_submitted@payroll.com", structure), dates)
		submitted.submit()

		payroll_entry = submit_payroll_entry(dates)
		payroll_entry.submit_salary_slips()

		# The entry submits and accrues slips created outside it, and links them
		own_slip = frappe.get_doc("Salary Slip", {"employee": own, "start_date": dates.start_date})
		draft.reload()
		submitted.reload()
		self.assertEqual(draft.docstatus, 1)
		self.assertEqual(
			{(d.payroll_entry, d.journal_entry) for d in (own_slip, draft, submitted)},
			{(payroll_entry.name, own_slip.journal_entry)},
		)

		payroll_entry.cancel()
		self.assertEqual(
			[frappe.db.get_value("Salary Slip", d.name, "docstatus") for d in (own_slip, draft, submitted)],
			[2, 2, 2],
		)

	def test_loan_and_advance_deductions(self):
		structure = setup_payroll()
		dates = get_start_end_dates("Monthly", nowdate())
		employee = make_payroll_employee("pe_deductions@payroll.com", structure)

		create_loan_type("Personal Loan", 500000, 8.4)
		loan = make_loan(employee, "Personal Loan", 12000, "Repay Over Number of Periods", repayment_periods=12)
		loan.repay_from_salary = 1
		loan.submit()
		advance = make_advance(employee, 1000, deduct_from_salary=1)
		pay_advance(advance)

		payroll_entry = submit_payroll_entry(dates)
		payroll_entry.submit_salary_slips()

		salary_slip = frappe.get_doc("Salary Slip", {"payroll_entry": payroll_entry.name})
		loan_row = salary_slip.loans[0]
		self.assertEqual(loan_row.loan_repayment_detail, loan.repayment_schedule[0].name)
		self.assertEqual([(d.employee_advance, d.allocated_amount) for d in salary_slip.advances], [(advance.name, 1000)])

		journal_entry = frappe.get_doc("Journal Entry", salary_slip.journal_entry)
		rows = [(d.account, d.party, d.reference_name, d.credit_in_account_currency) for d in journal_entry.accounts]
		self.assertIn((loan.loan_account, employee, None, loan_row.principal_amount), rows)
		self.assertIn((loan.interest_income_account, None, None, loan_row.interest_amount), rows)
		self.assertIn((advance.advance_account, employee, advance.name, 1000), rows)

		advance.reload()
		self.assertEqual(
			(advance.status, advance.salary_deduction_amount, advance.balance_amount),
			("Deducted from Salary", 1000, 0),
		)
		self.assertEqual(frappe.db.get_value("Repayment Schedule", loan_row.loan_repayment_detail, "paid"), 1)

	def test_payroll_payable_account_required(self):
		structure = setup_payroll()
		dates = get_start_end_dates("Monthly", nowdate())
		make_payroll_employee("pe_payable_account@payroll.com", structure)
		payroll_entry = submit_payroll_entry(dates)

		frappe.db.set_value("Company", payroll_entry.company, "default_payroll_payable_account", None)
		self.assertRaisesRegex(frappe.ValidationError, "Please set Default Payroll Payable Account",
			payroll_entry.submit_salary_slips)

	def test_payments(self):
		structure = setup_payroll()
		dates = get_start_end_dates("Monthly", nowdate())
		if not frappe.db.exists("Bank", "_Test Payroll Bank"):
			frappe.get_doc({"doctype": "Bank", "bank_name": "_Test Payroll Bank"}).insert()

		bank_employee = make_payroll_employee("pe_bank@payroll.com", structure,
			salary_mode="Bank", bank_name="_Test Payroll Bank", bank_ac_no="_Test 123")
		cash_employee = make_payroll_employee("pe_cash@payroll.com", structure, salary_mode="Cash")

		payroll_entry = submit_payroll_entry(dates)
		payroll_entry.submit_salary_slips()
		bank_slip = frappe.get_doc("Salary Slip", {"payroll_entry": payroll_entry.name, "employee": bank_employee})
		cash_slip = frappe.get_doc("Salary Slip", {"payroll_entry": payroll_entry.name, "employee": cash_employee})
		self.assertEqual((bank_slip.bank_amount, cash_slip.cash_amount), (bank_slip.rounded_total, cash_slip.rounded_total))

		modes, banks = payroll_entry.get_disbursement_mode_details()
		self.assertEqual((sorted(modes), banks), (["Bank", "Cash"], ["_Test Payroll Bank"]))

		bank_details = payroll_entry.get_bank_details()
		self.assertEqual(list(bank_details), ["_Test Payroll Bank"])
		self.assertEqual(bank_details["_Test Payroll Bank"].total, bank_slip.bank_amount)
		self.assertEqual([d["employee"] for d in bank_details["_Test Payroll Bank"].employees], [bank_employee])

		self.assertFalse(payroll_entry.payroll_entry_has_bank_entries())

		payment_account = get_payment_account()
		self.assertEqual(
			get_payment_amounts(payroll_entry.make_payment_entry(payment_account, employee=cash_employee)),
			[cash_slip.rounded_total],
		)

		bank_payment = payroll_entry.make_payment_entry(payment_account, salary_mode="Bank", bank_name="_Test Payroll Bank")
		self.assertEqual(get_payment_amounts(bank_payment), [bank_slip.bank_amount])
		submit_payment(bank_payment)
		self.assertFalse(payroll_entry.payroll_entry_has_bank_entries())

		submit_payment(payroll_entry.make_payment_entry(payment_account, salary_mode="Cash"))
		self.assertTrue(payroll_entry.payroll_entry_has_bank_entries())

		# Entries already referenced by a Journal Entry aren't offered again
		other_entry = new_payroll_entry(dates)
		other_entry.insert()
		results = [d[0] for d in get_payroll_entries_for_jv("Payroll Entry", "", "name", 0, 100, None)]
		self.assertIn(other_entry.name, results)
		self.assertNotIn(payroll_entry.name, results)

	def test_attendance_validation(self):
		structure = setup_payroll()
		start_date, end_date = add_days(nowdate(), -3), add_days(nowdate(), -1)
		marked = make_payroll_employee("pe_attendance_marked@payroll.com", structure, assignment_from=start_date)
		unmarked = make_payroll_employee("pe_attendance_unmarked@payroll.com", structure, assignment_from=start_date)

		for i in range(3):
			frappe.get_doc({
				"doctype": "Attendance",
				"employee": marked,
				"attendance_date": add_days(start_date, i),
				"status": "Present",
				"company": erpnext.get_default_company(),
			}).submit()

		payroll_entry = new_payroll_entry(frappe._dict(start_date=start_date, end_date=end_date), validate_attendance=1)
		self.assertEqual([d["employee"] for d in payroll_entry.fill_employee_details()], [unmarked])

		payroll_entry.insert()
		self.assertRaisesRegex(frappe.ValidationError, "Employees left to mark attendance", payroll_entry.submit)

	def test_start_end_dates(self):
		self.assertEqual(get_dates("Monthly", "2050-03-15"), ("2050-03-01", "2050-03-31"))
		self.assertEqual(get_dates("Bimonthly", "2050-03-15"), ("2050-03-01", "2050-03-15"))
		self.assertEqual(get_dates("Bimonthly", "2050-03-16"), ("2050-03-16", "2050-03-31"))
		self.assertEqual(get_dates("Weekly", "2050-03-15"), ("2050-03-15", "2050-03-21"))
		self.assertEqual(get_dates("Fortnightly", "2050-03-15"), ("2050-03-15", "2050-03-28"))
		self.assertEqual(get_dates("Daily", "2050-03-15"), ("2050-03-15", "2050-03-15"))

		fiscal_year = frappe.get_doc({
			"doctype": "Fiscal Year",
			"year": "_Test Fiscal Year 2051-2052",
			"year_start_date": "2051-07-01",
			"year_end_date": "2052-06-30",
		}).insert()

		february = get_month_details(fiscal_year.name, 2)
		self.assertEqual(
			[str(february[k]) for k in ("month_start_date", "month_mid_end_date", "month_mid_start_date", "month_end_date")],
			["2052-02-01", "2052-02-15", "2052-02-16", "2052-02-29"],
		)
		self.assertEqual(str(get_month_details(fiscal_year.name, 8).month_start_date), "2051-08-01")


def make_payroll_entry(**args):
	args = frappe._dict(args)

	payroll_entry = frappe.new_doc("Payroll Entry")
	payroll_entry.company = args.company or erpnext.get_default_company()
	payroll_entry.start_date = args.start_date or "2016-11-01"
	payroll_entry.end_date = args.end_date or "2016-11-30"
	payroll_entry.payment_account = get_payment_account()
	payroll_entry.posting_date = nowdate()
	payroll_entry.payroll_frequency = "Monthly"
	payroll_entry.branch = args.branch or None
	payroll_entry.save()
	payroll_entry.create_salary_slips()
	payroll_entry.submit_salary_slips()
	if payroll_entry.get_salary_slips(docstatus=1):
		payroll_entry.make_payment_entry()

	return payroll_entry


def get_payment_account():
	return frappe.get_value("Account",
		{"account_type": "Cash", "company": erpnext.get_default_company(), "is_group": 0}, "name")


def make_holiday(holiday_list_name):
	if not frappe.db.exists("Holiday List", holiday_list_name):
		current_fiscal_year = get_fiscal_year(nowdate(), as_dict=True)
		dt = getdate(nowdate())

		new_year = dt + relativedelta(month=1, day=1, year=dt.year)
		republic_day = dt + relativedelta(month=1, day=26, year=dt.year)
		test_holiday = dt + relativedelta(month=2, day=2, year=dt.year)

		frappe.get_doc({
			"doctype": "Holiday List",
			"from_date": current_fiscal_year.year_start_date,
			"to_date": current_fiscal_year.year_end_date,
			"holiday_list_name": holiday_list_name,
			"holidays": [{
				"holiday_date": new_year,
				"description": "New Year",
			}, {
				"holiday_date": republic_day,
				"description": "Republic Day",
			}, {
				"holiday_date": test_holiday,
				"description": "Test Holiday",
			}],
		}).insert()

	return holiday_list_name


def setup_payroll():
	company = erpnext.get_default_company()
	set_salary_component_accounts(company)

	if not frappe.get_cached_value("Company", company, "default_payroll_payable_account"):
		frappe.db.set_value("Company", company, "default_payroll_payable_account", frappe.db.get_value("Account",
			{"company": company, "root_type": "Liability", "account_type": "", "is_group": 0}))

	if not frappe.db.exists("Branch", PAYROLL_BRANCH):
		frappe.get_doc({"doctype": "Branch", "branch": PAYROLL_BRANCH}).insert()
	# Employees from earlier tests in the class would be picked up too
	frappe.db.set_value("Employee", {"branch": PAYROLL_BRANCH}, "branch", None)

	return make_salary_structure(PAYROLL_STRUCTURE, "Monthly").name


def set_salary_component_accounts(company):
	account = create_account(company) or frappe.db.get_value("Account",
		"Salary - " + frappe.get_cached_value("Company", company, "abbr"))

	for name in frappe.get_all("Salary Component", pluck="name"):
		salary_component = frappe.get_doc("Salary Component", name)
		rows = [d for d in salary_component.accounts if d.company == company]
		if not rows:
			rows = [salary_component.append("accounts", {"company": company})]

		for d in rows:
			d.default_account = d.default_account or account

		salary_component.save()


def make_payroll_employee(user, salary_structure, branch=PAYROLL_BRANCH, assignment_from=None, **values):
	employee = make_employee(user)
	company = frappe.db.get_value("Employee", employee, "company")
	frappe.db.set_value("Employee", employee, {
		# make_employee takes the first Department, which may belong to another company
		"department": frappe.db.get_value("Department", {"company": company, "is_group": 0}),
		"branch": branch,
		"status": "Active",
		"date_of_joining": "2013-01-01",
		"relieving_date": None,
		"salary_mode": None,
	})
	frappe.db.delete("Salary Structure Assignment", {"employee": employee})

	if salary_structure:
		create_salary_structure_assignment(employee, salary_structure, from_date=assignment_from)
	if values:
		frappe.db.set_value("Employee", employee, values)

	return employee


def new_payroll_entry(dates, **values):
	company = erpnext.get_default_company()
	payroll_entry = frappe.new_doc("Payroll Entry")
	payroll_entry.update({
		"company": company,
		"posting_date": nowdate(),
		"payroll_frequency": "Monthly",
		"start_date": dates.start_date,
		"end_date": dates.end_date,
		"branch": PAYROLL_BRANCH,
		"cost_center": frappe.get_cached_value("Company", company, "cost_center"),
		"payment_account": get_payment_account(),
		**values,
	})

	return payroll_entry


def submit_payroll_entry(dates):
	payroll_entry = new_payroll_entry(dates)
	payroll_entry.fill_employee_details()
	payroll_entry.insert()
	payroll_entry.submit()
	payroll_entry.reload()

	return payroll_entry


def make_salary_slip_for_period(employee, dates):
	return frappe.get_doc({
		"doctype": "Salary Slip",
		"employee": employee,
		"company": erpnext.get_default_company(),
		"payroll_frequency": "Monthly",
		"posting_date": nowdate(),
		"start_date": dates.start_date,
		"end_date": dates.end_date,
	}).insert()


def get_salary_slips(payroll_entry):
	return {
		d.employee: d.docstatus
		for d in frappe.get_all("Salary Slip", {"payroll_entry": payroll_entry.name}, ["employee", "docstatus"])
	}


def get_payment_amounts(journal_entry_names):
	return [frappe.db.get_value("Journal Entry", name, "total_debit") for name in journal_entry_names]


def submit_payment(journal_entry_names):
	for name in journal_entry_names:
		journal_entry = frappe.get_doc("Journal Entry", name)
		journal_entry.cheque_no = "_Test Payroll"
		journal_entry.cheque_date = nowdate()
		journal_entry.submit()


def get_dates(payroll_frequency, start_date):
	dates = get_start_end_dates(payroll_frequency, start_date)
	return str(getdate(dates.start_date)), str(getdate(dates.end_date))
