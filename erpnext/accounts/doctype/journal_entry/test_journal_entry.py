# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import datetime

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import flt, getdate, nowdate

from erpnext.accounts.doctype.account.test_account import get_inventory_account
from erpnext.accounts.doctype.journal_entry.journal_entry import get_opening_accounts
from erpnext.accounts.utils import get_balance_on, get_balance_on_voucher
from erpnext.exceptions import InvalidAccountCurrency
from erpnext.tests.utils import get_user_without_roles


class TestJournalEntry(FrappeTestCase):
	@change_settings("Accounts Settings", {"unlink_payment_on_cancellation_of_invoice": 1})
	def test_journal_entry_with_against_jv(self):
		jv_invoice = frappe.copy_doc(test_records[2])
		base_jv = frappe.copy_doc(test_records[0])
		self.jv_against_voucher_testcase(base_jv, jv_invoice)

	@change_settings("Accounts Settings", {"unlink_advance_payment_on_cancelation_of_order": 0})
	def test_jv_against_sales_order(self):
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

		sales_order = make_sales_order(do_not_save=True)
		base_jv = frappe.copy_doc(test_records[0])
		self.jv_against_voucher_testcase(base_jv, sales_order)

	@change_settings("Accounts Settings", {"unlink_advance_payment_on_cancelation_of_order": 0})
	def test_jv_against_purchase_order(self):
		from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order

		purchase_order = create_purchase_order(do_not_save=True)
		base_jv = frappe.copy_doc(test_records[1])
		self.jv_against_voucher_testcase(base_jv, purchase_order)

	def jv_against_voucher_testcase(self, base_jv, test_voucher):
		dr_or_cr = "credit" if test_voucher.doctype in ["Sales Order", "Journal Entry"] else "debit"

		test_voucher.insert()
		test_voucher.submit()

		if test_voucher.doctype == "Journal Entry":
			self.assertTrue(frappe.db.sql("""select name from `tabJournal Entry Account`
				where account = %s and docstatus = 1 and parent = %s""",
				("_Test Receivable - _TC", test_voucher.name)))

		self.assertFalse(frappe.db.sql("""select name from `tabJournal Entry Account`
			where reference_type = %s and reference_name = %s""", (test_voucher.doctype, test_voucher.name)))

		base_jv.get("accounts")[0].set("reference_type", test_voucher.doctype)
		base_jv.get("accounts")[0].set("reference_name", test_voucher.name)
		base_jv.insert()
		base_jv.submit()

		submitted_voucher = frappe.get_doc(test_voucher.doctype, test_voucher.name)

		self.assertTrue(frappe.db.sql("""select name from `tabJournal Entry Account`
			where reference_type = %s and reference_name = %s and {0}=400""".format(dr_or_cr),
				(submitted_voucher.doctype, submitted_voucher.name)))

		if base_jv.get("accounts")[0].reference_type in ["Sales Order", "Purchase Order"]:
			self.advance_paid_testcase(base_jv, submitted_voucher, dr_or_cr)
		self.cancel_against_voucher_testcase(submitted_voucher)

	def advance_paid_testcase(self, base_jv, test_voucher, dr_or_cr):
		# Test advance paid field
		advance_paid = frappe.db.sql("""select advance_paid from `tab%s`
					where name=%s""" % (test_voucher.doctype, "%s"), (test_voucher.name))
		payment_against_order = base_jv.get("accounts")[0].get(dr_or_cr)

		self.assertTrue(flt(advance_paid[0][0]) == flt(payment_against_order))

	def cancel_against_voucher_testcase(self, test_voucher):
		if test_voucher.doctype == "Journal Entry":
			# if test_voucher is a Journal Entry, test cancellation of test_voucher
			test_voucher.cancel()
			self.assertFalse(frappe.db.sql("""select name from `tabJournal Entry Account`
				where reference_type='Journal Entry' and reference_name=%s""", test_voucher.name))

		elif test_voucher.doctype in ["Sales Order", "Purchase Order"]:
			# if test_voucher is a Sales Order/Purchase Order, test error on cancellation of test_voucher
			submitted_voucher = frappe.get_doc(test_voucher.doctype, test_voucher.name)
			self.assertRaises(frappe.LinkExistsError, submitted_voucher.cancel)

	def test_jv_against_stock_account(self):
		from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import set_perpetual_inventory
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
		set_perpetual_inventory()

		# a warehouse with its own stock account, so that the account balance matches the stock value. Only then
		# can the check tell that the Journal Entry would put them out of sync
		warehouse = create_warehouse("_Test Warehouse for JE Stock Account")

		jv = frappe.copy_doc(test_records[0])
		jv.get("accounts")[0].update({
			"account": get_inventory_account("_Test Company", warehouse),
			"company": "_Test Company",
			"party_type": None,
			"party": None,
		})

		jv.insert()

		from erpnext.accounts.general_ledger import StockAccountInvalidTransaction
		self.assertRaises(StockAccountInvalidTransaction, jv.submit)

		set_perpetual_inventory(0)

	def test_multi_currency(self):
		jv = make_journal_entry("_Test Bank USD - _TC",
			"_Test Bank - _TC", 100, exchange_rate=50, save=False)

		jv.get("accounts")[1].credit_in_account_currency = 5000
		jv.submit()

		gl_entries = frappe.db.sql("""select account, account_currency, debit, credit,
			debit_in_account_currency, credit_in_account_currency
			from `tabGL Entry` where voucher_type='Journal Entry' and voucher_no=%s
			order by account asc""", jv.name, as_dict=1)

		self.assertTrue(gl_entries)

		expected_values = {
			"_Test Bank USD - _TC": {
				"account_currency": "USD",
				"debit": 5000,
				"debit_in_account_currency": 100,
				"credit": 0,
				"credit_in_account_currency": 0,
			},
			"_Test Bank - _TC": {
				"account_currency": "INR",
				"debit": 0,
				"debit_in_account_currency": 0,
				"credit": 5000,
				"credit_in_account_currency": 5000,
			},
		}

		for field in ("account_currency", "debit", "debit_in_account_currency", "credit", "credit_in_account_currency"):
			for _i, gle in enumerate(gl_entries):
				self.assertEqual(expected_values[gle.account][field], gle[field])

		# cancel
		jv.cancel()

		gle = frappe.db.sql("""select name from `tabGL Entry`
			where voucher_type='Sales Invoice' and voucher_no=%s""", jv.name)

		self.assertFalse(gle)

	def test_reverse_journal_entry(self):
		from erpnext.accounts.doctype.journal_entry.journal_entry import make_reverse_journal_entry
		jv = make_journal_entry("_Test Bank USD - _TC",
			"Sales - _TC", 100, exchange_rate=50, save=False)

		jv.get("accounts")[1].credit_in_account_currency = 5000
		jv.get("accounts")[1].exchange_rate = 1
		jv.submit()

		rjv = make_reverse_journal_entry(jv.name)
		rjv.posting_date = nowdate()
		rjv.submit()

		gl_entries = frappe.db.sql("""select account, account_currency, debit, credit,
			debit_in_account_currency, credit_in_account_currency
			from `tabGL Entry` where voucher_type='Journal Entry' and voucher_no=%s
			order by account asc""", rjv.name, as_dict=1)

		self.assertTrue(gl_entries)

		expected_values = {
			"_Test Bank USD - _TC": {
				"account_currency": "USD",
				"debit": 0,
				"debit_in_account_currency": 0,
				"credit": 5000,
				"credit_in_account_currency": 100,
			},
			"Sales - _TC": {
				"account_currency": "INR",
				"debit": 5000,
				"debit_in_account_currency": 5000,
				"credit": 0,
				"credit_in_account_currency": 0,
			},
		}

		for field in ("account_currency", "debit", "debit_in_account_currency", "credit", "credit_in_account_currency"):
			for _i, gle in enumerate(gl_entries):
				self.assertEqual(expected_values[gle.account][field], gle[field])

	def test_disallow_change_in_account_currency_for_a_party(self):
		# create jv in USD
		jv = make_journal_entry("_Test Bank USD - _TC",
			"_Test Receivable USD - _TC", 100, save=False)

		jv.accounts[1].update({
			"party_type": "Customer",
			"party": "_Test Customer USD",
		})

		jv.submit()

		# create jv in USD, but account currency in INR
		jv = make_journal_entry("_Test Bank - _TC",
			"_Test Receivable - _TC", 100, save=False)

		jv.accounts[1].update({
			"party_type": "Customer",
			"party": "_Test Customer USD",
		})

		self.assertRaises(InvalidAccountCurrency, jv.submit)

		# back in USD
		jv = make_journal_entry("_Test Bank USD - _TC",
			"_Test Receivable USD - _TC", 100, save=False)

		jv.accounts[1].update({
			"party_type": "Customer",
			"party": "_Test Customer USD",
		})

		jv.submit()

	def test_inter_company_jv(self):
		frappe.db.set_value("Account", "Sales Expenses - _TC", "inter_company_account", 1)
		frappe.db.set_value("Account", "Buildings - _TC", "inter_company_account", 1)
		frappe.db.set_value("Account", "Sales Expenses - _TC1", "inter_company_account", 1)
		frappe.db.set_value("Account", "Buildings - _TC1", "inter_company_account", 1)
		# inter company entries are linked by inter_company_reference, with any voucher type
		jv = make_journal_entry("Sales Expenses - _TC", "Buildings - _TC", 100, posting_date=nowdate(), cost_center="Main - _TC", save=False)
		jv.multi_currency = 0
		jv.insert()
		jv.submit()

		jv1 = make_journal_entry("Sales Expenses - _TC1", "Buildings - _TC1", 100, posting_date=nowdate(), cost_center="Main - _TC1", save=False)
		jv1.inter_company_reference = jv.name
		jv1.company = "_Test Company 1"
		jv1.multi_currency = 0
		jv1.insert()
		jv1.submit()

		jv.reload()

		self.assertEqual(jv.inter_company_reference, jv1.name)
		self.assertEqual(jv1.inter_company_reference, jv.name)

		jv.cancel()
		jv1.reload()
		jv.reload()

		self.assertEqual(jv.inter_company_reference, "")
		self.assertEqual(jv1.inter_company_reference, "")

	def test_jv_reference_no_in_gle(self):
		jv = make_journal_entry("_Test Cash - _TC", "_Test Bank - _TC", 500, save=False)
		jv.append("accounts", frappe.copy_doc(jv.accounts[1]).update({"account": "_Test Account Discount - _TC", "idx": 3}))
		jv.get("accounts")[0].update({"cheque_no": "1", "cheque_date": "2019-01-01", "debit_in_account_currency": 1000})
		jv.get("accounts")[1].update({"cheque_no": "2", "cheque_date": "2019-01-02"})
		jv.cheque_no = "3"
		jv.cheque_date = "2019-01-03"
		jv.insert()
		jv.submit()

		expected_account_values = {
			"_Test Cash - _TC": {"reference_no": "1", "reference_date": datetime.date(2019, 1, 1)},
			"_Test Bank - _TC": {"reference_no": "2", "reference_date": datetime.date(2019, 1, 2)},
			"_Test Account Discount - _TC": {"reference_no": "3", "reference_date": datetime.date(2019, 1, 3)},
		}

		gle_list = frappe.db.sql("""select account, reference_no, reference_date from `tabGL Entry`
			where voucher_type = 'Journal Entry' and voucher_no = %s""", jv.name, as_dict=1)
		for gle in gle_list:
			expected_values = expected_account_values.get(gle.account)
			self.assertTrue(expected_values)
			for field, value in expected_values.items():
				self.assertEqual(gle.get(field), value)

	@change_settings("Accounts Settings", {"allow_cost_center_in_entry_of_bs_account": 1})
	def test_jv_with_cost_centre(self):
		from erpnext.accounts.doctype.cost_center.test_cost_center import create_cost_center
		cost_center = "_Test Cost Center for BS Account - _TC"
		create_cost_center(cost_center_name="_Test Cost Center for BS Account", company="_Test Company")
		jv = make_journal_entry("_Test Cash - _TC", "_Test Bank - _TC", 100, cost_center=cost_center, save=False)
		jv.voucher_type = "Bank Entry"
		jv.multi_currency = 0
		jv.cheque_no = "112233"
		jv.cheque_date = nowdate()
		jv.insert()
		jv.submit()

		expected_values = {
			"_Test Cash - _TC": {
				"cost_center": cost_center,
			},
			"_Test Bank - _TC": {
				"cost_center": cost_center,
			},
		}

		gl_entries = frappe.db.sql("""select account, cost_center, debit, credit
			from `tabGL Entry` where voucher_type='Journal Entry' and voucher_no=%s
			order by account asc""", jv.name, as_dict=1)

		self.assertTrue(gl_entries)

		for gle in gl_entries:
			self.assertEqual(expected_values[gle.account]["cost_center"], gle.cost_center)

	@change_settings("Accounts Settings", {"allow_cost_center_in_entry_of_bs_account": 1})
	def test_jv_for_enable_allow_cost_center_in_entry_of_bs_account(self):
		from erpnext.accounts.doctype.cost_center.test_cost_center import create_cost_center
		cost_center = "_Test Cost Center for BS Account - _TC"
		create_cost_center(cost_center_name="_Test Cost Center for BS Account", company="_Test Company")
		jv = make_journal_entry("_Test Cash - _TC", "_Test Bank - _TC", 100, cost_center=cost_center, save=False)
		jv.voucher_type = "Bank Entry"
		jv.multi_currency = 0
		jv.cheque_no = "112233"
		jv.cheque_date = nowdate()
		jv.insert()
		jv.submit()

		expected_values = {
			"_Test Cash - _TC": {
				"cost_center": cost_center,
			},
			"_Test Bank - _TC": {
				"cost_center": cost_center,
			},
		}

		gl_entries = frappe.db.sql("""select account, cost_center, debit, credit
			from `tabGL Entry` where voucher_type='Journal Entry' and voucher_no=%s
			order by account asc""", jv.name, as_dict=1)

		self.assertTrue(gl_entries)

		for gle in gl_entries:
			self.assertEqual(expected_values[gle.account]["cost_center"], gle.cost_center)

	@change_settings("Accounts Settings", {"allow_project_in_entry_of_bs_account": 1})
	def test_jv_with_project(self):
		from erpnext.projects.doctype.project.test_project import make_project
		project = make_project({
			"project_name": "Journal Entry Project",
			"service_template_name": "Test Service Template",
			"start_date": "2020-01-01",
		})

		jv = make_journal_entry("_Test Cash - _TC", "_Test Bank - _TC", 100, save=False)
		for d in jv.accounts:
			d.project = project.project_name
		jv.voucher_type = "Bank Entry"
		jv.multi_currency = 0
		jv.cheque_no = "112233"
		jv.cheque_date = nowdate()
		jv.insert()
		jv.submit()

		expected_values = {
			"_Test Cash - _TC": {
				"project": project.project_name,
			},
			"_Test Bank - _TC": {
				"project": project.project_name,
			},
		}

		gl_entries = frappe.db.sql("""select account, project, debit, credit
			from `tabGL Entry` where voucher_type='Journal Entry' and voucher_no=%s
			order by account asc""", jv.name, as_dict=1)

		self.assertTrue(gl_entries)

		for gle in gl_entries:
			self.assertEqual(expected_values[gle.account]["project"], gle.project)

	def test_jv_account_and_party_balance_with_cost_centre(self):
		from erpnext.accounts.doctype.cost_center.test_cost_center import create_cost_center
		from erpnext.accounts.utils import get_balance_on
		accounts_settings = frappe.get_doc("Accounts Settings")
		accounts_settings.allow_cost_center_in_entry_of_bs_account = 1
		accounts_settings.save()

		cost_center = "_Test Cost Center for BS Account - _TC"
		create_cost_center(cost_center_name="_Test Cost Center for BS Account", company="_Test Company")
		jv = make_journal_entry("_Test Cash - _TC", "_Test Bank - _TC", 100, cost_center=cost_center, save=False)
		account_balance = get_balance_on(account="_Test Bank - _TC", cost_center=cost_center)
		jv.voucher_type = "Bank Entry"
		jv.multi_currency = 0
		jv.cheque_no = "112233"
		jv.cheque_date = nowdate()
		jv.insert()
		jv.submit()

		expected_account_balance = account_balance - 100
		account_balance = get_balance_on(account="_Test Bank - _TC", cost_center=cost_center)
		self.assertEqual(expected_account_balance, account_balance)

		accounts_settings.allow_cost_center_in_entry_of_bs_account = 0
		accounts_settings.save()

	def test_jv_receivable_voucher_balance(self):
		# Receivable entry
		receivable_jv = make_journal_entry("_Test Receivable - _TC", "Sales - _TC", 500, save=False)
		receivable_jv.get("accounts")[0].update({"party_type": "Customer", "party": "_Test Customer"})
		receivable_jv.insert()
		receivable_jv.submit()
		receivable_balance = get_balance_on_voucher(receivable_jv.doctype, receivable_jv.name,
			"Customer", "_Test Customer", "_Test Receivable - _TC")
		self.assertEqual(receivable_balance, 500)

		# Attempt to allocate a receivable entry against another receivable entry
		receivable_jv2 = make_journal_entry("_Test Receivable - _TC", "Sales - _TC", 100, save=False)
		receivable_jv2.get("accounts")[0].update({"party_type": "Customer", "party": "_Test Customer",
			"reference_type": receivable_jv.doctype, "reference_name": receivable_jv.name})
		self.assertRaises(frappe.ValidationError, receivable_jv2.insert)

		# Partial payment against receivable entry
		payment_jv1 = make_journal_entry("_Test Bank - _TC", "_Test Receivable - _TC", 150, save=False)
		payment_jv1.get("accounts")[1].update({"party_type": "Customer", "party": "_Test Customer",
			"reference_type": receivable_jv.doctype, "reference_name": receivable_jv.name})
		payment_jv1.insert()
		payment_jv1.submit()
		payment_balance = get_balance_on_voucher(payment_jv1.doctype, payment_jv1.name,
			"Customer", "_Test Customer", "_Test Receivable - _TC")
		self.assertEqual(payment_balance, 0)

		receivable_balance = get_balance_on_voucher(receivable_jv.doctype, receivable_jv.name,
			"Customer", "_Test Customer", "_Test Receivable - _TC")
		self.assertEqual(receivable_balance, 350)

		# Attempt to over allocate payment against receivable entry
		payment_jv2 = make_journal_entry("_Test Bank - _TC", "_Test Receivable - _TC", 1000, save=False)
		payment_jv2.get("accounts")[1].update({"party_type": "Customer", "party": "_Test Customer",
			"reference_type": receivable_jv.doctype, "reference_name": receivable_jv.name})
		self.assertRaises(frappe.ValidationError, payment_jv2.insert)

		# Payment for the remaining balance of receivable entry
		payment_jv3 = make_journal_entry("_Test Bank - _TC", "_Test Receivable - _TC", 350, save=False)
		payment_jv3.get("accounts")[1].update({"party_type": "Customer", "party": "_Test Customer",
			"reference_type": receivable_jv.doctype, "reference_name": receivable_jv.name})
		payment_jv3.insert()
		payment_jv3.submit()
		receivable_balance = get_balance_on_voucher(receivable_jv.doctype, receivable_jv.name,
			"Customer", "_Test Customer", "_Test Receivable - _TC")
		self.assertEqual(receivable_balance, 0)

		# Cancel a payment
		payment_jv1.cancel()
		receivable_balance = get_balance_on_voucher(receivable_jv.doctype, receivable_jv.name,
			"Customer", "_Test Customer", "_Test Receivable - _TC")
		self.assertEqual(receivable_balance, 150)

	def test_jv_receivable_advance_payment_voucher_balance(self):
		# Advance payment
		payment_jv = make_journal_entry("_Test Bank - _TC", "_Test Receivable - _TC", 500, save=False)
		payment_jv.get("accounts")[1].update({"party_type": "Customer", "party": "_Test Customer"})
		payment_jv.insert()
		payment_jv.submit()
		payment_balance = get_balance_on_voucher(payment_jv.doctype, payment_jv.name,
			"Customer", "_Test Customer", "_Test Receivable - _TC")
		self.assertEqual(payment_balance, -500)

		# Attempt to allocate an advance payment against another advance payment
		payment_jv2 = make_journal_entry("_Test Bank - _TC", "_Test Receivable - _TC", 100, save=False)
		payment_jv2.get("accounts")[0].update({"party_type": "Customer", "party": "_Test Customer",
			"reference_type": payment_jv.doctype, "reference_name": payment_jv.name})
		self.assertRaises(frappe.ValidationError, payment_jv2.insert)

		# Partial return of advance payment
		return_jv1 = make_journal_entry("_Test Receivable - _TC", "_Test Bank - _TC", 150, save=False)
		return_jv1.get("accounts")[0].update({"party_type": "Customer", "party": "_Test Customer",
			"reference_type": payment_jv.doctype, "reference_name": payment_jv.name})
		return_jv1.insert()
		return_jv1.submit()
		return_balance = get_balance_on_voucher(return_jv1.doctype, return_jv1.name,
			"Customer", "_Test Customer", "_Test Receivable - _TC")
		self.assertEqual(return_balance, 0)

		payment_balance = get_balance_on_voucher(payment_jv.doctype, payment_jv.name,
			"Customer", "_Test Customer", "_Test Receivable - _TC")
		self.assertEqual(payment_balance, -350)

		# Attempt to return more than advance payment balance
		return_jv2 = make_journal_entry("_Test Receivable - _TC", "_Test Bank - _TC", 1000, save=False)
		return_jv2.get("accounts")[0].update({"party_type": "Customer", "party": "_Test Customer",
			"reference_type": payment_jv.doctype, "reference_name": payment_jv.name})
		self.assertRaises(frappe.ValidationError, return_jv2.insert)

		# Return for the remaining balance of advance payment
		return_jv3 = make_journal_entry("_Test Receivable - _TC", "_Test Bank - _TC", 350, save=False)
		return_jv3.get("accounts")[0].update({"party_type": "Customer", "party": "_Test Customer",
			"reference_type": payment_jv.doctype, "reference_name": payment_jv.name})
		return_jv3.insert()
		return_jv3.submit()
		payment_balance = get_balance_on_voucher(payment_jv.doctype, payment_jv.name,
			"Customer", "_Test Customer", "_Test Receivable - _TC")
		self.assertEqual(payment_balance, 0)

		# Cancel a return
		return_jv1.cancel()
		payment_balance = get_balance_on_voucher(payment_jv.doctype, payment_jv.name,
			"Customer", "_Test Customer", "_Test Receivable - _TC")
		self.assertEqual(payment_balance, -150)

	def test_jv_payable_voucher_balance(self):
		# Payable entry
		payable_jv = make_journal_entry("_Test Account Shipping Charges - _TC", "_Test Payable - _TC", 500, save=False)
		payable_jv.get("accounts")[1].update({"party_type": "Supplier", "party": "_Test Supplier"})
		payable_jv.insert()
		payable_jv.submit()
		payable_balance = get_balance_on_voucher(payable_jv.doctype, payable_jv.name,
			"Supplier", "_Test Supplier", "_Test Payable - _TC")
		self.assertEqual(payable_balance, 500)

		# Attempt to allocate a payable entry against another payable entry
		payable_jv2 = make_journal_entry("_Test Account Shipping Charges - _TC", "_Test Payable - _TC", 100, save=False)
		payable_jv2.get("accounts")[0].update({"party_type": "Supplier", "party": "_Test Supplier",
			"reference_type": payable_jv.doctype, "reference_name": payable_jv.name})
		self.assertRaises(frappe.ValidationError, payable_jv2.insert)

		# Partial payment against payable entry
		payment_jv1 = make_journal_entry("_Test Payable - _TC", "_Test Bank - _TC", 150, save=False)
		payment_jv1.get("accounts")[0].update({"party_type": "Supplier", "party": "_Test Supplier",
			"reference_type": payable_jv.doctype, "reference_name": payable_jv.name})
		payment_jv1.insert()
		payment_jv1.submit()
		payment_balance = get_balance_on_voucher(payment_jv1.doctype, payment_jv1.name,
			"Supplier", "_Test Supplier", "_Test Payable - _TC")
		self.assertEqual(payment_balance, 0)

		payable_balance = get_balance_on_voucher(payable_jv.doctype, payable_jv.name,
			"Supplier", "_Test Supplier", "_Test Payable - _TC")
		self.assertEqual(payable_balance, 350)

		# Attempt to over allocate payment against payable entry
		payable_jv2 = make_journal_entry("_Test Payable - _TC", "_Test Bank - _TC", 1000, save=False)
		payable_jv2.get("accounts")[0].update({"party_type": "Supplier", "party": "_Test Supplier",
			"reference_type": payable_jv.doctype, "reference_name": payable_jv.name})
		self.assertRaises(frappe.ValidationError, payable_jv2.insert)

		# Payment for the remaining balance of payable entry
		payment_jv3 = make_journal_entry("_Test Payable - _TC", "_Test Bank - _TC", 350, save=False)
		payment_jv3.get("accounts")[0].update({"party_type": "Supplier", "party": "_Test Supplier",
			"reference_type": payable_jv.doctype, "reference_name": payable_jv.name})
		payment_jv3.insert()
		payment_jv3.submit()
		payable_balance = get_balance_on_voucher(payable_jv.doctype, payable_jv.name,
			"Supplier", "_Test Supplier", "_Test Payable - _TC")
		self.assertEqual(payable_balance, 0)

		# Cancel a payment
		payment_jv1.cancel()
		payable_balance = get_balance_on_voucher(payable_jv.doctype, payable_jv.name,
			"Supplier", "_Test Supplier", "_Test Payable - _TC")
		self.assertEqual(payable_balance, 150)

	def test_jv_payable_advance_payment_voucher_balance(self):
		# Advance payment
		payment_jv = make_journal_entry("_Test Payable - _TC", "_Test Account Shipping Charges - _TC", 500, save=False)
		payment_jv.get("accounts")[0].update({"party_type": "Supplier", "party": "_Test Supplier"})
		payment_jv.insert()
		payment_jv.submit()
		payment_balance = get_balance_on_voucher(payment_jv.doctype, payment_jv.name,
			"Supplier", "_Test Supplier", "_Test Payable - _TC")
		self.assertEqual(payment_balance, -500)

		# Attempt to allocate an advance payment against another advance payment
		payment_jv2 = make_journal_entry("_Test Payable - _TC", "_Test Account Shipping Charges - _TC", 100, save=False)
		payment_jv2.get("accounts")[0].update({"party_type": "Supplier", "party": "_Test Supplier",
			"reference_type": payment_jv.doctype, "reference_name": payment_jv.name})
		self.assertRaises(frappe.ValidationError, payment_jv2.insert)

		# Partial return of advance payment
		return_jv1 = make_journal_entry("_Test Bank - _TC", "_Test Payable - _TC", 150, save=False)
		return_jv1.get("accounts")[1].update({"party_type": "Supplier", "party": "_Test Supplier",
			"reference_type": payment_jv.doctype, "reference_name": payment_jv.name})
		return_jv1.insert()
		return_jv1.submit()
		return_balance = get_balance_on_voucher(return_jv1.doctype, return_jv1.name,
			"Supplier", "_Test Supplier", "_Test Payable - _TC")
		self.assertEqual(return_balance, 0)

		payment_balance = get_balance_on_voucher(payment_jv.doctype, payment_jv.name,
			"Supplier", "_Test Supplier", "_Test Payable - _TC")
		self.assertEqual(payment_balance, -350)

		# Attempt to return more than advance payment balance
		return_jv2 = make_journal_entry("_Test Bank - _TC", "_Test Payable - _TC", 1000, save=False)
		return_jv2.get("accounts")[1].update({"party_type": "Supplier", "party": "_Test Supplier",
			"reference_type": payment_jv.doctype, "reference_name": payment_jv.name})
		self.assertRaises(frappe.ValidationError, return_jv2.insert)

		# Return for the remaining balance of advance payment
		return_jv3 = make_journal_entry("_Test Bank - _TC", "_Test Payable - _TC", 350, save=False)
		return_jv3.get("accounts")[1].update({"party_type": "Supplier", "party": "_Test Supplier",
			"reference_type": payment_jv.doctype, "reference_name": payment_jv.name})
		return_jv3.insert()
		return_jv3.submit()
		payment_balance = get_balance_on_voucher(payment_jv.doctype, payment_jv.name,
			"Supplier", "_Test Supplier", "_Test Payable - _TC")
		self.assertEqual(payment_balance, 0)

		# Cancel a payment
		return_jv1.cancel()
		payment_balance = get_balance_on_voucher(payment_jv.doctype, payment_jv.name,
			"Supplier", "_Test Supplier", "_Test Payable - _TC")
		self.assertEqual(payment_balance, -150)

	def test_write_off_entry_gets_outstanding_invoices(self):
		from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		si = create_sales_invoice(rate=1234.5)
		pi = make_purchase_invoice(rate=1234.5)

		for based_on, invoice in [("Accounts Receivable", si), ("Accounts Payable", pi)]:
			jv = frappe.new_doc("Journal Entry")
			jv.update({"company": "_Test Company", "voucher_type": "Write Off Entry", "write_off_based_on": based_on})

			# Invoices with an outstanding amount up to the write off amount
			jv.write_off_amount = invoice.outstanding_amount
			jv.get_outstanding_invoices()
			self.assertIn(invoice.name, [d.reference_name for d in jv.accounts])
			row = next(d for d in jv.accounts if d.reference_name == invoice.name)
			self.assertEqual(row.party, invoice.get("customer") or invoice.get("supplier"))
			self.assertEqual(row.credit_in_account_currency or row.debit_in_account_currency, invoice.outstanding_amount)

			jv.write_off_amount = invoice.outstanding_amount - 0.5
			jv.get_outstanding_invoices()
			self.assertNotIn(invoice.name, [d.reference_name for d in jv.accounts])

	def test_opening_accounts_permission(self):
		self.assertTrue(get_opening_accounts("_Test Company"))

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_opening_accounts, "_Test Company")


