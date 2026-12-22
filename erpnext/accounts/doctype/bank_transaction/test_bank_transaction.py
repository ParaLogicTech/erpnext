# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from erpnext.accounts.doctype.bank_reconciliation.test_bank_reconciliation import make_bank_account
from erpnext.accounts.doctype.bank_transaction.bank_transaction import unclear_reference_payment
from erpnext.accounts.doctype.bank_transaction.bank_transaction_upload import create_bank_entries, upload_bank_statement
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.tests.utils import get_user_without_roles


class TestBankTransaction(IntegrationTestCase):
	def test_statement_import_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, upload_bank_statement)
		self.assertRaises(frappe.PermissionError, create_bank_entries, "[]", "[]", "_Test Bank Account")

	def test_unallocated_amount_saved(self):
		bank_account = frappe.db.get_value("Bank Account", {"account_name": "_Test Transaction Bank"})
		if not bank_account:
			bank_account = make_bank_account("_Test Bank - _TC", account_name="_Test Transaction Bank")

		transaction = frappe.get_doc({
			"doctype": "Bank Transaction",
			"date": nowdate(),
			"bank_account": bank_account,
			"credit": 100,
		}).insert()
		self.assertEqual(frappe.db.get_value("Bank Transaction", transaction.name, "unallocated_amount"), 100)

		transaction = frappe.get_doc("Bank Transaction", transaction.name)
		transaction.submit()
		self.assertEqual(transaction.status, "Unreconciled")

	def test_unclear_sales_invoice_payment(self):
		bank_account = frappe.db.get_value("Bank Account", {"account_name": "_Test Transaction Bank"})
		if not bank_account:
			bank_account = make_bank_account("_Test Bank - _TC", account_name="_Test Transaction Bank")

		transaction = frappe.get_doc({
			"doctype": "Bank Transaction",
			"date": nowdate(),
			"bank_account": bank_account,
			"credit": 100,
		}).insert()
		transaction.submit()

		# a cleared POS payment row and its allocation, inserted directly to skip reconciliation
		si = create_sales_invoice()
		payment = frappe.get_doc({
			"doctype": "Sales Invoice Payment",
			"parenttype": "Sales Invoice",
			"parentfield": "payments",
			"parent": si.name,
			"mode_of_payment": "Cash",
			"amount": 100,
			"clearance_date": nowdate(),
		})
		payment.db_insert()
		row = transaction.append("payment_entries", {
			"payment_document": "Sales Invoice",
			"payment_entry": si.name,
			"allocated_amount": 100,
		})
		row.db_insert()

		self.assertRaises(frappe.ValidationError, unclear_reference_payment, "Sales Invoice", si.name)

		unclear_reference_payment("Bank Transaction Payments", row.name)
		self.assertIsNone(frappe.db.get_value("Sales Invoice Payment", payment.name, "clearance_date"))
