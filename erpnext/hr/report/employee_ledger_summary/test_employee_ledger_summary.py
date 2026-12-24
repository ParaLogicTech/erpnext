import frappe
from frappe.tests import IntegrationTestCase

from erpnext.hr.report.employee_ledger_summary.employee_ledger_summary import execute

test_dependencies = ["Employee"]

EMPLOYEE = "_T-Employee-00001"
OTHER_EMPLOYEE = "_T-Employee-00002"


class TestEmployeeLedgerSummary(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_employee_ledger_summary")
		self.addCleanup(frappe.db.rollback, save_point="before_test_employee_ledger_summary")

	def test_branch_filter(self):
		branch, other_branch = "_Test Ledger Branch", "_Test Ledger Branch 2"
		for name in (branch, other_branch):
			if not frappe.db.exists("Branch", name):
				frappe.get_doc({"doctype": "Branch", "branch": name}).insert()
		frappe.db.set_value("Employee", EMPLOYEE, "branch", branch)
		frappe.db.set_value("Employee", OTHER_EMPLOYEE, "branch", other_branch)
		for employee, amount in [(EMPLOYEE, 100), (OTHER_EMPLOYEE, 200)]:
			frappe.get_doc({"doctype": "Journal Entry", "company": "_Test Company", "posting_date": "2045-06-15", "accounts": [
				{"account": "_Test Employee Advance - _TC", "party_type": "Employee", "party": employee, "debit_in_account_currency": amount},
				{"account": "_Test Bank - _TC", "credit_in_account_currency": amount},
			]}).insert().submit()

		def get_parties(**filters):
			data = execute(frappe._dict({"company": "_Test Company", "from_date": "2045-06-01", "to_date": "2045-06-30", **filters}))[1]
			return {d.party: d.closing_balance - d.opening_balance for d in data if d.get("party") in (EMPLOYEE, OTHER_EMPLOYEE)}

		self.assertEqual(get_parties(), {EMPLOYEE: 100, OTHER_EMPLOYEE: 200})
		# By the employee's branch
		self.assertEqual(get_parties(branch=branch), {EMPLOYEE: 100})
