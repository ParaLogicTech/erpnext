# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.account_group.account_group import account_group_query, get_accounts_in_account_group

COMPANY = "_Test Company"


class TestAccountGroup(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_account_group")
		self.addCleanup(frappe.db.rollback, save_point="before_test_account_group")
		self.addCleanup(frappe.local.cache.pop, "account_group_docs", None)

	def test_validations(self):
		root = make_group("AG Test P&L", "Profit and Loss", "Income", group_level="Report Root")
		sub = make_group("AG Test Sales", "Profit and Loss", "Income", rows=[account_row("Sales - _TC")])

		for message, values in [
			("Root level Account Groups must be", {"report_type": "Other", "group_level": "Report Root"}),
			("Another Report Root level", {"report_type": "Profit and Loss", "root_type": "Income", "group_level": "Report Root"}),
			("Report Type must be", {"report_type": "Profit and Loss", "root_type": "Income", "group_level": "Fixed Asset Root"}),
			("Root Type must be", {"report_type": "Balance Sheet", "root_type": "Liability", "group_level": "Fixed Asset Category"}),
			("Root Type must be either", {"report_type": "Profit and Loss", "root_type": "Asset"}),
			("Root Type must be either", {"report_type": "Cash Flow", "root_type": "Income"}),
			("must not be group Account", {"rows": [account_row("Income - _TC")]}),
			("must be of report type", {"rows": [account_row("Cash - _TC")]}),
			("does not belong to Company", {"rows": [account_row("Sales - _TC1")]}),
			("appears multiple times", {"rows": [account_row("Sales - _TC"), account_row("Sales - _TC")]}),
			("is duplicated", {"rows": [group_row(sub.name), group_row(sub.name)]}),
		]:
			values = {"report_type": "Profit and Loss", "root_type": "Income", "group_level": "Sub Group", **values}
			with self.assertRaises(frappe.ValidationError) as error:
				make_group("AG Test Invalid", **values)
			self.assertIn(message, str(error.exception))

		# A group can't contain itself, and a Balance Sheet group only Balance Sheet groups
		sub.append("rows", group_row(sub.name))
		with self.assertRaises(frappe.ValidationError) as error:
			sub.save()
		self.assertIn("must not be the same", str(error.exception))

		bs_sub = make_group("AG Test Assets", "Balance Sheet", "Asset", rows=[account_row("Cash - _TC")])
		with self.assertRaises(frappe.ValidationError) as error:
			make_group("AG Test Invalid", "Balance Sheet", "Asset", rows=[group_row(sub.name)])
		self.assertIn("must of Report Type", str(error.exception))
		# Except a Profit and Loss Report Root, which brings in the profit
		make_group("AG Test Balance Sheet", "Balance Sheet", "Asset", rows=[group_row(bs_sub.name), group_row(root.name)])

		# Fields of other row types are cleared, and names cleaned
		group = make_group("AG Test Formula", "Profit and Loss", "Income", rows=[
			{"row_type": "Section Break", "section_name": "  Sales   Section ", "account": "Sales - _TC", "options": "1", "value_type": "Percent"},
		], variables=[{"variable_name": " total   sales ", "expression": "1"}])
		row = group.rows[0]
		self.assertEqual((row.section_name, row.account, row.options, row.value_type), ("Sales Section", None, None, "Currency"))
		self.assertEqual(group.variables[0].variable_name, "total sales")

	def test_fixed_asset_groups(self):
		category = make_group("AG Test Fixed Asset Category", "Balance Sheet", "Asset", rows=[account_row("Cash - _TC")], group_level="Fixed Asset Category")
		other = make_group("AG Test Assets", "Balance Sheet", "Asset")

		with self.assertRaises(frappe.ValidationError) as error:
			make_group("AG Test Fixed Assets", "Balance Sheet", "Asset", rows=[group_row(other.name)], group_level="Fixed Asset Root")
		self.assertIn("must be", str(error.exception))

		make_group("AG Test Fixed Assets", "Balance Sheet", "Asset", rows=[group_row(category.name)], group_level="Fixed Asset Root")
		with self.assertRaises(frappe.ValidationError) as error:
			make_group("AG Test Other Fixed Assets", "Balance Sheet", "Asset", group_level="Fixed Asset Root")
		self.assertIn("Another Fixed Asset Root", str(error.exception))

	def test_accounts_in_group(self):
		child = make_group("AG Test Child", "Balance Sheet", "Asset", rows=[account_row("Cash - _TC")])
		grandchild = make_group("AG Test Grandchild", "Balance Sheet", "Asset", rows=[account_row("_Test Bank - _TC")])
		child.append("rows", group_row(grandchild.name))
		child.save()
		parent = make_group("AG Test Parent", "Balance Sheet", "Asset", rows=[account_row("_Test Cash - _TC"), group_row(child.name)])

		self.assertEqual(set(get_accounts_in_account_group(parent.name, cache=False)), {"_Test Cash - _TC", "Cash - _TC", "_Test Bank - _TC"})
		self.assertEqual(get_accounts_in_account_group(parent.name, as_map=True, exploded_map=True, cache=True), {
			parent.name: {"_Test Cash - _TC", "Cash - _TC", "_Test Bank - _TC"},
			child.name: {"Cash - _TC", "_Test Bank - _TC"},
			grandchild.name: {"_Test Bank - _TC"},
		})

	def test_account_group_query(self):
		make_group("AG Test Query Assets", "Balance Sheet", "Asset")
		make_group("AG Test Query Root", "Profit and Loss", "Income", group_level="Report Root")
		make_group("AG Test Query Income", "Profit and Loss", "Income")

		names = [d[0] for d in account_group_query("Account Group", "AG Test Query", "name", 0, 20, {"report_type": "Balance Sheet"})]
		# Profit and Loss Report Roots can go in Balance Sheet groups
		self.assertEqual(sorted(names), ["AG Test Query Assets", "AG Test Query Root"])


def make_group(group_name, report_type="Profit and Loss", root_type="Income", rows=None, group_level="Sub Group", variables=None):
	return frappe.get_doc({
		"doctype": "Account Group",
		"group_name": group_name,
		"company": COMPANY,
		"report_type": report_type,
		"root_type": root_type,
		"group_level": group_level,
		"rows": rows or [],
		"variables": variables or [],
	}).insert()


def account_row(account):
	return {"row_type": "Account", "account": account}


def group_row(account_group):
	return {"row_type": "Account Group", "account_group": account_group}
