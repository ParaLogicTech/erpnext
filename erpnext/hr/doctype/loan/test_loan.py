# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, getdate, nowdate

import erpnext
from erpnext.hr.doctype.loan.loan import make_jv_entry, make_repayment_entry
from erpnext.hr.doctype.salary_structure.test_salary_structure import make_employee


class TestLoan(IntegrationTestCase):
	def setUp(self):
		create_loan_type("Personal Loan", 500000, 8.4)
		create_loan_type("_Test Interest Free Loan", 500000, 0)
		self.applicant = make_employee("robert_loan@loan.com")
		create_loan(self.applicant, "Personal Loan", 280000, "Repay Over Number of Periods", 20)
		# create_loan finds the loan by applicant, so the other tests use another one
		self.other_applicant = make_employee("loan_tests@loan.com")

	def test_loan(self):
		loan = frappe.get_doc("Loan", {"applicant": self.applicant})
		self.assertEqual(loan.monthly_repayment_amount, 15052)
		self.assertEqual(loan.total_interest_payable, 21034)
		self.assertEqual(loan.total_payment, 301034)

		schedule = loan.repayment_schedule

		self.assertEqual(len(schedule), 20)

		for idx, principal_amount, interest_amount, balance_loan_amount in [[3, 13369, 1683, 227079], [19, 14941, 105, 0], [17, 14740, 312, 29785]]:
			self.assertEqual(schedule[idx].principal_amount, principal_amount)
			self.assertEqual(schedule[idx].interest_amount, interest_amount)
			self.assertEqual(schedule[idx].balance_loan_amount, balance_loan_amount)

		loan.repayment_method = "Repay Fixed Amount per Period"
		loan.monthly_repayment_amount = 14000
		loan.save()

		self.assertEqual(len(loan.repayment_schedule), 22)
		self.assertEqual(loan.total_interest_payable, 22712)
		self.assertEqual(loan.total_payment, 302712)

	def test_repayment_method_validation(self):
		self.assertRaisesRegex(frappe.ValidationError, "Please enter Repayment Periods",
			make_loan, self.other_applicant, "Personal Loan", 1000, "Repay Over Number of Periods")
		self.assertRaisesRegex(frappe.ValidationError, "Please enter repayment Amount",
			make_loan, self.other_applicant, "Personal Loan", 1000, "Repay Fixed Amount per Period")
		self.assertRaisesRegex(frappe.ValidationError, "cannot be greater than Loan Amount",
			make_loan, self.other_applicant, "Personal Loan", 1000, "Repay Fixed Amount per Period", monthly_repayment_amount=1001)

	def test_interest_free_schedule(self):
		loan = make_loan(self.other_applicant, "_Test Interest Free Loan", 1000, "Repay Fixed Amount per Period",
			monthly_repayment_amount=300, repayment_start_date="2025-01-31")

		self.assertEqual(loan.rate_of_interest, 0)
		self.assertEqual(loan.repayment_periods, 4)
		self.assertEqual(get_schedule(loan), [
			("2025-01-31", 300, 0, 300, 700),
			("2025-02-28", 300, 0, 300, 400),
			("2025-03-31", 300, 0, 300, 100),
			("2025-04-30", 100, 0, 100, 0),
		])
		self.assertEqual((loan.total_payment, loan.total_interest_payable, loan.total_amount_paid), (1000, 0, 0))

		loan = make_loan(self.other_applicant, "_Test Interest Free Loan", 1000, "Repay Over Number of Periods",
			repayment_periods=3, repayment_start_date="2025-01-31")

		self.assertEqual(loan.monthly_repayment_amount, 334)
		self.assertEqual([d[1] for d in get_schedule(loan)], [334, 334, 332])

	def test_change_interest_free_schedule(self):
		loan = make_loan(self.other_applicant, "_Test Interest Free Loan", 1000, "Repay Fixed Amount per Period",
			monthly_repayment_amount=300, submit=True)

		loan.repayment_schedule[0].principal_amount = 200
		loan.repayment_schedule[1].principal_amount = 400
		loan.save()
		self.assertEqual([(d.principal_amount, d.total_payment, d.balance_loan_amount) for d in loan.repayment_schedule], [
			(200, 200, 800),
			(400, 400, 400),
			(300, 300, 100),
			(100, 100, 0),
		])
		self.assertEqual(loan.total_payment, 1000)

		loan.repayment_schedule[0].principal_amount = 100
		self.assertRaisesRegex(frappe.ValidationError, "does not match Loan Amount", loan.save)

	def test_paid_schedule_cannot_change(self):
		loan = make_loan(self.other_applicant, "_Test Interest Free Loan", 1000, "Repay Fixed Amount per Period",
			monthly_repayment_amount=300, submit=True)
		frappe.db.set_value("Repayment Schedule", loan.repayment_schedule[0].name, "paid", 1)

		loan.reload()
		loan.repayment_schedule[0].principal_amount = 200
		loan.repayment_schedule[1].principal_amount = 400
		self.assertRaisesRegex(frappe.ValidationError, "Row 1: Cannot change repayment schedule because it is already paid", loan.save)

		loan.reload()
		loan.repayment_schedule[0].payment_date = add_days(loan.repayment_schedule[0].payment_date, 1)
		self.assertRaisesRegex(frappe.ValidationError, "already paid", loan.save)

		loan.reload()
		paid_row = loan.repayment_schedule[0]
		loan.remove(paid_row)
		loan.repayment_schedule[0].principal_amount = 600
		self.assertRaisesRegex(frappe.ValidationError, "Cannot remove paid schedule", loan.save)

		# Unpaid rows can still change
		loan.reload()
		loan.repayment_schedule[1].principal_amount = 200
		loan.repayment_schedule[2].principal_amount = 400
		loan.save()
		self.assertEqual(loan.total_amount_paid, 300)

	def test_interest_schedule_cannot_change(self):
		loan = make_loan(self.other_applicant, "Personal Loan", 1000, "Repay Over Number of Periods", repayment_periods=2, submit=True)

		loan.repayment_schedule[0].principal_amount -= 1
		loan.repayment_schedule[1].principal_amount += 1
		self.assertRaisesRegex(frappe.ValidationError, "Cannot change repayment schedule for loan with interest", loan.save)

		loan.reload()
		self.assertRaisesRegex(frappe.ValidationError, "Cannot change repayment schedule for loan with interest",
			loan.update_repayment_schedule)

	def test_cancel(self):
		loan = make_loan(self.other_applicant, "Personal Loan", 1000, "Repay Over Number of Periods", repayment_periods=2, submit=True)
		loan.cancel()

		self.assertEqual(frappe.db.get_value("Loan", loan.name, "status"), "Cancelled")
		self.assertIn("Cancelled", loan.meta.get_options("status").split("\n"))

	def test_disbursement(self):
		loan = make_loan(self.other_applicant, "Personal Loan", 1000, "Repay Over Number of Periods", repayment_periods=2, submit=True)
		self.assertEqual(loan.status, "Sanctioned")

		partial = make_disbursement_entry(loan, 400)
		loan.reload()
		self.assertEqual((loan.status, loan.disbursement_date), ("Sanctioned", None))

		# The failed entry's GL Entries would stay without the request's rollback
		frappe.db.savepoint("over_disbursement")
		self.assertRaisesRegex(frappe.ValidationError, "Disbursed Amount cannot be greater than Loan Amount",
			make_disbursement_entry, loan, 601)
		frappe.db.rollback(save_point="over_disbursement")

		rest = make_disbursement_entry(loan, 600)
		loan.reload()
		self.assertEqual((loan.status, loan.disbursement_date), ("Disbursed", getdate()))

		rest.cancel()
		partial.cancel()
		loan.reload()
		self.assertEqual((loan.status, loan.disbursement_date), ("Sanctioned", None))

	def test_disbursement_after_repayment_start(self):
		loan = make_loan(self.other_applicant, "Personal Loan", 1000, "Repay Over Number of Periods", repayment_periods=2,
			repayment_start_date=add_months(nowdate(), -1), submit=True)

		self.assertRaisesRegex(frappe.ValidationError, "Disbursement Date cannot be after Loan Repayment Start Date",
			make_disbursement_entry, loan, 1000)

	def test_repayment(self):
		loan = make_loan(self.other_applicant, "Personal Loan", 1000, "Repay Over Number of Periods", repayment_periods=2, submit=True)
		make_disbursement_entry(loan, 1000)
		first_row, second_row = loan.repayment_schedule

		first = make_repayment_journal_entry(loan, [first_row])
		self.assertEqual(
			[(d.account, d.debit_in_account_currency, d.credit_in_account_currency) for d in first.accounts],
			[
				(loan.payment_account, first_row.total_payment, 0),
				(loan.loan_account, 0, first_row.principal_amount),
				(loan.interest_income_account, 0, first_row.interest_amount),
			],
		)

		loan.reload()
		self.assertEqual([d.paid for d in loan.repayment_schedule], [1, 0])
		self.assertEqual((loan.status, loan.total_amount_paid), ("Disbursed", first_row.total_payment))

		second = make_repayment_journal_entry(loan, [second_row])
		loan.reload()
		self.assertEqual([d.paid for d in loan.repayment_schedule], [1, 1])
		self.assertEqual((loan.status, loan.total_amount_paid), ("Repaid/Closed", loan.total_payment))

		second.cancel()
		loan.reload()
		self.assertEqual([d.paid for d in loan.repayment_schedule], [1, 0])
		self.assertEqual((loan.status, loan.total_amount_paid), ("Disbursed", first_row.total_payment))


