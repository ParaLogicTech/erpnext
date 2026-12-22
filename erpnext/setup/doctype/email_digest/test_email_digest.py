# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from datetime import date, datetime
from unittest.mock import patch

import frappe
from frappe.email.doctype.email_account.email_account import EmailAccount
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
from erpnext.selling.doctype.quotation.test_quotation import make_quotation
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.setup.doctype.email_digest.email_digest import EmailDigest, get_digest_msg, send
from erpnext.tests.utils import get_user_without_roles

CREDIT_CARD_ACCOUNT = "_Test Digest Credit Card - _TC"
CARDS = (
	"income", "expenses_booked", "income_year_to_date", "expense_year_to_date", "bank_balance", "credit_balance",
	"invoiced_amount", "payables", "sales_orders_to_bill", "purchase_orders_to_bill", "sales_order", "purchase_order",
	"sales_orders_to_deliver", "purchase_orders_to_receive", "sales_invoice", "purchase_invoice", "new_quotations",
	"pending_quotations",
)
LISTS = ("calendar_events", "todo_list", "notifications", "issue", "project", "purchase_orders_items_overdue")
# a Wednesday
NOW = datetime(2026, 3, 4, 9, 30)


def get_error_logs():
	return set(frappe.get_all("Error Log", {"reference_doctype": "Email Digest"}, pluck="name"))


def make_digest(frequency="Daily", **kwargs):
	return frappe.get_doc({
		"doctype": "Email Digest",
		"company": "_Test Company",
		"frequency": frequency,
		"recipient_list": "Administrator",
		**kwargs,
	})


