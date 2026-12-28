import frappe
from frappe.tests import IntegrationTestCase

from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.report.salary_register.salary_register import execute

COMPANY = "_Test Company"
BASIC = "_Test Register Basic"
ALLOWANCE = "_Test Register Allowance"
TAX = "_Test Register Tax"


def make_component(name, abbr, component_type):
	if not frappe.db.exists("Salary Component", name):
		frappe.get_doc({
			"doctype": "Salary Component",
			"salary_component": name,
			"salary_component_abbr": abbr,
			"type": component_type,
		}).insert()


class TestSalaryRegister(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.employee = make_employee("test_salary_register@example.com", COMPANY)
		cls.other_employee = make_employee("test_salary_register_2@example.com", COMPANY)
		make_component(BASIC, "_TRB", "Earning")
		make_component(ALLOWANCE, "_TRA", "Earning")
		make_component(TAX, "_TRT", "Deduction")

	def setUp(self):
		frappe.db.savepoint("before_test_salary_register")
		self.addCleanup(frappe.db.rollback, save_point="before_test_salary_register")

	def make_slip(self, employee=None, docstatus=1, start_date="2045-01-01", end_date="2045-01-31",
			earnings=None, deductions=None, **kwargs):
		earnings = earnings if earnings is not None else [(BASIC, 1000)]
		deductions = deductions if deductions is not None else [(TAX, 100)]
		gross_pay = sum(amount for c, amount in earnings)
		total_deduction = sum(amount for c, amount in deductions)

		slip = frappe.get_doc({
			"doctype": "Salary Slip",
			"name": frappe.generate_hash(length=10),
			"employee": employee or self.employee,
			"employee_name": frappe.db.get_value("Employee", employee or self.employee, "employee_name"),
			"company": COMPANY,
			"posting_date": end_date,
			"start_date": start_date,
			"end_date": end_date,
			"docstatus": docstatus,
			"total_working_days": 31,
			"payment_days": 31,
			"gross_pay": gross_pay,
			"total_deduction": total_deduction,
			"total_loan_repayment": 0,
			"total_advance_amount": 0,
			"net_pay": gross_pay - total_deduction,
			"rounded_total": gross_pay - total_deduction,
			**kwargs,
		})
		slip.db_insert()
		for parentfield, rows in (("earnings", earnings), ("deductions", deductions)):
			for component, amount in rows:
				slip.append(parentfield, {"salary_component": component, "amount": amount}).db_insert()

		return slip

	def run_report(self, **filters):
		return execute(frappe._dict({
			"company": COMPANY,
			"from_date": "2045-01-01",
			"to_date": "2045-03-31",
			**filters,
		}))

	def get_rows(self, **filters):
		return {row.salary_slip_id: row for row in self.run_report(**filters)[1]}

	def get_fieldnames(self, **filters):
		return [c["fieldname"] for c in self.run_report(**filters)[0]]

	def test_salary_slip_rows(self):
		slip = self.make_slip(
			earnings=[(BASIC, 1000), (ALLOWANCE, 0)],
			deductions=[(TAX, 100)],
			total_loan_repayment=50,
			total_advance_amount=25,
			salary_mode="Cash",
			cash_amount=825,
		)
		row = self.get_rows()[slip.name]

		self.assertEqual(
			(row.employee, row.gross_pay, row["_test_register_basic"], row["_test_register_tax"]),
			(self.employee, 1000, 1000, 100),
		)
		self.assertEqual(
			(row.loan_repayment, row.advance_deduction, row.total_deduction, row.cash_amount, row.bank_amount),
			(50, 25, 175, 825, None),
		)

		# only components with an amount get a column
		fieldnames = self.get_fieldnames()
		self.assertIn("_test_register_basic", fieldnames)
		self.assertNotIn("_test_register_allowance", fieldnames)
		self.assertLess(fieldnames.index("_test_register_basic"), fieldnames.index("gross_pay"))
		self.assertLess(fieldnames.index("gross_pay"), fieldnames.index("_test_register_tax"))

	def test_repeated_component_is_summed(self):
		slip = self.make_slip(earnings=[(BASIC, 1000), (BASIC, 200)])
		self.assertEqual(self.get_rows()[slip.name]["_test_register_basic"], 1200)

	def test_translated_component_labels(self):
		frappe.get_doc({
			"doctype": "Translation",
			"language": "de",
			"source_text": BASIC,
			"translated_text": "_Test Grundgehalt",
		}).insert()
		self.addCleanup(frappe.clear_cache)
		self.addCleanup(setattr, frappe.local, "lang", frappe.local.lang)
		frappe.local.lang = "de"

		self.make_slip()
		columns, data = self.run_report()
		self.assertIn("_Test Grundgehalt", [c["label"] for c in columns])
		self.assertEqual(data[0]["_test_register_basic"], 1000)

	def test_filters(self):
		draft = self.make_slip(docstatus=0)
		submitted = self.make_slip(self.other_employee)
		cancelled = self.make_slip(docstatus=2)
		later = self.make_slip(start_date="2045-04-01", end_date="2045-04-30")
		# ends after the To date
		overlapping = self.make_slip(start_date="2045-03-15", end_date="2045-04-14")

		# without a status, as with the default "Draft and Submitted", cancelled slips are left out
		for docstatus in (None, "Draft and Submitted"):
			with self.subTest(docstatus=docstatus):
				self.assertCountEqual(self.get_rows(docstatus=docstatus), [draft.name, submitted.name])

		self.assertCountEqual(self.get_rows(docstatus="Draft"), [draft.name])
		self.assertCountEqual(self.get_rows(docstatus="Cancelled"), [cancelled.name])
		self.assertCountEqual(self.get_rows(employee=self.other_employee), [submitted.name])
		self.assertCountEqual(self.get_rows(to_date="2045-04-30", docstatus="Submitted"),
			[submitted.name, later.name, overlapping.name])
		self.assertCountEqual(self.get_rows(from_date="2045-02-01"), [])
		self.assertEqual(self.run_report(company="_Test Company 1"), ([], []))

	def test_optional_columns(self):
		self.make_slip(self.other_employee, salary_mode="Bank", bank_name="_Test Bank", bank_amount=800)
		# no slip has a branch
		self.assertNotIn("branch", self.get_fieldnames(show_branch=1))

		slip = self.make_slip(branch="_Test Register Branch", late_days=2, salary_mode="Bank", bank_amount=900)
		self.assertEqual(self.get_rows()[slip.name]["bank_amount_unknown_bank"], 900)

		fieldnames = self.get_fieldnames()
		for fieldname in ("branch", "date_of_joining", "total_working_days", "start_date", "leave_without_pay"):
			self.assertNotIn(fieldname, fieldnames)
		self.assertIn("late_days", fieldnames)
		self.assertIn("bank_amount_unknown_bank", fieldnames)
		self.assertIn("bank_amount__test_bank", fieldnames)

		fieldnames = self.get_fieldnames(show_branch=1, show_department=1, show_date_of_joining=1, show_working_days=1)
		for fieldname in ("branch", "date_of_joining", "total_working_days"):
			self.assertIn(fieldname, fieldnames)
		# no slip has a department
		self.assertNotIn("department", fieldnames)

		# period columns once slips cover different periods
		self.make_slip(start_date="2045-02-01", end_date="2045-02-28")
		self.assertIn("start_date", self.get_fieldnames())

	def test_employee_name_column(self):
		self.addCleanup(frappe.db.set_single_value, "HR Settings", "emp_created_by",
			frappe.db.get_single_value("HR Settings", "emp_created_by"))
		self.make_slip()

		frappe.db.set_single_value("HR Settings", "emp_created_by", "Naming Series")
		self.assertIn("employee_name", self.get_fieldnames())

		frappe.db.set_single_value("HR Settings", "emp_created_by", "Full Name")
		self.assertNotIn("employee_name", self.get_fieldnames())

	def test_group_by(self):
		self.make_slip(branch="_Test Register Branch 1")
		self.make_slip(self.other_employee, branch="_Test Register Branch 1", earnings=[(BASIC, 2000)])
		self.make_slip(self.other_employee, branch="_Test Register Branch 2", start_date="2045-02-01",
			end_date="2045-02-28")

		self.assertEqual(self.run_report(group_by_1=None)[1][0].get("_isGroup"), None)

		total = self.run_report(group_by_1="Group by Branch")[1][0]
		self.assertEqual((total.totals["employee"], total.totals["gross_pay"]), ("'Total'", 4000))
		# days aren't added up
		self.assertNotIn("payment_days", total.totals)

		branches = {group.group_value: group for group in total.rows}
		self.assertEqual(
			[(group.totals["employee"], group.totals["gross_pay"], len(group.rows)) for group in branches.values()],
			[("'Branch: _Test Register Branch 1'", 3000, 2), ("'Branch: _Test Register Branch 2'", 1000, 1)],
		)