def create_loan_type(loan_name, maximum_loan_amount, rate_of_interest):
	if not frappe.db.exists("Loan Type", loan_name):
		frappe.get_doc({
			"doctype": "Loan Type",
			"loan_name": loan_name,
			"maximum_loan_amount": maximum_loan_amount,
			"rate_of_interest": rate_of_interest,
		}).insert()


def create_loan(applicant, loan_type, loan_amount, repayment_method, repayment_periods):
	create_loan_type(loan_type, 500000, 8.4)
	if not frappe.db.get_value("Loan", {"applicant": applicant}):
		loan = frappe.new_doc("Loan")
		loan.update({
				"applicant": applicant,
				"loan_type": loan_type,
				"loan_amount": loan_amount,
				"repayment_method": repayment_method,
				"repayment_periods": repayment_periods,
				"disbursement_date": nowdate(),
				"repayment_start_date": nowdate(),
				"status": "Disbursed",
				"mode_of_payment": frappe.db.get_value("Mode of Payment", {"type": "Cash"}, "name"),
				"payment_account": frappe.db.get_value("Account", {"account_type": "Cash", "company": erpnext.get_default_company(), "is_group": 0}, "name"),
				# Loans have the employee as party, so the loan account must be a receivable
				"loan_account": frappe.db.get_value("Account", {"account_type": "Receivable", "company": erpnext.get_default_company(), "is_group": 0}, "name"),
				"interest_income_account": frappe.db.get_value("Account", {"account_type": "Cash", "company": erpnext.get_default_company(), "is_group": 0}, "name"),
			})
		loan.insert()
		return loan
	else:
		return frappe.get_doc("Loan", {"applicant": applicant})


