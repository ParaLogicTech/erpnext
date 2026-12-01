# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json

import frappe
from frappe import _
from frappe.tests.utils import FrappeTestCase
from frappe.utils import random_string

from erpnext.accounts.doctype.account.chart_of_accounts.chart_of_accounts import get_charts_for_country

test_ignore = ["Account", "Cost Center", "Leave Policy", "Payment Terms Template", "Salary Component", "Warehouse"]
test_dependencies = ["Fiscal Year"]
test_records = frappe.get_test_records("Company")


class TestCompany(FrappeTestCase):
	def test_get_children(self):
		from erpnext.setup.doctype.company.company import get_children

		companies = [d.value for d in get_children("Company", "All Companies")]
		self.assertIn("_Test Company", companies)

	def test_coa_based_on_existing_company(self):
		company = frappe.new_doc("Company")
		company.company_name = "COA from Existing Company"
		company.abbr = "CFEC"
		company.default_currency = "INR"
		company.create_chart_of_accounts_based_on = "Existing Company"
		company.existing_company = "_Test Company"
		company.save()

		expected_results = {
			"Debtors - CFEC": {
				"account_type": "Receivable",
				"is_group": 0,
				"root_type": "Asset",
				"parent_account": "Accounts Receivable - CFEC",
			},
			"Cash - CFEC": {
				"account_type": "Cash",
				"is_group": 0,
				"root_type": "Asset",
				"parent_account": "Cash In Hand - CFEC",
			},
		}

		for account, acc_property in expected_results.items():
			acc = frappe.get_doc("Account", account)
			for prop, val in acc_property.items():
				self.assertEqual(acc.get(prop), val)

		self.delete_mode_of_payment("COA from Existing Company")
		frappe.delete_doc("Company", "COA from Existing Company")

	def test_regional_chart_is_not_the_default(self):
		# The setup wizard selects the first chart
		self.assertEqual(get_charts_for_country("Canada", with_standard=True), [
			"Standard", "Standard with Numbers", "Canada - Plan comptable pour les provinces francophones",
		])
		self.assertEqual(get_charts_for_country("India", with_standard=True)[0], "India - Chart of Accounts")

	def test_coa_based_on_country_template(self):
		countries = ["Pakistan", "United Arab Emirates", "United States", "Canada", "India"]

		for country in countries:
			templates = get_charts_for_country(country)
			if len(templates) != 1 and "Standard" in templates:
				templates.remove("Standard")

			self.assertTrue(templates)

			for template in templates:
				try:
					company = frappe.new_doc("Company")
					company.company_name = template
					company.abbr = random_string(3)
					company.default_currency = "USD"
					company.create_chart_of_accounts_based_on = "Standard Template"
					company.chart_of_accounts = template
					company.save()

					account_types = ["Cost of Goods Sold", "Depreciation",
						"Expenses Included In Valuation", "Fixed Asset", "Payable", "Receivable",
						"Stock Adjustment", "Stock Received But Not Billed", "Bank", "Cash", "Stock"]

					for account_type in account_types:
						filters = {
							"company": template,
							"account_type": account_type,
						}
						if account_type in ["Bank", "Cash"]:
							filters["is_group"] = 1

						has_matching_accounts = frappe.get_all("Account", filters)
						error_message = _("No Account matched these filters: {}".format(json.dumps(filters)))

						self.assertTrue(has_matching_accounts, msg=error_message)
				finally:
					self.delete_mode_of_payment(template)
					frappe.delete_doc("Company", template)

	def test_delete_communication(self):
		from erpnext.setup.doctype.company.delete_company_transactions import delete_communications
		company = create_child_company()
		task = create_test_task_in_company(company)
		communication = create_company_communication("Task", task)
		delete_communications("Task", "Test Company", "company")
		self.assertFalse(frappe.db.exists("Communication", communication))
		self.assertFalse(frappe.db.exists("Communication Link", {"parent": communication}))

	def delete_mode_of_payment(self, company):
		frappe.db.sql(""" delete from `tabMode of Payment Account`
			where company =%s """, (company))


def create_company_communication(doctype, docname):
	comm = frappe.get_doc({
			"doctype": "Communication",
			"communication_type": "Communication",
			"content": "Deduplication of Links",
			"communication_medium": "Email",
			"reference_doctype": doctype,
			"reference_name": docname,
		})
	comm.insert()
	return comm.name


def create_child_company():
	child_company = frappe.db.exists("Company", "Test Company")
	if not child_company:
		child_company = frappe.get_doc({
			"doctype": "Company",
			"company_name": "Test Company",
			"abbr": "test_company",
			"default_currency": "INR",
		})
		child_company.insert()
	else:
		child_company = frappe.get_doc("Company", child_company)

	return child_company.name


def create_test_task_in_company(company):
	task = frappe.db.exists("Task", {"subject": "Test Task in new company"})
	if not task:
		task = frappe.get_doc({
			"doctype": "Task",
			"subject": "Test Task in new company",
			"company": company,
		})
		task.insert()
	else:
		task = frappe.get_doc("Task", task)
		task.company = company
		task.save()
	return task.name
