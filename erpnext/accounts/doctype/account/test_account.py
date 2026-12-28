# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.account.account import merge_account, update_account_number
from erpnext.stock import get_company_default_inventory_account, get_warehouse_account


class TestAccount(IntegrationTestCase):
	def test_rename_account(self):
		if not frappe.db.exists("Account", "1210 - Debtors - _TC"):
			acc = frappe.new_doc("Account")
			acc.account_name = "Debtors"
			acc.parent_account = "Accounts Receivable - _TC"
			acc.account_number = "1210"
			acc.company = "_Test Company"
			acc.insert()

		account_number, account_name = frappe.db.get_value("Account", "1210 - Debtors - _TC",
			["account_number", "account_name"])
		self.assertEqual(account_number, "1210")
		self.assertEqual(account_name, "Debtors")

		new_account_number = "1211-11-4 - 6 - "
		new_account_name = "Debtors 1 - Test - "

		update_account_number("1210 - Debtors - _TC", new_account_name, new_account_number)

		new_acc = frappe.db.get_value("Account", "1211-11-4 - 6 - - Debtors 1 - Test - - _TC",
			["account_name", "account_number"], as_dict=1)

		self.assertEqual(new_acc.account_name, "Debtors 1 - Test -")
		self.assertEqual(new_acc.account_number, "1211-11-4 - 6 -")

		frappe.delete_doc("Account", "1211-11-4 - 6 - Debtors 1 - Test - - _TC")

	def test_merge_account(self):
		if not frappe.db.exists("Account", "Current Assets - _TC"):
			acc = frappe.new_doc("Account")
			acc.account_name = "Current Assets"
			acc.is_group = 1
			acc.parent_account = "Application of Funds (Assets) - _TC"
			acc.company = "_Test Company"
			acc.insert()
		if not frappe.db.exists("Account", "Securities and Deposits - _TC"):
			acc = frappe.new_doc("Account")
			acc.account_name = "Securities and Deposits"
			acc.parent_account = "Current Assets - _TC"
			acc.is_group = 1
			acc.company = "_Test Company"
			acc.insert()
		if not frappe.db.exists("Account", "Earnest Money - _TC"):
			acc = frappe.new_doc("Account")
			acc.account_name = "Earnest Money"
			acc.parent_account = "Securities and Deposits - _TC"
			acc.company = "_Test Company"
			acc.insert()
		if not frappe.db.exists("Account", "Cash In Hand - _TC"):
			acc = frappe.new_doc("Account")
			acc.account_name = "Cash In Hand"
			acc.is_group = 1
			acc.parent_account = "Current Assets - _TC"
			acc.company = "_Test Company"
			acc.insert()
		if not frappe.db.exists("Account", "Accumulated Depreciation - _TC"):
			acc = frappe.new_doc("Account")
			acc.account_name = "Accumulated Depreciation"
			acc.parent_account = "Fixed Assets - _TC"
			acc.company = "_Test Company"
			acc.account_type = "Accumulated Depreciation"
			acc.insert()

		doc = frappe.get_doc("Account", "Securities and Deposits - _TC")
		parent = frappe.db.get_value("Account", "Earnest Money - _TC", "parent_account")

		self.assertEqual(parent, "Securities and Deposits - _TC")

		merge_account("Securities and Deposits - _TC", "Cash In Hand - _TC", doc.is_group, doc.root_type, doc.company)
		parent = frappe.db.get_value("Account", "Earnest Money - _TC", "parent_account")

		# Parent account of the child account changes after merging
		self.assertEqual(parent, "Cash In Hand - _TC")

		# Old account doesn't exist after merging
		self.assertFalse(frappe.db.exists("Account", "Securities and Deposits - _TC"))

		doc = frappe.get_doc("Account", "Current Assets - _TC")

		# Raise error as is_group property doesn't match
		self.assertRaises(frappe.ValidationError, merge_account, "Current Assets - _TC",
			"Accumulated Depreciation - _TC", doc.is_group, doc.root_type, doc.company)

		doc = frappe.get_doc("Account", "Capital Stock - _TC")

		# Raise error as root_type property doesn't match
		self.assertRaises(frappe.ValidationError, merge_account, "Capital Stock - _TC",
			"Softwares - _TC", doc.is_group, doc.root_type, doc.company)

	def test_account_sync(self):
		frappe.local.flags.pop("ignore_root_company_validation", None)
		acc = frappe.new_doc("Account")
		acc.account_name = "Test Sync Account"
		acc.parent_account = "Temporary Accounts - _TC3"
		acc.company = "_Test Company 3"
		acc.insert()

		acc_tc_4 = frappe.db.get_value("Account", {"account_name": "Test Sync Account", "company": "_Test Company 4"})
		acc_tc_5 = frappe.db.get_value("Account", {"account_name": "Test Sync Account", "company": "_Test Company 5"})
		self.assertEqual(acc_tc_4, "Test Sync Account - _TC4")
		self.assertEqual(acc_tc_5, "Test Sync Account - _TC5")