def make_loan(
	applicant,
	loan_type,
	loan_amount,
	repayment_method,
	repayment_periods=None,
	monthly_repayment_amount=None,
	repayment_start_date=None,
	submit=False,
):
	company = erpnext.get_default_company()
	loan = frappe.get_doc({
		"doctype": "Loan",
		"applicant_type": "Employee",
		"applicant": applicant,
		"loan_type": loan_type,
		"loan_amount": loan_amount,
		"repayment_method": repayment_method,
		"repayment_periods": repayment_periods,
		"monthly_repayment_amount": monthly_repayment_amount,
		"repayment_start_date": repayment_start_date or nowdate(),
		"company": company,
		"payment_account": frappe.db.get_value("Account", {"account_type": "Cash", "company": company, "is_group": 0}),
		"loan_account": frappe.db.get_value("Account", {"account_type": "Receivable", "company": company, "is_group": 0}),
		"interest_income_account": frappe.db.get_value("Account", {"root_type": "Income", "company": company, "is_group": 0}),
	})
	loan.insert()
	if submit:
		loan.submit()

	return loan


def get_schedule(loan):
	return [
		(str(d.payment_date), d.principal_amount, d.interest_amount, d.total_payment, d.balance_loan_amount)
		for d in loan.repayment_schedule
	]


def make_disbursement_entry(loan, amount):
	journal_entry = frappe.get_doc(make_jv_entry(
		loan.name, loan.company, loan.loan_account, loan.applicant_type, loan.applicant, amount, loan.payment_account,
	))
	journal_entry.cheque_no = "_Test Loan"
	journal_entry.cheque_date = nowdate()
	journal_entry.submit()

	return journal_entry


def make_repayment_journal_entry(loan, rows):
	journal_entry = frappe.get_doc(make_repayment_entry(
		json.dumps([d.as_dict(convert_dates_to_str=True) for d in rows]),
		loan.name,
		loan.company,
		loan.loan_account,
		loan.applicant_type,
		loan.applicant,
		loan.payment_account,
		loan.interest_income_account,
	))
	cost_center = frappe.db.get_value("Cost Center", {"company": loan.company, "is_group": 0})
	for d in journal_entry.accounts:
		d.cost_center = cost_center
	journal_entry.cheque_no = "_Test Loan"
	journal_entry.cheque_date = nowdate()
	journal_entry.submit()

	return journal_entry
