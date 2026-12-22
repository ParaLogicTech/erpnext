# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

from erpnext.hr.doctype.loan.test_loan import create_loan_type
from erpnext.hr.doctype.loan_application.loan_application import make_loan
from erpnext.hr.doctype.salary_structure.test_salary_structure import make_employee


class TestLoanApplication(IntegrationTestCase):
	def setUp(self):
		self.create_loan_type()
		self.applicant = make_employee("kate_loan@loan.com")
		# create_loan_application finds the application by applicant, so the other tests use another one
		self.other_applicant = make_employee("loan_application_tests@loan.com")
		self.create_loan_application()

	def create_loan_type(self):
		if not frappe.db.get_value("Loan Type", "Home Loan"):
			frappe.get_doc({
				"doctype": "Loan Type",
				"loan_name": "Home Loan",
				"maximum_loan_amount": 500000,
				"rate_of_interest": 9.2,
			}).insert()

	def create_loan_application(self):
		# test_loan_totals changes the repayment periods, so an existing application is reset
		existing = frappe.db.get_value("Loan Application", {"applicant": self.applicant}, "name")
		loan_application = frappe.get_doc("Loan Application", existing) if existing else frappe.new_doc("Loan Application")
		loan_application.update({
			"applicant": self.applicant,
			"loan_type": "Home Loan",
			"rate_of_interest": 9.2,
			"loan_amount": 250000,
			"repayment_method": "Repay Over Number of Periods",
			"repayment_periods": 18,
		})
		loan_application.save()

	def test_loan_totals(self):
		loan_application = frappe.get_doc("Loan Application", {"applicant": self.applicant})

		self.assertEqual(loan_application.total_payable_interest, 18599)
		self.assertEqual(loan_application.total_payable_amount, 268599)
		self.assertEqual(loan_application.repayment_amount, 14923)

		loan_application.repayment_periods = 24
		loan_application.save()
		loan_application.reload()

		self.assertEqual(loan_application.total_payable_interest, 24657)
		self.assertEqual(loan_application.total_payable_amount, 274657)
		self.assertEqual(loan_application.repayment_amount, 11445)

	def test_maximum_loan_amount(self):
		self.assertRaisesRegex(frappe.ValidationError, "cannot exceed Maximum Loan Amount",
			make_loan_application, self.other_applicant, "Home Loan", 500001, "Repay Over Number of Periods", repayment_periods=12)

	def test_fixed_amount_repayment_periods(self):
		create_loan_type("_Test 12% Loan", 500000, 12)
		self.assertRaisesRegex(frappe.ValidationError, "Repayment Amount must be greater than 1000",
			make_loan_application, self.other_applicant, "_Test 12% Loan", 100000, "Repay Fixed Amount per Period",
			repayment_amount=1000)

		loan_application = make_loan_application(self.other_applicant, "_Test 12% Loan", 100000, "Repay Fixed Amount per Period",
			repayment_amount=10000)
		self.assertEqual(loan_application.repayment_periods, 11)

		create_loan_type("_Test Interest Free Loan", 500000, 0)
		loan_application = make_loan_application(self.other_applicant, "_Test Interest Free Loan", 1000, "Repay Fixed Amount per Period",
			repayment_amount=300)
		loan_application.reload()
		self.assertEqual(loan_application.repayment_periods, 4)
		self.assertEqual((loan_application.total_payable_interest, loan_application.total_payable_amount), (0, 1000))

	def test_make_loan(self):
		loan_application = make_loan_application(self.other_applicant, "Home Loan", 100000, "Repay Over Number of Periods",
			repayment_periods=12)
		self.assertRaises(frappe.ValidationError, make_loan, loan_application.name)

		loan_application.submit()
		loan = make_loan(loan_application.name)
		self.assertEqual(
			(loan.applicant_type, loan.applicant, loan.loan_type, loan.loan_amount, loan.repayment_method,
				loan.repayment_periods, loan.rate_of_interest, loan.monthly_repayment_amount),
			("Employee", self.other_applicant, "Home Loan", 100000, "Repay Over Number of Periods",
				12, 9.2, loan_application.repayment_amount),
		)


def make_loan_application(
	applicant,
	loan_type,
	loan_amount,
	repayment_method,
	repayment_periods=None,
	repayment_amount=None,
):
	loan_application = frappe.get_doc({
		"doctype": "Loan Application",
		"applicant_type": "Employee",
		"applicant": applicant,
		"loan_type": loan_type,
		"loan_amount": loan_amount,
		"repayment_method": repayment_method,
		"repayment_periods": repayment_periods,
		"repayment_amount": repayment_amount,
	})
	loan_application.insert()

	return loan_application