class TestAccountValidations(IntegrationTestCase):
	def setUp(self):
		frappe.local.flags.pop("ignore_root_company_validation", None)
		frappe.db.savepoint("before_test_account_validations")
		self.addCleanup(frappe.db.rollback, save_point="before_test_account_validations")

	def test_parent_account(self):
		def make(parent, company="_Test Company"):
			return frappe.get_doc({
				"doctype": "Account", "account_name": "_Test Parent Check", "parent_account": parent, "company": company,
			}).insert()

		self.assertRaisesRegex(frappe.ValidationError, "Could not find Parent Account", make, "_Test Missing Account - _TC")
		self.assertRaisesRegex(frappe.ValidationError, "can not be a ledger", make, "_Test Bank - _TC")
		self.assertRaisesRegex(frappe.ValidationError, "does not belong to company", make, "Current Assets - _TC1")

		account = make("Current Assets - _TC")
		account.parent_account = account.name
		self.assertRaisesRegex(frappe.ValidationError, "itself as parent", account.save)

	def test_root_account(self):
		from erpnext.accounts.doctype.account.account import RootNotEditable

		root = frappe.get_doc("Account", "Application of Funds (Assets) - _TC")
		self.assertRaises(RootNotEditable, root.save)

		ledger_root = frappe.get_doc({
			"doctype": "Account", "account_name": "_Test Ledger Root", "company": "_Test Company", "root_type": "Asset",
		})
		self.assertRaisesRegex(frappe.ValidationError, "must be a group", ledger_root.insert)

	def test_convert_group_and_ledger(self):
		from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry

		group = create_account(account_name="_Test Convert Group", parent_account="Current Assets - _TC",
			company="_Test Company", is_group=1)
		ledger = create_account(account_name="_Test Convert Ledger", parent_account=group, company="_Test Company")

		group = frappe.get_doc("Account", group)
		self.assertRaisesRegex(frappe.ValidationError, "child nodes", group.convert_group_to_ledger)

		ledger = frappe.get_doc("Account", ledger)
		self.assertEqual(ledger.convert_ledger_to_group(), 1)
		self.assertEqual(ledger.convert_group_to_ledger(), 1)

		ledger.account_type = "Cash"
		self.assertRaisesRegex(frappe.ValidationError, "Account Type is selected", ledger.convert_ledger_to_group)
		ledger.reload()

		make_journal_entry(ledger.name, "_Test Bank - _TC", 100, submit=True)
		self.assertRaisesRegex(frappe.ValidationError, "existing transaction", ledger.convert_ledger_to_group)

		frappe.db.set_value("Account", ledger.name, "is_group", 1)
		ledger.reload()
		self.assertRaisesRegex(frappe.ValidationError, "existing transaction", ledger.convert_group_to_ledger)

	def test_moving_group_updates_children(self):
		group = create_account(account_name="_Test Moved Group", parent_account="Current Assets - _TC",
			company="_Test Company", is_group=1)
		ledger = create_account(account_name="_Test Moved Ledger", parent_account=group, company="_Test Company")

		group = frappe.get_doc("Account", group)
		group.parent_account = "Indirect Expenses - _TC"
		group.save()

		self.assertEqual(frappe.db.get_value("Account", ledger, ["root_type", "report_type"]),
			("Expense", "Profit and Loss"))

	def test_freeze_account(self):
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", "Accounts Manager")
		account = frappe.get_doc("Account", "_Test Cash - _TC")
		account.freeze_account = "Yes"

		frappe.set_user("test@example.com")
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.get_doc("User", "test@example.com").remove_roles("Accounts Manager")

		self.assertRaisesRegex(frappe.ValidationError, "not authorized to set Frozen", account.save, ignore_permissions=True)
		account.reload()
		account.freeze_account = "Yes"
		account.run_method("onload")
		self.assertIsNone((account.get("__onload") or {}).get("can_freeze_account"))

		frappe.set_user("Administrator")
		account.save()
		self.assertEqual(frappe.db.get_value("Account", account.name, "freeze_account"), "Yes")
		account.run_method("onload")
		self.assertTrue(account.get("__onload").get("can_freeze_account"))

	def test_balance_must_be(self):
		from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry

		account = create_account(account_name="_Test Balance Must Be", parent_account="Current Assets - _TC",
			company="_Test Company")
		# debits the first account
		make_journal_entry(account, "_Test Bank - _TC", 100, submit=True)

		account = frappe.get_doc("Account", account)
		account.balance_must_be = "Credit"
		self.assertRaisesRegex(frappe.ValidationError, "already in Debit", account.save)

		account.reload()
		account.balance_must_be = "Debit"
		account.save()

		credited = create_account(account_name="_Test Balance Must Be Credit", parent_account="Current Assets - _TC",
			company="_Test Company")
		make_journal_entry("_Test Bank - _TC", credited, 100, submit=True)
		credited = frappe.get_doc("Account", credited)
		credited.balance_must_be = "Debit"
		self.assertRaisesRegex(frappe.ValidationError, "already in Credit", credited.save)

	def test_currency_after_entries(self):
		from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry

		account = create_account(account_name="_Test Currency Change", parent_account="Current Assets - _TC",
			company="_Test Company")
		account = frappe.get_doc("Account", account)
		self.assertEqual(account.account_currency, "INR")

		make_journal_entry(account.name, "_Test Bank - _TC", 100, submit=True)
		account.account_currency = "USD"
		self.assertRaisesRegex(frappe.ValidationError, "Currency can not be changed", account.save)

	def test_account_type_after_entries(self):
		from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry

		def change_type(account, account_type):
			doc = frappe.get_doc("Account", account)
			doc.account_type = account_type
			doc.save()

		account = create_account(account_name="_Test Type Change", parent_account="Current Assets - _TC",
			company="_Test Company")
		make_journal_entry(account, "_Test Bank - _TC", 100, submit=True)
		self.assertRaisesRegex(frappe.ValidationError, "Account Type .* cannot be changed", change_type, account, "Receivable")
		self.assertRaisesRegex(frappe.ValidationError, "Account Type .* cannot be changed", change_type, account, "Stock")

		change_type(account, "Chargeable")
		self.assertEqual(frappe.db.get_value("Account", account, "account_type"), "Chargeable")

		receivable = create_account(account_name="_Test Type Change Receivable", parent_account="Current Assets - _TC",
			company="_Test Company", account_type="Receivable")
		jv = make_journal_entry(receivable, "_Test Bank - _TC", 100, save=False)
		jv.accounts[0].update({"party_type": "Customer", "party": "_Test Customer"})
		jv.submit()
		self.assertRaisesRegex(frappe.ValidationError, "Account Type .* cannot be changed", change_type, receivable, "")

		without_entries = create_account(account_name="_Test Type Change Without Entries",
			parent_account="Current Assets - _TC", company="_Test Company")
		change_type(without_entries, "Payable")
		self.assertEqual(frappe.db.get_value("Account", without_entries, "account_type"), "Payable")

	def test_child_company_accounts(self):
		parent = create_account(account_name="_Test Synced Account", parent_account="Temporary Accounts - _TC3",
			company="_Test Company 3")

		# a change in the parent company's account reaches the child companies' accounts
		parent = frappe.get_doc("Account", parent)
		parent.account_type = "Temporary"
		parent.save()
		self.assertEqual(frappe.db.get_value("Account", "_Test Synced Account - _TC5", "account_type"), "Temporary")

		# an account can't be added in a child company only
		child_only = frappe.get_doc({
			"doctype": "Account", "account_name": "_Test Child Only", "parent_account": "Temporary Accounts - _TC4",
			"company": "_Test Company 4",
		})
		self.assertRaisesRegex(frappe.ValidationError, "add the account to root level Company", child_only.insert)

		frappe.db.set_value("Company", "_Test Company 4", "allow_account_creation_against_child_company", 1)
		child_only.insert()

		# a child company without the parent account
		frappe.db.set_value("Account", "Temporary Accounts - _TC5", "account_name", "_Test Renamed Temporary")
		missing = frappe.get_doc({
			"doctype": "Account", "account_name": "_Test Missing Parent", "parent_account": "Temporary Accounts - _TC3",
			"company": "_Test Company 3",
		})
		self.assertRaisesRegex(frappe.ValidationError, "parent account Temporary Accounts not found", missing.insert)

	def test_renumber_in_child_companies(self):
		parent = create_account(account_name="_Test Renumbered Account", parent_account="Temporary Accounts - _TC3",
			company="_Test Company 3")

		# renaming is done from the parent company
		self.assertRaisesRegex(frappe.ValidationError, "exists in parent company", update_account_number,
			"_Test Renumbered Account - _TC4", "_Test Renamed Account", "5001")

		self.assertEqual(update_account_number(parent, "_Test Renamed Account", "5001"),
			"5001 - _Test Renamed Account - _TC3")
		self.assertEqual(
			frappe.db.get_value("Account", {"company": "_Test Company 5", "account_number": "5001"}, "name"),
			"5001 - _Test Renamed Account - _TC5",
		)

		# a number used by another account of the company
		create_account(account_name="_Test Other Numbered", parent_account="Temporary Accounts - _TC3",
			company="_Test Company 3")
		self.assertRaisesRegex(frappe.ValidationError, "Account Number 5001 already used", update_account_number,
			"_Test Other Numbered - _TC3", "_Test Other Numbered", "5001")


