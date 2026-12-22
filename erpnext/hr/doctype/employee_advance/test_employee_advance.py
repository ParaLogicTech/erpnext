# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

import erpnext
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.hr.doctype.employee_advance.employee_advance import (
	get_due_advance_amount,
	get_unclaimed_advances,
	make_bank_entry,
	make_multiple_bank_entries,
)


class TestEmployeeAdvance(IntegrationTestCase):
	def test_paid_amount_and_status(self):
		advance = make_employee_advance()

		journal_entry = make_payment_entry(advance)
		journal_entry.submit()

		advance.reload()

		self.assertEqual(advance.paid_amount, 1000)
		# Paid but not claimed yet
		self.assertEqual(advance.status, "Unclaimed")

		# try making over payment: the Journal Entry stops it when it's saved
		self.assertRaises(frappe.ValidationError, make_payment_entry, advance)

	def test_advance_account(self):
		company = erpnext.get_default_company()
		employee = make_employee("test_advance_account@advance.com")

		advance = make_advance(employee, 1000, advance_account=None, submit=False)
		self.assertEqual(advance.advance_account, frappe.get_cached_value("Company", company, "default_employee_advance_account"))

		other_currency = "EUR" if erpnext.get_company_currency(company) != "EUR" else "USD"
		other_currency_account = get_advance_account(company, other_currency)
		self.assertRaisesRegex(frappe.ValidationError, "Advance account currency should be same as company currency",
			make_advance, employee, 1000, advance_account=other_currency_account, submit=False)

		frappe.db.set_value("Company", company, "default_employee_advance_account", None)
		self.assertRaisesRegex(frappe.ValidationError, "Advance Account is mandatory",
			make_advance, employee, 1000, advance_account=None)

	def test_status_and_amounts(self):
		employee = make_employee("test_advance_status@advance.com")
		advance = make_advance(employee, 1000)
		self.assertEqual((advance.status, advance.balance_amount), ("Unpaid", 0))

		pay_advance(advance)
		advance.reload()
		self.assertEqual((advance.status, advance.paid_amount, advance.balance_amount), ("Unclaimed", 1000, 1000))

		pay_advance(advance, amount=400, is_return=True)
		advance.reload()
		self.assertEqual((advance.status, advance.returned_amount, advance.balance_amount), ("Unclaimed", 400, 600))

		make_expense_claim_against_advance(advance, 600)
		advance.reload()
		self.assertEqual((advance.status, advance.claimed_amount, advance.balance_amount), ("Claimed", 600, 0))

		advance = make_advance(employee, 1000)
		advance.cancel()
		self.assertEqual(advance.status, "Cancelled")

	def test_project_from_task(self):
		project = frappe.get_doc({
			"doctype": "Project",
			"project_name": "_Test Advance Project",
			"company": erpnext.get_default_company(),
		}).insert()
		task = frappe.get_doc({"doctype": "Task", "subject": "_Test Advance Task", "project": project.name}).insert()

		advance = make_advance(make_employee("test_advance_task@advance.com"), 1000, submit=False, task=task.name)
		self.assertEqual(advance.project, project.name)

	def test_due_and_unclaimed_advances(self):
		employee = make_employee("test_advance_due@advance.com")
		frappe.db.delete("Employee Advance", {"employee": employee})

		unpaid = make_advance(employee, 1000)
		paid = make_advance(employee, 500)
		pay_advance(paid)
		make_advance(employee, 300, posting_date=add_days(nowdate(), 1))
		make_advance(employee, 200, submit=False)

		self.assertEqual(get_due_advance_amount(employee, nowdate()), 1000)

		unclaimed = get_unclaimed_advances(employee, paid.advance_account)
		self.assertEqual([(d.reference_name, d.advance_amount) for d in unclaimed], [(paid.name, 500)])
		self.assertEqual(get_unclaimed_advances(employee, "_Test Account That Does Not Exist"), [])
		self.assertNotIn(unpaid.name, [d.reference_name for d in unclaimed])

	def test_multiple_bank_entries(self):
		employee = make_employee("test_advance_multiple@advance.com")
		first = make_advance(employee, 1000)
		second = make_advance(employee, 500)
		paid = make_advance(employee, 300)
		pay_advance(paid)
		draft = make_advance(employee, 200, submit=False)
		other_company = make_employee_advance()

		journal_entry = frappe.get_doc(make_multiple_bank_entries([first.name, second.name, paid.name, draft.name, other_company.name]))
		advance_rows = [d for d in journal_entry.accounts if d.reference_type == "Employee Advance"]
		self.assertEqual([(d.reference_name, d.debit_in_account_currency) for d in advance_rows], [(first.name, 1000), (second.name, 500)])
		self.assertEqual(sum(d.credit_in_account_currency for d in journal_entry.accounts), 1500)

		self.assertRaisesRegex(frappe.ValidationError, "No Payable Employee Advance selected",
			make_multiple_bank_entries, [paid.name, draft.name])


