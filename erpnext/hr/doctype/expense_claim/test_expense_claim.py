# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors and Contributors
# See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, nowdate, random_string

from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import (
	make_employee_reimburse_invoice,
	make_purchase_invoice,
)
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.employee_advance.test_employee_advance import get_advance_account, make_advance, pay_advance
from erpnext.hr.doctype.expense_claim.expense_claim import get_expense_claim, make_bank_entry
from erpnext.projects.doctype.project.test_project import make_project
from erpnext.tests.utils import rollback_to_savepoint

test_records = frappe.get_test_records("Expense Claim")
test_dependencies = ["Employee"]


class TestExpenseClaim(FrappeTestCase):
	def test_total_expense_claim_for_project(self):
		frappe.db.sql("""delete from `tabTask` where project = "_Test Project 1" """)
		frappe.db.sql("""delete from `tabProject` where name = "_Test Project 1" """)
		claims = frappe.db.sql_list("select parent from `tabExpense Claim Detail` where project = '_Test Project 1'")
		if claims:
			frappe.db.delete("Expense Claim Detail", {"parent": ["in", claims]})
			frappe.db.delete("Expense Claim", {"name": ["in", claims]})

		frappe.get_doc({
			"project_name": "_Test Project 1",
			"doctype": "Project",
		}).save()

		frappe.get_doc({
			"doctype": "Task",
			"subject": "_Test Project Task 1",
			"project": "_Test Project 1",
		}).save()

		task_name = frappe.db.get_value("Task", {"project": "_Test Project 1"})
		payable_account = get_payable_account("Wind Power LLC")
		make_expense_claim(payable_account, 300, 200, "Wind Power LLC", "Travel Expenses - WP", "_Test Project 1", task_name)

		self.assertEqual(frappe.db.get_value("Task", task_name, "total_expense_claim"), 200)
		self.assertEqual(frappe.db.get_value("Project", "_Test Project 1", "total_expense_claim"), 200)

		expense_claim2 = make_expense_claim(payable_account, 600, 500, "Wind Power LLC", "Travel Expenses - WP", "_Test Project 1", task_name)

		self.assertEqual(frappe.db.get_value("Task", task_name, "total_expense_claim"), 700)
		self.assertEqual(frappe.db.get_value("Project", "_Test Project 1", "total_expense_claim"), 700)

		expense_claim2.cancel()
		frappe.delete_doc("Expense Claim", expense_claim2.name)

		self.assertEqual(frappe.db.get_value("Task", task_name, "total_expense_claim"), 200)
		self.assertEqual(frappe.db.get_value("Project", "_Test Project 1", "total_expense_claim"), 200)

	def test_expense_claim_status(self):
		payable_account = get_payable_account("Wind Power LLC")
		expense_claim = make_expense_claim(payable_account, 300, 200, "Wind Power LLC", "Travel Expenses - WP")

		je_dict = make_bank_entry("Expense Claim", expense_claim.name)
		je = frappe.get_doc(je_dict)
		je.posting_date = nowdate()
		je.cheque_no = random_string(5)
		je.cheque_date = nowdate()
		je.submit()

		expense_claim = frappe.get_doc("Expense Claim", expense_claim.name)
		self.assertEqual(expense_claim.status, "Paid")

		je.cancel()
		expense_claim = frappe.get_doc("Expense Claim", expense_claim.name)
		self.assertEqual(expense_claim.status, "Unpaid")

	def test_expense_claim_gl_entry(self):
		payable_account = get_payable_account("Wind Power LLC")
		expense_claim = make_expense_claim(payable_account, 300, 200, "Wind Power LLC", "Travel Expenses - WP")
		expense_claim.submit()

		gl_entries = frappe.db.sql("""select account, debit, credit
			from `tabGL Entry` where voucher_type='Expense Claim' and voucher_no=%s
			order by account asc""", expense_claim.name, as_dict=1)

		self.assertTrue(gl_entries)

		expected_values = dict((d[0], d) for d in [
			[payable_account, 0.0, 200.0],
			["Travel Expenses - WP", 200.0, 0.0],
		])

		for gle in gl_entries:
			self.assertEqual(expected_values[gle.account][0], gle.account)
			self.assertEqual(expected_values[gle.account][1], gle.debit)
			self.assertEqual(expected_values[gle.account][2], gle.credit)

	def test_rejected_expense_claim(self):
		payable_account = get_payable_account("Wind Power LLC")
		expense_claim = frappe.get_doc({
			 "doctype": "Expense Claim",
			 "employee": "_T-Employee-00001",
			 "payable_account": payable_account,
			 "approval_status": "Rejected",
			 "expenses":
			 	[{"expense_type": "Travel", "expense_account": "Travel Expenses - WP", "claim_amount": 300, "sanctioned_amount": 200}],
		})
		expense_claim.submit()

		self.assertEqual(expense_claim.status, "Rejected")
		self.assertEqual(expense_claim.total_sanctioned_amount, 0.0)

		gl_entry = frappe.get_all("GL Entry", {"voucher_type": "Expense Claim", "voucher_no": expense_claim.name})
		self.assertEqual(len(gl_entry), 0)


