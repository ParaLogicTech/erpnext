# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.setup.doctype.email_digest.email_digest import get_digest_msg
from erpnext.tests.utils import get_user_without_roles

CREDIT_CARD_ACCOUNT = "_Test Digest Credit Card - _TC"


class TestEmailDigest(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_email_digest")
		self.addCleanup(frappe.db.rollback, save_point="before_test_email_digest")

	def test_bank_and_credit_balance(self):
		if not frappe.db.exists("Account", CREDIT_CARD_ACCOUNT):
			frappe.get_doc({
				"doctype": "Account",
				"account_name": "_Test Digest Credit Card",
				"parent_account": "Current Liabilities - _TC",
				"company": "_Test Company",
				"account_type": "Bank",
			}).insert()

		# A daily digest covers yesterday and compares it with the day before
		digest = frappe.get_doc({"doctype": "Email Digest", "company": "_Test Company", "frequency": "Daily"})
		bank_before, credit_before = digest.get_bank_balance(), digest.get_credit_balance()

		yesterday = add_days(today(), -1)
		make_journal_entry("_Test Bank - _TC", "Sales - _TC", 250, posting_date=yesterday, submit=True)
		make_journal_entry("_Test Account Cost for Goods Sold - _TC", CREDIT_CARD_ACCOUNT, 300, posting_date=yesterday,
			submit=True)
		# After the digest's period
		make_journal_entry("_Test Bank - _TC", "Sales - _TC", 1000, posting_date=today(), submit=True)

		bank, credit = digest.get_bank_balance(), digest.get_credit_balance()
		self.assertEqual(bank["value"] - bank_before["value"], 250)
		self.assertEqual(bank["last_value"], bank_before["last_value"])
		self.assertEqual(credit["value"] - credit_before["value"], -300)
		self.assertEqual(credit["last_value"], credit_before["last_value"])

		# The cards open the General Ledger for the bank accounts over the digest's period
		for card in (bank, credit):
			self.assertIn("/query-report/General%20Ledger?", card["label"])
			self.assertIn("account_type=Bank", card["label"])
			self.assertIn(f"from_date={digest.future_from_date}&to_date={digest.future_to_date}", card["label"])

	def test_get_digest_msg_needs_read_permission(self):
		digest = frappe.get_doc({
			"doctype": "Email Digest",
			"__newname": "_Test Email Digest",
			"company": "_Test Company",
			"frequency": "Daily",
			"recipient_list": "test@example.com",
		}).insert()

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_digest_msg, digest.name)
		frappe.set_user("Administrator")
