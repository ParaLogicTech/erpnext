# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json

import frappe
from frappe import _
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, formatdate, getdate, random_string, today

from erpnext.accounts.doctype.account.chart_of_accounts.chart_of_accounts import get_charts_for_country
from erpnext.setup.doctype.company.company import freeze_accounts
from erpnext.tests.utils import make_restricted_user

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

	def test_default_company_address(self):
		from erpnext.setup.doctype.company.company import get_default_company_address

		company = create_child_company()

		def make_address(title, is_primary):
			return frappe.get_doc({
				"doctype": "Address",
				"address_title": title,
				"address_line1": "_Test Address Line 1",
				"city": "_Test City",
				"country": "Pakistan",
				"is_your_company_address": 1,
				"is_primary_address": is_primary,
				"links": [{"link_doctype": "Company", "link_name": company}],
			}).insert().name

		other = make_address("_Test Company Other Address", 0)
		primary = make_address("_Test Company Primary Address", 1)

		self.assertEqual(get_default_company_address(company), primary)
		self.assertEqual(get_default_company_address(company, existing_address=other), other)
		self.assertIsNone(get_default_company_address(company, sort_key="name"))

	def test_abbreviation(self):
		company = frappe.new_doc("Company")
		company.company_name = "_test big blue sea"
		company.validate_abbr()
		self.assertEqual(company.abbr, "_BBS")

		company.abbr = "_TC"
		company.default_currency = "INR"
		self.assertRaisesRegex(frappe.ValidationError, "is already used by Company", company.insert)

	def test_default_accounts_and_warehouses(self):
		company = frappe.get_doc("Company", "_Test Company")

		for account, error in (
			("Debtors - _TC1", "does not belong to Company"),
			("Accounts Receivable - _TC", "is a Group Account"),
			("Creditors - _TC", "Receivable"),
		):
			company.default_receivable_account = account
			self.assertRaisesRegex(frappe.ValidationError, error, company.validate_default_accounts)
		company.reload()

		company.append("receivable_accounts", {"account_currency": "USD", "party_account": "_Test Receivable USD - _TC"})
		company.append("receivable_accounts", {"account_currency": "USD", "party_account": "_Test Receivable USD - _TC"})
		self.assertRaisesRegex(frappe.ValidationError, "is used more than once", company.validate_default_accounts)
		company.reload()

		for warehouse, error in (
			(frappe.db.get_value("Warehouse", {"company": "_Test Company 1", "is_group": 0}), "does not belong to Company"),
			("All Warehouses - _TC", "is a Group Warehouse"),
		):
			company.default_warehouse_for_sales_return = warehouse
			self.assertRaisesRegex(frappe.ValidationError, error, company.validate_default_warehouses)

	def test_default_inventory_account_change(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse, get_warehouse_account

		# stock entries post to the default inventory account only with perpetual inventory
		fields = ["enable_perpetual_inventory", "default_inventory_account"]
		previous = frappe.db.get_value("Company", "_Test Company", fields, as_dict=1)
		self.addCleanup(setattr, frappe.local, "enable_perpetual_inventory", {})
		self.addCleanup(frappe.db.set_value, "Company", "_Test Company", previous)
		frappe.db.set_value("Company", "_Test Company", {
			"enable_perpetual_inventory": 1,
			"default_inventory_account": get_warehouse_account("_Test Inventory Account Default", "_Test Company"),
		})
		frappe.local.enable_perpetual_inventory = {}

		company = frappe.get_doc("Company", "_Test Company")
		inheriting = create_warehouse("_Test Inventory Account Inheriting", {"account": None})
		make_stock_entry(item_code="_Test Item", target=inheriting, qty=1, basic_rate=100)

		company.default_inventory_account = get_warehouse_account("_Test Inventory Account Change", "_Test Company")
		self.assertRaisesRegex(frappe.ValidationError, "Default Inventory Account cannot be changed", company.save)

	def test_monthly_sales_history(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
		from erpnext.setup.doctype.company.company import update_company_monthly_sales

		def get_current_month_sales():
			update_company_monthly_sales("_Test Company")
			history = json.loads(frappe.db.get_value("Company", "_Test Company", "sales_monthly_history"))
			return flt(history.get(formatdate(today(), "MM-yyyy")))

		before = get_current_month_sales()
		si = create_sales_invoice(qty=1, rate=300)
		create_sales_invoice(qty=1, rate=500, do_not_submit=True)
		self.assertEqual(get_current_month_sales() - before, si.base_grand_total)

	def test_replace_abbr(self):
		from erpnext.setup.doctype.company.company import replace_abbr

		company = create_child_company()
		old = frappe.db.get_value("Company", company, "abbr")
		self.assertRaisesRegex(frappe.ValidationError, "can not be blank", replace_abbr, company, old, " ")

		replace_abbr(company, old, "_TCN")
		self.assertEqual(frappe.db.get_value("Company", company, "abbr"), "_TCN")
		for doctype in ("Warehouse", "Account", "Cost Center"):
			names = frappe.get_all(doctype, {"company": company}, pluck="name")
			self.assertTrue(names)
			self.assertEqual([name for name in names if not name.endswith(" - _TCN")], [])

	def test_delete_company_transactions(self):
		from erpnext.setup.doctype.company.delete_company_transactions import delete_company_transactions
		from erpnext.tests.utils import get_user_without_roles

		company = create_child_company()
		task = create_test_task_in_company(company)
		accounts = frappe.db.count("Account", {"company": company})

		frappe.set_user(get_user_without_roles())
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertRaises(frappe.PermissionError, delete_company_transactions, company)
		frappe.set_user("Administrator")

		delete_company_transactions(company)
		self.assertFalse(frappe.db.exists("Task", task))
		self.assertEqual(frappe.db.count("Account", {"company": company}), accounts)
		self.assertTrue(frappe.db.exists("Company", company))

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


class TestFreezeAccounts(FrappeTestCase):
	def setUp(self):
		self.reset()
		self.addCleanup(self.reset)
		self.date, self.earlier_date = add_days(today(), -10), add_days(today(), -40)

	def reset(self):
		frappe.db.set_single_value("Accounts Settings", "role_allowed_to_freeze_accounts", None)
		for company in ("_Test Company", "_Test Company 1"):
			frappe.db.set_value("Company", company, "accounts_frozen_till_date", None)

	def test_freeze_and_open_accounts(self):
		freeze_accounts("_Test Company", self.date, "Month closed")
		self.assertEqual(self.get_frozen_date(), getdate(self.date))
		self.assertEqual(self.get_frozen_date("_Test Company 1"), None)
		self.assertIn("Month closed", self.get_last_comment())

		freeze_accounts("_Test Company", self.earlier_date, "Late <b>bill</b>")
		self.assertEqual(self.get_frozen_date(), getdate(self.earlier_date))
		comment = self.get_last_comment()
		for text in (formatdate(self.date), formatdate(self.earlier_date), "Late &lt;b&gt;bill&lt;/b&gt;"):
			self.assertIn(text, comment)

		self.assertRaises(frappe.MandatoryError, freeze_accounts, "_Test Company", None, " ")
		self.assertRaises(frappe.ValidationError, freeze_accounts, "_Test Company", self.earlier_date, "Again")

		freeze_accounts("_Test Company", None, "Audit corrections")
		self.assertEqual(self.get_frozen_date(), None)

	def test_only_the_allowed_role_can_freeze_accounts(self):
		# without a role, only Administrator
		make_restricted_user(self, ["System Manager", "Accounts Manager"])
		self.assertRaises(frappe.PermissionError, freeze_accounts, "_Test Company", self.date, "Month closed")

		frappe.db.set_single_value("Accounts Settings", "role_allowed_to_freeze_accounts", "Accounts Manager")
		make_restricted_user(self, ["Accounts User"], "Company", "_Test Company")
		self.assertRaises(frappe.PermissionError, freeze_accounts, "_Test Company", self.date, "Month closed")

		frappe.db.set_single_value("Accounts Settings", "role_allowed_to_freeze_accounts", "Accounts User")
		freeze_accounts("_Test Company", self.date, "Month closed")
		self.assertEqual(self.get_frozen_date(), getdate(self.date))
		# not allowed by the User Permission
		self.assertRaises(frappe.PermissionError, freeze_accounts, "_Test Company 1", self.date, "Month closed")

		make_restricted_user(self, ["System Manager"])
		self.assertRaises(frappe.PermissionError, freeze_accounts, "_Test Company", None, "Without the role")

		frappe.set_user("Administrator")
		freeze_accounts("_Test Company", None, "Administrator")

	def test_date_is_protected_when_company_is_saved(self):
		freeze_accounts("_Test Company", self.date, "Month closed")
		frappe.get_doc("Company", "_Test Company").save()
		for date in (None, today()):
			company = frappe.get_doc("Company", "_Test Company")
			company.accounts_frozen_till_date = date
			self.assertRaisesRegex(frappe.ValidationError, "Freeze Accounts button", company.save)

	def test_only_system_managers_can_change_the_freezing_roles(self):
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", None)

		for fieldname in ("role_allowed_to_freeze_accounts", "frozen_accounts_modifier"):
			make_restricted_user(self, ["Accounts Manager"])
			settings = frappe.get_doc("Accounts Settings")
			settings.save()
			settings.set(fieldname, "Accounts Manager")
			self.assertRaises(frappe.PermissionError, settings.save)

			make_restricted_user(self, ["Accounts Manager", "System Manager"])
			settings = frappe.get_doc("Accounts Settings")
			settings.set(fieldname, "Accounts Manager")
			settings.save()

	def get_frozen_date(self, company="_Test Company"):
		return frappe.db.get_value("Company", company, "accounts_frozen_till_date")

	def get_last_comment(self):
		return frappe.get_all("Comment", filters={
			"reference_doctype": "Company", "reference_name": "_Test Company", "comment_type": "Label",
		}, pluck="content", order_by="creation desc", limit=1)[0]