class TestExpenseClaimAdvancesAndInvoices(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = "_Test Company"
		cls.employee = make_employee("_test_expense_claim_advances@example.com", company=cls.company)
		cls.other_employee = make_employee("_test_expense_claim_other@example.com", company=cls.company)
		cls.invoiced_expense_type = make_invoiced_expense_type()

	def assert_submit_refused(self, doc, message):
		# a failed submit leaves the document submitted in the database until the request is rolled back
		frappe.db.savepoint("expense_claim_submit")
		try:
			self.assertRaisesRegex(frappe.ValidationError, message, doc.submit)
		finally:
			rollback_to_savepoint("expense_claim_submit")
		doc.reload()

	def make_paid_advance(self, amount, employee=None, days_ago=0, **values):
		advance = make_advance(employee or self.employee, amount, advance_account=get_advance_account(self.company),
			company=self.company, posting_date=add_days(nowdate(), -days_ago), **values)
		pay_advance(advance)
		advance.load_from_db()
		return advance

	def make_claim(self, expenses, **values):
		expense_account = frappe.db.get_value("Account", {"company": self.company, "root_type": "Expense", "is_group": 0})
		return frappe.get_doc({
			"doctype": "Expense Claim",
			"employee": self.employee,
			"company": self.company,
			"payable_account": get_advance_account(self.company),
			"approval_status": "Approved",
			"expenses": [{
				"expense_type": "Travel",
				"expense_account": expense_account,
				"claim_amount": amount,
				"sanctioned_amount": amount,
				"project": project,
			} for amount, project in expenses],
			**values,
		})

	def test_advances_allocated_by_project(self):
		project = make_project({"project_name": "_Test Expense Claim Project"}).name
		advances = [
			self.make_paid_advance(250, project=project, days_ago=3),
			self.make_paid_advance(100, project=project, days_ago=2),
			self.make_paid_advance(500, days_ago=1),
		]

		claim = self.make_claim([(300, project), (100, None)])
		claim.set_advances()

		# oldest first, each up to what is left of its project's expenses and of the claim
		allocated = {d.reference_name: d.allocated_amount for d in claim.advances}
		self.assertEqual([allocated[d.name] for d in advances], [250, 50, 100])

		claim.submit()
		self.assertEqual(claim.outstanding_amount, 0)
		self.assertEqual([frappe.db.get_value("Employee Advance", d.name, "balance_amount") for d in advances], [0, 50, 400])

	def test_advance_checks(self):
		advance = self.make_paid_advance(200)
		other_advance = self.make_paid_advance(200, employee=self.other_employee)

		def claim_against(advance, allocated_amount, **values):
			claim = self.make_claim([(300, None)], **values)
			claim.append("advances", {
				"reference_type": "Employee Advance",
				"reference_name": advance.name,
				"allocated_amount": allocated_amount,
			})
			return claim

		self.assertRaisesRegex(frappe.ValidationError, "cannot be greater than the Unclaimed Amount",
			claim_against(advance, 250).insert)
		self.assertRaisesRegex(frappe.ValidationError, "is not the same as",
			claim_against(other_advance, 100).insert)
		self.assertRaisesRegex(frappe.ValidationError, "does not match the Expense Claim's Payable Account",
			claim_against(advance, 100, payable_account=get_payable_account(self.company)).insert)

	def test_claim_from_advance(self):
		advance = self.make_paid_advance(300)
		claim = get_expense_claim("Employee Advance", advance.name)
		self.assertEqual((claim.employee, claim.payable_account), (self.employee, advance.advance_account))
		self.assertEqual([(d.reference_name, d.allocated_amount) for d in claim.advances], [(advance.name, 300)])

		claim.append("expenses", self.make_claim([(300, None)]).expenses[0])
		claim.approval_status = "Approved"
		claim.submit()
		self.assertEqual(frappe.db.get_value("Employee Advance", advance.name, "balance_amount"), 0)

	def test_expense_paying_a_purchase_invoice(self):
		pi = make_purchase_invoice(company=self.company, qty=1, rate=300, do_not_submit=True)
		claim = self.make_claim([(300, None)], payable_account=get_payable_account(pi.company))
		claim.expenses[0].expense_type = self.invoiced_expense_type
		claim.expenses[0].expense_account = None
		self.assertRaisesRegex(frappe.ValidationError, "Purchase Invoice must be selected", claim.insert)

		claim.expenses[0].purchase_invoice = pi.name
		claim.insert()
		self.assertEqual(
			(claim.expenses[0].expense_account, claim.expenses[0].party_type, claim.expenses[0].party),
			(pi.credit_to, "Supplier", pi.supplier),
		)
		self.assert_submit_refused(claim, "is not submitted")

		pi.submit()
		claim.expenses[0].claim_amount = claim.expenses[0].sanctioned_amount = 400
		claim.save()
		self.assert_submit_refused(claim, "cannot be greater than the Outstanding Amount")

		# the employee paid the supplier: the claim settles the invoice
		claim.expenses[0].claim_amount = claim.expenses[0].sanctioned_amount = 300
		claim.submit()
		self.assertEqual(frappe.db.get_value("Purchase Invoice", pi.name, "outstanding_amount"), 0)
		self.assertEqual(claim.outstanding_amount, 300)

	@change_settings("HR Settings", {"enable_employee_reimbursement": 1, "default_expense_claim_type": "_Test Invoiced Expense"})
	def test_claim_from_employee_reimburse_advance(self):
		pi = make_employee_reimburse_invoice(self.employee, company=self.company)
		pi.submit()
		advance = frappe.get_doc("Employee Advance", {"purchase_invoice": pi.name})

		claim = get_expense_claim("Employee Advance", advance.name)
		self.assertEqual(claim.cost_center, advance.cost_center)
		self.assertEqual(len(claim.expenses), 1)

		expense = claim.expenses[0]
		self.assertEqual(
			(expense.expense_type, expense.requires_purchase_invoice, expense.description, expense.claim_amount),
			(self.invoiced_expense_type, 1, advance.purpose, advance.advance_amount),
		)
		self.assertEqual(
			(expense.purchase_invoice, expense.expense_account, expense.party_type, expense.party, expense.cost_center),
			(pi.name, pi.credit_to, "Supplier", pi.supplier, advance.cost_center),
		)

	@change_settings("HR Settings", {"enable_employee_reimbursement": 1, "default_expense_claim_type": None})
	def test_claim_from_employee_reimburse_advance_without_default_type(self):
		pi = make_employee_reimburse_invoice(self.employee, company=self.company)
		pi.submit()
		advance = frappe.get_doc("Employee Advance", {"purchase_invoice": pi.name})

		claim = get_expense_claim("Employee Advance", advance.name)
		self.assertEqual((claim.cost_center, claim.expenses), (advance.cost_center, []))


def make_invoiced_expense_type():
	if not frappe.db.exists("Expense Claim Type", "_Test Invoiced Expense"):
		frappe.get_doc({
			"doctype": "Expense Claim Type",
			"expense_type": "_Test Invoiced Expense",
			"requires_purchase_invoice": 1,
		}).insert()

	return "_Test Invoiced Expense"


def get_payable_account(company):
	return frappe.get_cached_value("Company", company, "default_payable_account")


def make_expense_claim(payable_account, claim_amount, sanctioned_amount, company, account, project=None, task_name=None):
	employee = frappe.db.get_value("Employee", {"status": "Active"})
	expense_claim = frappe.get_doc({
		 "doctype": "Expense Claim",
		 "employee": employee,
		 "payable_account": payable_account,
		 "approval_status": "Approved",
		 "company": company,
		 "expenses":
			[{
				"expense_type": "Travel", "expense_account": account, "claim_amount": claim_amount,
				"sanctioned_amount": sanctioned_amount, "project": project, "task": task_name,
			}],
		})

	expense_claim.submit()
	return expense_claim