def make_payment_entry(advance):
	journal_entry = frappe.get_doc(make_bank_entry("Employee Advance", advance.name))
	journal_entry.cheque_no = "123123"
	journal_entry.cheque_date = nowdate()
	journal_entry.save()

	return journal_entry


def make_employee_advance():
	doc = frappe.new_doc("Employee Advance")
	doc.employee = "_T-Employee-00001"
	doc.company = "_Test company"
	doc.purpose = "For site visit"
	doc.advance_amount = 1000
	doc.posting_date = nowdate()
	doc.advance_account = "_Test Employee Advance - _TC"
	doc.insert()
	doc.submit()

	return doc


def make_advance(employee, amount, advance_account="default", submit=True, **values):
	company = erpnext.get_default_company()
	if advance_account == "default":
		advance_account = get_advance_account(company)

	advance = frappe.get_doc({
		"doctype": "Employee Advance",
		"employee": employee,
		"company": company,
		"purpose": "_Test Advance",
		"advance_amount": amount,
		"posting_date": nowdate(),
		"advance_account": advance_account,
		**values,
	})
	advance.insert()
	if submit:
		advance.submit()

	return advance


def get_advance_account(company, currency=None):
	# The company's default advance account may not be a Receivable account, which a party needs
	account_name = f"_Test Employee Advance {currency}" if currency else "_Test Employee Advance"
	account = frappe.db.get_value("Account", {"company": company, "account_name": account_name})
	if account:
		return account

	return frappe.get_doc({
		"doctype": "Account",
		"account_name": account_name,
		"company": company,
		"parent_account": frappe.db.get_value("Account", {"company": company, "root_type": "Asset", "is_group": 1, "parent_account": ("is", "set")}),
		"account_type": "Receivable",
		"account_currency": currency or erpnext.get_company_currency(company),
	}).insert().name


def pay_advance(advance, amount=None, is_return=False):
	journal_entry = frappe.get_doc(make_bank_entry("Employee Advance", advance.name, is_return))
	if amount:
		for d in journal_entry.accounts:
			for field in ("debit_in_account_currency", "credit_in_account_currency"):
				if d.get(field):
					d.set(field, amount)

	journal_entry.cheque_no = "_Test Advance"
	journal_entry.cheque_date = nowdate()
	journal_entry.submit()

	return journal_entry


def make_expense_claim_against_advance(advance, amount):
	company = advance.company
	expense_claim = frappe.get_doc({
		"doctype": "Expense Claim",
		"employee": advance.employee,
		"company": company,
		"payable_account": advance.advance_account,
		"approval_status": "Approved",
		"expenses": [{
			"expense_type": "Travel",
			"expense_account": frappe.db.get_value("Account", {"company": company, "root_type": "Expense", "is_group": 0}),
			"claim_amount": amount,
			"sanctioned_amount": amount,
		}],
		"advances": [{
			"reference_type": "Employee Advance",
			"reference_name": advance.name,
			"advance_date": advance.posting_date,
			"advance_amount": advance.balance_amount,
			"allocated_amount": amount,
		}],
	})
	expense_claim.submit()

	return expense_claim