class TestJournalEntryForkCode(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_journal_entry_fork_code")
		self.addCleanup(frappe.db.rollback, save_point="before_test_journal_entry_fork_code")

	def test_reference_validations(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
		from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

		so = make_sales_order(qty=1, rate=100)
		po = create_purchase_order(qty=1, rate=100)
		si = create_sales_invoice(rate=100)
		draft_si = create_sales_invoice(rate=100, do_not_submit=1)
		base_jv = make_party_jv(amount=-100)
		base_jv.submit()

		for row, error in [
			({"reference_type": "Sales Order", "reference_name": so.name, "debit_in_account_currency": 100}, "Debit entry can not be linked with a Sales Order"),
			({"reference_type": "Purchase Order", "reference_name": po.name, "party_type": "Supplier", "party": "_Test Supplier", "account": "Creditors - _TC",
				"credit_in_account_currency": 100}, "Credit entry can not be linked with a Purchase Order"),
			({"reference_type": "Sales Order", "reference_name": so.name, "party": "_Test Customer 1"}, "does not match with Sales Order"),
			({"reference_type": "Sales Invoice", "reference_name": draft_si.name}, "is not submitted"),
			({"reference_type": "Sales Invoice", "reference_name": si.name, "party": "_Test Customer 1"}, "Party / Account does not match"),
			({"reference_type": "Sales Invoice", "reference_name": si.name, "credit_in_account_currency": 150}, "cannot be greater than Outstanding Amount"),
			({"reference_type": "Journal Entry", "reference_name": base_jv.name, "account": "_Test Receivable - _TC"}, "does not have account"),
			({"reference_type": "Journal Entry", "reference_name": base_jv.name, "debit_in_account_currency": 100}, "does not have any unmatched credit entry"),
			({"reference_type": "Journal Entry", "reference_name": base_jv.name, "credit_in_account_currency": 150}, "greater than the outstanding balance"),
		]:
			jv = make_party_jv(**row)
			self.assertRaisesRegex(frappe.ValidationError, error, jv.insert)

		# Against a Journal Entry without a party balance left
		jv = make_party_jv(reference_type="Journal Entry", reference_name=base_jv.name)
		jv.submit()
		jv = make_party_jv(reference_type="Journal Entry", reference_name=base_jv.name)
		self.assertRaisesRegex(frappe.ValidationError, "does not have any debit outstanding balance", jv.insert)

		# A credit note's outstanding is negative
		credit_note = create_sales_invoice(rate=100, qty=-1, is_return=1)
		jv = make_party_jv(reference_type="Sales Invoice", reference_name=credit_note.name, debit_in_account_currency=150)
		self.assertRaisesRegex(frappe.ValidationError, "cannot be greater than Outstanding Amount", jv.insert)

	def test_voucher_validations(self):
		jv = make_journal_entry("Sales Expenses - _TC", "_Test Bank - _TC", 100, save=False)
		jv.voucher_type = "Bank Entry"
		jv.insert()
		self.assertEqual(jv.is_opening, "No")
		self.assertRaisesRegex(frappe.ValidationError, "Reference No & Reference Date is required", jv.submit)

		jv.reload()
		jv.cheque_date = "2033-01-01"
		self.assertRaisesRegex(frappe.ValidationError, "Reference No is mandatory", jv.submit)

		jv = make_journal_entry("_Test Bank - _TC", "Capital Stock - _TC", 100, save=False)
		jv.voucher_type = "Opening Entry"
		jv.submit()
		self.assertEqual(jv.is_opening, "Yes")

		jv = make_journal_entry("_Test Bank - _TC", "Cash - _TC", 100, save=False)
		jv.accounts[0].update({"deposit_against_type": "Journal Entry", "deposit_against": make_journal_entry("Cash - _TC", "Sales - _TC", 100).name})
		self.assertRaisesRegex(frappe.ValidationError, "is not submitted", jv.insert)

	def test_print_format_fields(self):
		customer = frappe.get_doc({
			"doctype": "Customer", "customer_name": "_Test JE Print Customer", "customer_group": "_Test Customer Group", "territory": "_Test Territory",
		}).insert()
		customer.db_set("customer_name", "_Test JE Print Customer Name")

		# Without a bank row, the party's amount
		jv = make_party_jv(party=customer.name, other_account="Sales - _TC")
		jv.insert()
		self.assertEqual((jv.pay_to_recd_from, jv.total_amount, jv.total_amount_currency), ("_Test JE Print Customer Name", 100, "INR"))

		jv = make_party_jv(party=customer.name)
		jv.insert()
		self.assertEqual((jv.pay_to_recd_from, jv.total_amount), ("_Test JE Print Customer Name", 100))

		loc = frappe.get_doc({"doctype": "Letter of Credit", "letter_of_credit_number": "_TJE-LC-1"}).insert()
		jv = make_journal_entry("Letters of Credit - _TC", "_Test Bank - _TC", 70, save=False)
		jv.accounts[0].update({"party_type": "Letter of Credit", "party": loc.name})
		jv.insert()
		self.assertEqual((jv.pay_to_recd_from, jv.total_amount), (loc.name, 70))

	def test_get_balance(self):
		# The difference goes to the row without an amount, or to a new row
		jv = make_journal_entry("Sales Expenses - _TC", "_Test Bank - _TC", 100, save=False)
		jv.accounts[1].credit_in_account_currency = 0
		jv.set_amounts_in_company_currency()
		jv.difference = 100
		jv.get_balance()
		self.assertEqual([(flt(d.debit), flt(d.credit)) for d in jv.accounts], [(100, 0), (0, 100)])

		jv.accounts[1].credit_in_account_currency = jv.accounts[1].credit = 130
		jv.difference = -30
		jv.get_balance()
		self.assertEqual([(flt(d.debit), flt(d.credit)) for d in jv.accounts], [(100, 0), (0, 130), (30, 0)])

		jv.accounts = []
		self.assertRaisesRegex(frappe.ValidationError, "cannot be empty", jv.get_balance)

	def test_write_off_outstanding_invoices(self):
		from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		si = create_sales_invoice(rate=0.07)
		pi = make_purchase_invoice(qty=1, rate=0.07)

		for based_on, invoice, field in [("Accounts Receivable", si, "credit"), ("Accounts Payable", pi, "debit")]:
			jv = frappe.new_doc("Journal Entry")
			jv.update({"company": "_Test Company", "voucher_type": "Write Off Entry", "write_off_based_on": based_on, "write_off_amount": 0.07})
			jv.get_outstanding_invoices()
			rows = {d.reference_name: d for d in jv.accounts if d.reference_name}
			self.assertEqual(rows[invoice.name].get(field + "_in_account_currency"), 0.07, based_on)
			self.assertTrue(all(flt(d.outstanding_amount) <= 0.07 for d in frappe.get_all(invoice.doctype, {"name": ["in", list(rows)]}, ["outstanding_amount"])))
			self.assertFalse(jv.accounts[-1].account)
			self.assertEqual(flt(jv.total_debit, 2), flt(jv.total_credit, 2))

	def test_clearance_date_reset_on_cancel(self):
		cleared_jv = make_journal_entry("_Test Bank - _TC", "Sales - _TC", 100, submit=True)
		cleared_row = cleared_jv.accounts[0]
		cleared_row.db_set("clearance_date", "2033-01-05")

		jv = make_journal_entry("Sales Expenses - _TC", "_Test Bank - _TC", 10, save=False)
		jv.accounts[1].update({
			"clear_against_type": "Journal Entry", "clear_against": cleared_jv.name,
			"clear_against_detail_type": "Journal Entry Account", "clear_against_detail_name": cleared_row.name,
		})
		jv.submit()
		jv.cancel()
		self.assertIsNone(frappe.db.get_value("Journal Entry Account", cleared_row.name, "clearance_date"))
		self.assertTrue(frappe.db.exists("Comment", {"reference_name": cleared_jv.name, "content": ["like", "Removed Clearance Date%"]}))

		# An amendment doesn't keep the clearing details
		amended = frappe.copy_doc(jv)
		amended.update({"amended_from": jv.name, "docstatus": 0})
		amended.insert()
		self.assertFalse(amended.accounts[1].clear_against)

	def test_payment_from_order_and_invoice(self):
		from erpnext.accounts.doctype.journal_entry.journal_entry import (
			get_payment_entry_against_invoice,
			get_payment_entry_against_order,
		)
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

		so = make_sales_order(qty=2, rate=100)
		je = get_payment_entry_against_order("Sales Order", so.name)
		party_row = [d for d in je["accounts"] if d.get("party")][0]
		self.assertEqual((party_row["party"], party_row["credit_in_account_currency"], party_row["reference_name"]), ("_Test Customer", 200, so.name))
		je = get_payment_entry_against_order("Sales Order", so.name, amount=50, journal_entry=True)
		self.assertEqual(je.get("accounts", {"party": "_Test Customer"})[0].credit_in_account_currency, 50)
		so.db_set("per_billed", 50)
		self.assertRaisesRegex(frappe.ValidationError, "unbilled", get_payment_entry_against_order, "Sales Order", so.name)

		# A credit note is paid to the customer
		credit_note = create_sales_invoice(rate=100, qty=-1, is_return=1)
		je = get_payment_entry_against_invoice("Sales Invoice", credit_note.name)
		party_row = [d for d in je["accounts"] if d.get("party")][0]
		self.assertEqual((party_row["debit_in_account_currency"], party_row["credit_in_account_currency"]), (100, 0))

	def test_outstanding_lookups(self):
		from erpnext.accounts.doctype.journal_entry.journal_entry import get_against_jv, get_outstanding
		from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		base_jv = make_party_jv(party_type="Customer", party="_Test Customer", amount=-250, posting_date="2033-01-01")
		base_jv.submit()
		self.assertEqual(get_outstanding("Journal Entry", base_jv.name, company="_Test Company",
			party_type="Customer", party="_Test Customer", account="Debtors - _TC"), {"credit_in_account_currency": 250})

		# Searched by party, with the balance left
		filters = {"account": "Debtors - _TC", "party_type": "Customer", "party": "_Test Customer"}
		make_party_jv(reference_type="Journal Entry", reference_name=base_jv.name, amount=100).submit()
		rows = get_against_jv("Journal Entry", base_jv.name, "name", 0, 20, filters)
		self.assertEqual([r[:3] for r in rows], [[base_jv.name, getdate("2033-01-01"), "Balance: -150.0"]])
		rows = get_against_jv("Journal Entry", base_jv.name, "name", 0, 20, {"account": "Debtors - _TC", "party": "_Test Customer"})
		self.assertEqual([r[0] for r in rows], [base_jv.name])

		si = create_sales_invoice(rate=120)
		self.assertEqual(get_outstanding("Sales Invoice", si.name, company="_Test Company"), {
			"credit_in_account_currency": 120, "exchange_rate": 1, "party_type": "Customer", "party": "_Test Customer", "account": "Debtors - _TC",
		})

		loc = frappe.get_doc({"doctype": "Letter of Credit", "letter_of_credit_number": "_TJE-LC-2"}).insert()
		pi = make_purchase_invoice(qty=1, rate=80, do_not_save=1)
		pi.letter_of_credit = loc.name
		pi.credit_to = "Letters of Credit - _TC"
		pi.insert()
		pi.submit()
		self.assertEqual(get_outstanding("Purchase Invoice", pi.name, company="_Test Company"), {
			"debit_in_account_currency": 80, "exchange_rate": 1, "party_type": "Letter of Credit", "party": loc.name, "account": "Letters of Credit - _TC",
		})

	def test_account_and_party_details(self):
		from erpnext.accounts.doctype.journal_entry.journal_entry import (
			get_account_balance_and_party_type,
			get_default_bank_cash_account,
			get_party_account_and_balance,
		)

		make_party_jv(party_type="Customer", party="_Test Customer", amount=-40, posting_date="2033-01-01").submit()
		details = get_party_account_and_balance("_Test Company", "Customer", "_Test Customer", "2033-01-01")
		self.assertEqual((details["account"], details["party_name"], details["account_currency"]), ("Debtors - _TC", "_Test Customer", "INR"))
		self.assertEqual(details["party_balance"], get_balance_on(party_type="Customer", party="_Test Customer", company="_Test Company", date="2033-01-01"))

		# A loan type's account is an employee account too, unless the account is set for another party type
		loan_account = "_Test Account Excise Duty - _TC"
		customer_account = "_Test Receivable - _TC"
		for name, account in [("_Test JE Loan Type", loan_account), ("_Test JE Loan Type 2", customer_account)]:
			frappe.get_doc({"doctype": "Loan Type", "loan_name": name, "loan_account": account}).insert()
		frappe.db.set_value("Account", customer_account, "party_type", "Customer")

		for account, party_type in [
			("Debtors - _TC", "Customer"), ("Creditors - _TC", "Supplier"), ("Letters of Credit - _TC", "Letter of Credit"),
			(frappe.get_cached_value("Company", "_Test Company", "default_employee_advance_account"), "Employee"), ("Sales - _TC", ""),
			(loan_account, "Employee"), (customer_account, "Customer"),
		]:
			self.assertEqual(get_account_balance_and_party_type(account, "2033-01-01", "_Test Company")["party_type"], party_type, account)
		self.assertIsNone(get_account_balance_and_party_type("_Test No Account - _TC", "2033-01-01", "_Test Company"))

		self.assertEqual(get_default_bank_cash_account("_Test Company", mode_of_payment="Cash").account, "Cash - _TC")
		self.assertEqual(get_default_bank_cash_account("_Test Company", "Cash").account_type, "Cash")
		self.assertEqual(get_default_bank_cash_account("_Test Company"), {})

	def test_exchange_rates(self):
		from erpnext.accounts.doctype.journal_entry.journal_entry import get_average_exchange_rate, get_exchange_rate

		jv = make_journal_entry("_Test Bank USD - _TC", "_Test Bank - _TC", 100, posting_date="2033-01-01", save=False)
		jv.accounts[0].exchange_rate = 50
		jv.accounts[1].credit_in_account_currency = 5000
		jv.submit()
		self.assertEqual(get_average_exchange_rate("_Test Bank USD - _TC", "USD", "INR", "2033-01-01"),
			get_balance_on("_Test Bank USD - _TC", in_account_currency=False) / get_balance_on("_Test Bank USD - _TC"))

		advance = make_journal_entry("_Test Receivable USD - _TC", "_Test Bank - _TC", -10, save=False)
		advance.accounts[0].update({"party_type": "Customer", "party": "_Test Customer USD", "exchange_rate": 60})
		advance.accounts[1].debit_in_account_currency = 600
		advance.submit()
		self.assertEqual(get_exchange_rate("2033-01-01", "_Test Receivable USD - _TC", reference_type="Journal Entry", reference_name=advance.name,
			party_type="Customer", party="_Test Customer USD"), 60)
		self.assertEqual(get_exchange_rate("2033-01-01", "_Test Bank - _TC"), 1)
		self.assertRaisesRegex(frappe.ValidationError, "Please select correct account", get_exchange_rate, "2033-01-01", "_Test No Account - _TC")

	def test_inter_company_journal_entry(self):
		from erpnext.accounts.doctype.journal_entry.journal_entry import (
			get_other_company_account,
			get_other_company_accounts_and_cost_centers,
			get_other_company_cost_center,
			make_inter_company_journal_entry,
		)

		internal_supplier = frappe.get_doc({
			"doctype": "Supplier", "supplier_name": "_Test JE Internal Supplier", "supplier_group": "_Test Supplier Group",
			"is_internal_supplier": 1, "represents_company": "_Test Company",
			"companies": [{"company": "_Test Company 1"}],
		}).insert()
		# Only one internal customer can represent a company
		internal_customer = frappe.db.get_value("Customer", {"is_internal_customer": 1, "represents_company": "_Test Company 1"})
		if not internal_customer:
			internal_customer = frappe.get_doc({
				"doctype": "Customer", "customer_name": "_Test JE Internal Customer", "customer_group": "_Test Customer Group",
				"territory": "_Test Territory", "is_internal_customer": 1, "represents_company": "_Test Company 1",
				"companies": [{"company": "_Test Company"}],
			}).insert().name

		frappe.get_doc({"doctype": "Account", "account_name": "_Test JE Only Account", "parent_account": "Current Assets - _TC", "company": "_Test Company"}).insert()

		jv = make_journal_entry("Sales Expenses - _TC", "Debtors - _TC", 100, save=False)
		jv.multi_currency = 0
		jv.accounts[1].update({"party_type": "Customer", "party": internal_customer})
		jv.submit()

		target = make_inter_company_journal_entry(jv.name, "Inter Company Journal Entry", "_Test Company 1")
		self.assertEqual((target.company, target.voucher_type, target.inter_company_reference), ("_Test Company 1", "Inter Company Journal Entry", jv.name))
		self.assertEqual([(d.account, d.party_type, d.party, d.debit_in_account_currency, d.credit_in_account_currency) for d in target.accounts], [
			("Sales Expenses - _TC1", None, None, 0, 100),
			("Creditors - _TC1", "Supplier", internal_supplier.name, 100, 0),
		])

		# Company accounts map to the other company's, other accounts by name and type
		self.assertEqual(get_other_company_account("Debtors - _TC", "_Test Company 1"), "Debtors - _TC1")
		self.assertEqual(get_other_company_account("Sales - _TC", "_Test Company 1"), "Sales - _TC1")
		self.assertEqual(get_other_company_account("Sales - _TC", "_Test Company"), "Sales - _TC")
		self.assertIsNone(get_other_company_account("_Test JE Only Account - _TC", "_Test Company 1"))
		self.assertIsNone(get_other_company_account(None, "_Test Company 1"))

		self.assertEqual(get_other_company_cost_center("Main - _TC", "_Test Company 1"), "Main - _TC1")
		self.assertEqual(get_other_company_cost_center("_Test Cost Center - _TC", "_Test Company 1"), "Main - _TC1")
		self.assertEqual(get_other_company_cost_center("Main - _TC", "_Test Company"), "Main - _TC")
		self.assertIsNone(get_other_company_cost_center(None, "_Test Company"))

		out = get_other_company_accounts_and_cost_centers("_Test Company 1", frappe.as_json(["Sales - _TC", "_Test JE Only Account - _TC"]), frappe.as_json(["Main - _TC"]))
		self.assertEqual(out, {"accounts": {"Sales - _TC": "Sales - _TC1"}, "cost_centers": {"Main - _TC": "Main - _TC1"}, "default_cost_center": "Main - _TC1"})
		self.assertEqual(get_other_company_accounts_and_cost_centers("_Test Company 1").accounts, {})


def make_party_jv(party_type="Customer", party="_Test Customer", account="Debtors - _TC", other_account="_Test Bank - _TC", amount=100, posting_date=None, **row):
	jv = make_journal_entry(account, other_account, -amount, posting_date=posting_date, save=False)
	jv.multi_currency = 0
	if row.get("debit_in_account_currency") or row.get("credit_in_account_currency"):
		jv.accounts[0].update({"debit_in_account_currency": 0, "credit_in_account_currency": 0})
	jv.accounts[0].update({"party_type": party_type, "party": party, **row})
	if row.get("debit_in_account_currency") or row.get("credit_in_account_currency"):
		amount = flt(row.get("debit_in_account_currency")) - flt(row.get("credit_in_account_currency"))
		jv.accounts[1].update({
			"debit_in_account_currency": max(-amount, 0), "credit_in_account_currency": max(amount, 0),
		})
	return jv


def make_journal_entry(account1, account2, amount, cost_center=None, posting_date=None, exchange_rate=1, save=True, submit=False, project=None):
	if not cost_center:
		cost_center = "_Test Cost Center - _TC"

	jv = frappe.new_doc("Journal Entry")
	jv.posting_date = posting_date or nowdate()
	jv.company = "_Test Company"
	jv.user_remark = "test"
	jv.multi_currency = 1
	jv.set("accounts", [
		{
			"account": account1,
			"cost_center": cost_center,
			"project": project,
			"debit_in_account_currency": amount if amount > 0 else 0,
			"credit_in_account_currency": abs(amount) if amount < 0 else 0,
			"exchange_rate": exchange_rate,
		}, {
			"account": account2,
			"cost_center": cost_center,
			"project": project,
			"credit_in_account_currency": amount if amount > 0 else 0,
			"debit_in_account_currency": abs(amount) if amount < 0 else 0,
			"exchange_rate": exchange_rate,
		},
	])
	if save or submit:
		jv.insert()

		if submit:
			jv.submit()

	return jv


test_records = frappe.get_test_records("Journal Entry")