def _make_test_records(verbose=None):
	from frappe.tests.utils import make_test_objects

	accounts = [
		# [account_name, parent_account, is_group]
		["_Test Bank", "Bank Accounts", 0, "Bank", None],
		["_Test Bank USD", "Bank Accounts", 0, "Bank", "USD"],
		["_Test Bank EUR", "Bank Accounts", 0, "Bank", "EUR"],
		["_Test Cash", "Cash In Hand", 0, "Cash", None],

		["_Test Account Stock Expenses", "Direct Expenses", 1, None, None],
		["_Test Account Shipping Charges", "_Test Account Stock Expenses", 0, "Chargeable", None],
		["_Test Account Customs Duty", "_Test Account Stock Expenses", 0, "Tax", None],
		["_Test Account Insurance Charges", "_Test Account Stock Expenses", 0, "Chargeable", None],
		["_Test Account Stock Adjustment", "_Test Account Stock Expenses", 0, "Stock Adjustment", None],
		["_Test Employee Advance", "Current Assets", 0, "Receivable", None],

		["_Test Account Tax Assets", "Current Assets", 1, None, None],
		["_Test Account VAT", "_Test Account Tax Assets", 0, "Tax", None],
		["_Test Account Service Tax", "_Test Account Tax Assets", 0, "Tax", None],

		["_Test Account Reserves and Surplus", "Current Liabilities", 0, None, None],

		["_Test Account Cost for Goods Sold", "Expenses", 0, None, None],
		["_Test Account Excise Duty", "_Test Account Tax Assets", 0, "Tax", None],
		["_Test Account Education Cess", "_Test Account Tax Assets", 0, "Tax", None],
		["_Test Account S&H Education Cess", "_Test Account Tax Assets", 0, "Tax", None],
		["_Test Account CST", "Direct Expenses", 0, "Tax", None],
		["_Test Account Discount", "Direct Expenses", 0, None, None],
		["_Test Write Off", "Indirect Expenses", 0, None, None],
		["_Test Exchange Gain/Loss", "Indirect Expenses", 0, None, None],

		["_Test Account Sales", "Direct Income", 0, None, None],

		# related to Account Inventory Integration
		["_Test Account Stock In Hand", "Current Assets", 0, None, None],

		# fixed asset depreciation
		["_Test Fixed Asset", "Current Assets", 0, "Fixed Asset", None],
		["_Test Accumulated Depreciations", "Current Assets", 0, "Accumulated Depreciation", None],
		["_Test Depreciations", "Expenses", 0, None, None],
		["_Test Gain/Loss on Asset Disposal", "Expenses", 0, None, None],

		# Receivable / Payable Account
		["_Test Receivable", "Current Assets", 0, "Receivable", None],
		["_Test Payable", "Current Liabilities", 0, "Payable", None],
		["_Test Receivable USD", "Current Assets", 0, "Receivable", "USD"],
		["_Test Payable USD", "Current Liabilities", 0, "Payable", "USD"],
	]

	for company, abbr in [["_Test Company", "_TC"], ["_Test Company 1", "_TC1"], ["_Test Company with perpetual inventory", "TCP1"]]:
		test_objects = make_test_objects("Account", [{
				"doctype": "Account",
				"account_name": account_name,
				"parent_account": parent_account + " - " + abbr,
				"company": company,
				"is_group": is_group,
				"account_type": account_type,
				"account_currency": currency,
			} for account_name, parent_account, is_group, account_type, currency in accounts])

	# the test runner commits the records it makes, but not those made here
	frappe.db.commit()

	return test_objects


def get_inventory_account(company, warehouse=None):
	account = None
	if warehouse:
		account = get_warehouse_account(frappe.get_doc("Warehouse", warehouse))
	else:
		account = get_company_default_inventory_account(company)

	return account


def create_account(**kwargs):
	account = frappe.db.get_value("Account", filters={"account_name": kwargs.get("account_name"), "company": kwargs.get("company")})
	if account:
		return account
	else:
		account = frappe.get_doc({
			"doctype": "Account",
			"account_name": kwargs.get("account_name"),
			"account_type": kwargs.get("account_type"),
			"parent_account": kwargs.get("parent_account"),
			"company": kwargs.get("company"),
			"is_group": kwargs.get("is_group"),
		})

		account.save()
		return account.name