class TestEmailDigest(IntegrationTestCase):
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
		digest = make_digest()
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
		digest = make_digest(__newname="_Test Email Digest", recipient_list="test@example.com").insert()

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_digest_msg, digest.name)

	@patch("erpnext.setup.doctype.email_digest.email_digest.now_datetime", return_value=NOW)
	def test_periods(self, _now_datetime):
		def dates(digest):
			return (digest.future_from_date, digest.future_to_date, digest.past_from_date, digest.past_to_date)

		# each digest covers the last whole period, compared with the one before, and is sent the day after
		daily, weekly, monthly = (make_digest(frequency) for frequency in ("Daily", "Weekly", "Monthly"))
		self.assertEqual(dates(daily), (date(2026, 3, 3), date(2026, 3, 3), date(2026, 3, 2), date(2026, 3, 2)))
		self.assertEqual(daily.get_next_sending(), date(2026, 3, 4))
		self.assertEqual(dates(weekly), (date(2026, 2, 23), date(2026, 3, 1), date(2026, 2, 16), date(2026, 2, 22)))
		self.assertEqual(weekly.get_next_sending(), date(2026, 3, 2))
		self.assertEqual(dates(monthly), (date(2026, 2, 1), date(2026, 2, 28), date(2026, 1, 1), date(2026, 1, 31)))
		self.assertEqual(monthly.get_next_sending(), date(2026, 3, 1))

	@patch("erpnext.setup.doctype.email_digest.email_digest.now_datetime", return_value=NOW)
	@patch.object(EmailAccount, "find_outgoing")
	@patch("frappe.sendmail")
	def test_send_due_digests(self, sendmail, _find_outgoing, _now_datetime):
		disabled_user = "_test_digest_disabled@example.com"
		if not frappe.db.exists("User", disabled_user):
			frappe.get_doc({"doctype": "User", "email": disabled_user, "first_name": "Disabled", "enabled": 0}).insert()

		failing = make_digest(__newname="_Test Failing Digest", enabled=1).insert()
		daily = make_digest(__newname="_Test Daily Digest", recipient_list=f"Administrator\n{disabled_user}", enabled=1).insert()
		weekly = make_digest("Weekly", __newname="_Test Weekly Digest", enabled=1).insert()

		build = EmailDigest.get_msg_html

		def get_msg_html(digest):
			if digest.name == failing.name:
				raise frappe.ValidationError
			return build(digest)

		error_logs = get_error_logs()
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("test@example.com")
		with patch.object(EmailDigest, "get_msg_html", get_msg_html):
			send()

		# Error Logs aren't rolled back
		new_error_logs = get_error_logs() - error_logs
		self.addCleanup(frappe.db.delete, "Error Log", {"name": ["in", list(new_error_logs)]})

		# a failing digest doesn't stop the others; only enabled recipients get one, on its sending day
		sent = [(call.kwargs["reference_name"], call.kwargs["recipients"]) for call in sendmail.call_args_list
			if call.kwargs.get("reference_doctype") == "Email Digest"]
		self.assertIn((daily.name, "Administrator"), sent)
		self.assertNotIn(disabled_user, [recipient for _name, recipient in sent])
		self.assertNotIn(weekly.name, [name for name, _recipient in sent])
		self.assertNotIn(failing.name, [name for name, _recipient in sent])
		self.assertEqual([frappe.db.get_value("Error Log", name, "reference_name") for name in new_error_logs], [failing.name])
		self.assertEqual(frappe.session.user, "test@example.com")

	@patch.object(EmailAccount, "find_outgoing", return_value=None)
	@patch("frappe.sendmail")
	def test_send_without_outgoing_email_account(self, sendmail, _find_outgoing):
		make_digest(__newname="_Test Daily Digest", enabled=1).insert()
		error_logs = get_error_logs()
		send()

		self.assertFalse([call for call in sendmail.call_args_list if call.kwargs.get("reference_doctype") == "Email Digest"])
		self.assertEqual(get_error_logs(), error_logs)

	def test_full_digest(self):
		for frequency in ("Daily", "Weekly", "Monthly"):
			digest = make_digest(frequency, **dict.fromkeys(CARDS + LISTS, 1))
			html = digest.get_msg_html()
			self.assertIn(digest.meta.get_label("income"), html)
			self.assertIn(digest.meta.get_label("pending_quotations"), html)

	def test_cards_are_not_cached(self):
		digest = make_digest(sales_invoice=1)

		def build_card():
			context = frappe._dict()
			digest.set_accounting_cards(context)
			# as in a new request
			frappe.local.cache.clear()
			return context.cards[0]

		before = build_card()
		create_sales_invoice(posting_date=add_days(today(), -1), qty=1, rate=1234)
		after = build_card()
		self.assertEqual(after.count, before.count + 1)

	def test_invoice_and_quotation_cards_skip_drafts(self):
		digest = make_digest()
		yesterday = add_days(today(), -1)

		def counts():
			return digest.get_sales_invoice()["count"], digest.get_pending_quotations()["count"]

		before = counts()
		si = create_sales_invoice(posting_date=yesterday, qty=1, rate=1234, do_not_submit=True)
		quotation = make_quotation(transaction_date=yesterday, do_not_submit=True)
		self.assertEqual(counts(), before)

		si.submit()
		quotation.submit()
		self.assertEqual(counts(), (before[0] + 1, before[1] + 1))

	def test_order_cards_by_company(self):
		digest = make_digest()
		yesterday = add_days(today(), -1)
		order_cards = ("sales_orders_to_bill", "sales_orders_to_deliver", "purchase_orders_to_bill",
			"purchase_orders_to_receive")

		def counts():
			return [getattr(digest, "get_" + card)()["count"] for card in order_cards]

		before = counts()
		so = make_sales_order(transaction_date=yesterday)
		po = create_purchase_order(transaction_date=yesterday)
		self.assertEqual(counts(), [count + 1 for count in before])

		for doc in (so, po):
			frappe.db.set_value(doc.doctype, doc.name, "company", "_Test Company 1")
		self.assertEqual(counts(), before)

	def test_overdue_purchase_order_items(self):
		po = create_purchase_order(qty=10, rate=50)
		other = create_purchase_order(qty=5, rate=20)
		for doc in (po, other):
			frappe.db.set_value("Purchase Order Item", doc.items[0].name, "schedule_date", add_days(today(), -2))
		frappe.db.set_value("Purchase Order", other.name, "company", "_Test Company 1")

		orders, items = make_digest().get_purchase_orders_items_overdue_list()
		self.assertIn(po.name, [d.po for d in orders])
		self.assertNotIn(other.name, [d.po for d in orders])
		item = next(d for d in items if d.parent == po.name)
		self.assertEqual(item.missing_qty, 10)
		self.assertIn("500", item.amount)

		# a digest without overdue items is still sent
		with patch.object(EmailDigest, "get_purchase_orders_items_overdue_list", return_value=([], [])):
			html = make_digest(purchase_orders_items_overdue=1).get_msg_html()
		self.assertNotIn("Purchase Order Items not received on time", html)
