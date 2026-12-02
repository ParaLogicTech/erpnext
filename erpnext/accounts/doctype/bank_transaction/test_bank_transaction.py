# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import nowdate

from erpnext.accounts.doctype.bank_reconciliation.test_bank_reconciliation import make_bank_account


class TestBankTransaction(FrappeTestCase):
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
