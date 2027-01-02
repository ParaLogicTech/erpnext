# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests.utils import change_settings
from frappe.utils import add_to_date, now_datetime

from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice
from erpnext.accounts.doctype.stock_accounting_repost import stock_accounting_repost as repost
from erpnext.accounts.general_ledger import StockAccountInvalidTransaction
from erpnext.controllers import stock_controller
from erpnext.setup.doctype.company.company import freeze_accounts
from erpnext.stock.doctype.delivery_note.delivery_note import DeliveryNote
from erpnext.stock.report.stock_and_account_value_comparison.stock_and_account_value_comparison import execute
from erpnext.stock.tests.test_stock_accounting_adjustment import COMPANY, StockAccountingTestCase
from erpnext.tests.utils import make_restricted_user


class TestStockAccountingRepost(StockAccountingTestCase):
	def setUp(self):
		super().setUp()
		self.jobs = []
		self.set_limit(1)
		for target, name, value in (
			(repost, "is_scheduler_inactive", lambda verbose=True: False),
			(repost, "enqueue_stock_accounting_repost", lambda *args, **kwargs: self.jobs.append(args)),
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def set_limit(self, limit):
		frappe.db.set_single_value("Accounts Settings", "stock_accounting_repost_limit", limit)

	@contextmanager
	def transactions_as_savepoints(self):
		"""Its commits and rollbacks only reach back to the last one"""
		rollback_to = frappe.db.rollback

		def commit():
			frappe.db.savepoint("repost_job")

		def rollback(save_point="repost_job"):
			rollback_to(save_point=save_point)

		commit()
		with (
			patch.object(frappe.db, "commit", commit),
			patch.object(frappe.db, "rollback", rollback),
		):
			yield

	def run_jobs(self):
		jobs, self.jobs = self.jobs, []
		with self.transactions_as_savepoints():
			for job in jobs:
				# it has to run as the user who submitted the transaction
				frappe.set_user("Guest")
				try:
					repost.repost_waiting_vouchers(*job)
				finally:
					frappe.set_user("Administrator")

	@contextmanager
	def error_in(self, voucher, error, times=None):
		"""When its accounting entries are updated"""
		update = stock_controller.update_gl_entries_for_stock_voucher
		calls = []

		def update_or_raise(vouchers, *args, **kwargs):
			if (voucher.doctype, voucher.name) in vouchers and (times is None or len(calls) < times):
				calls.append(vouchers)
				raise error
			return update(vouchers, *args, **kwargs)

		with patch.object(stock_controller, "update_gl_entries_for_stock_voucher", update_or_raise):
			yield calls

	def get_reposts(self, **filters):
		return {d.voucher_no: d for d in frappe.get_all("Stock Accounting Repost", filters=filters,
			fields=["name", "voucher_no", "status", "attempts", "error", "source"])}

	def fail_open_invoice(self):
		(sales_invoice,) = self.deliver(self.day3)
		reconciliation = self.reconcile(150)
		with self.error_in(sales_invoice, frappe.ValidationError("Cost Center is disabled")):
			self.run_jobs()
		return sales_invoice, reconciliation

	def test_only_more_vouchers_than_the_limit_wait(self):
		(sales_invoice,) = self.deliver(self.day3)

		self.set_limit(2)
		self.reconcile(150)
		self.assertFalse(self.get_reposts())
		self.assert_billed_cost(sales_invoice, 150)

		self.set_limit(1)
		reconciliation = self.reconcile(200, "11:00:00")
		reposts = self.get_reposts(source=reconciliation.name)
		self.assertEqual(set(reposts), {self.delivery_note.name, sales_invoice.name})
		self.assert_billed_cost(sales_invoice, 150)

		self.run_jobs()
		self.assertFalse(self.get_reposts())
		self.assert_billed_cost(sales_invoice, 200)
		self.assertEqual(self.get_balance(self.delivery_note, self.unbilled_account), 800)

	def test_nothing_waits_without_a_limit_or_background_jobs(self):
		(sales_invoice,) = self.deliver(self.day3)
		self.set_limit(0)
		self.reconcile(150)
		self.assert_billed_cost(sales_invoice, 150)

		self.set_limit(1)
		with patch.object(repost, "is_scheduler_inactive", lambda verbose=True: True):
			self.reconcile(200, "11:00:00")
		self.assert_billed_cost(sales_invoice, 200)
		self.assertFalse(self.get_reposts())

	@change_settings("Buying Settings", {"maintain_same_rate": 0})
	def test_revalued_receipt_is_updated_at_once(self):
		for doctype in ("Landed Cost Voucher", "Purchase Invoice"):
			with self.subTest(doctype):
				vouchers = self.receive_and_deliver_on_day1()
				transaction = self.make_transaction(doctype)
				transaction.submit()
				self.assert_accounts_follow_stock(self.receipt)
				waiting = self.get_reposts()
				self.assertNotIn(self.receipt.name, waiting)
				self.assertLessEqual({self.delivery_note.name, self.sales_invoice.name}, set(waiting))
				self.run_jobs()
				self.assert_accounts_follow_stock(*vouchers)

				transaction.reload()
				transaction.cancel()
				self.assertTrue(self.get_reposts())
				self.run_jobs()
				self.assertFalse(self.get_reposts())
				self.assert_accounts_follow_stock(*vouchers)

	def test_closed_vouchers_are_adjusted_together(self):
		self.allow_adjustments()
		vouchers = self.receive_and_deliver_on_day1()
		period = self.close_stock_vouchers(self.day1)
		landed_cost_voucher = self.make_transaction("Landed Cost Voucher")
		landed_cost_voucher.submit()
		self.assertFalse(self.get_adjustments_of_transaction(landed_cost_voucher))
		self.assertEqual(len(self.get_reposts()), 3)

		self.run_jobs()
		(adjustment,) = self.get_adjustments_of_transaction(landed_cost_voucher)
		self.assertEqual(str(adjustment.posting_date), self.day2)
		self.assert_accounts_follow_stock(*vouchers)

		# also once their period is open again
		self.reopen_period(period)
		landed_cost_voucher.reload()
		landed_cost_voucher.cancel()
		self.run_jobs()
		self.assertEqual(len(self.get_adjustments_of_transaction(landed_cost_voucher)), 2)
		self.assert_accounts_follow_stock(*vouchers)
		self.assertFalse(self.get_reposts())

	def test_closed_voucher_that_can_not_be_adjusted_fails_alone(self):
		self.allow_adjustments()
		sales_invoices = self.deliver(self.day1, self.day1)
		self.change_gl_entry(sales_invoices[0], self.expense_account, debit=90)
		self.close_period(self.day1)
		self.reconcile(150)
		self.run_jobs()

		self.assert_adjustments(sales_invoices[1], [50])
		self.assertFalse(self.get_adjustments(sales_invoices[0]))
		self.assertEqual({k: d.status for k, d in self.get_reposts().items()}, {sales_invoices[0].name: "Failed"})

	def test_date_of_the_adjustment_can_not_be_closed(self):
		self.allow_adjustments()
		self.deliver(self.day1)
		self.reconcile(150)
		self.reopen_period(self.close_period(self.day2, "Journal Entry"))
		self.run_jobs()

		self.close_period(self.day1)
		self.reconcile(200, "11:00:00")
		self.assert_refused(frappe.ValidationError, self.close_period, self.day2, "Journal Entry")
		self.run_jobs()
		self.close_period(self.day2, "Journal Entry")

	def test_open_and_closed_invoices_of_a_reconciliation(self):
		self.allow_adjustments()
		closed_invoice, open_invoice = self.deliver(self.day1, self.day3)
		self.close_period(self.day1)
		self.reconcile(150)
		self.run_jobs()
		self.assert_billed_cost(closed_invoice, 100)
		self.assert_adjustments(closed_invoice, [50])
		self.assert_billed_cost(open_invoice, 150)
		self.assertFalse(self.get_adjustments(open_invoice))

	def test_refused_at_once_without_the_role(self):
		*closed_invoices, open_invoice = self.deliver(self.day1, self.day1, self.day3)
		self.close_period(self.day1)
		message = self.assert_refused(stock_controller.ClosedAccountingPeriod, self.reconcile, 150)
		for sales_invoice in closed_invoices:
			self.assertIn(sales_invoice.name, message)
		self.assertNotIn(open_invoice.name, message)
		self.assertFalse(self.get_reposts())

	def test_one_failed_voucher_does_not_stop_the_others(self):
		make_restricted_user(self, ["Accounts Manager"])
		frappe.set_user("Administrator")
		self.allow_adjustments()
		sales_invoice, reconciliation = self.fail_open_invoice()

		failed = self.get_reposts()
		self.assertEqual(set(failed), {sales_invoice.name})
		self.assertEqual(failed[sales_invoice.name].status, "Failed")
		self.assertIn("Cost Center is disabled", failed[sales_invoice.name].error)
		self.assert_billed_cost(sales_invoice, 100)
		self.assertEqual(self.get_balance(self.delivery_note, self.unbilled_account), 600)
		self.assertEqual(repost.get_stock_accounting_repost_status(reconciliation.doctype, reconciliation.name),
			{"waiting": 0, "failed": 1, "overdue": 0})
		notified_users = frappe.get_all("Notification Log", filters={"document_name": reconciliation.name}, pluck="for_user")
		self.assertIn("Administrator", notified_users)
		self.assertIn("test_restricted@example.com", notified_users)

		repost.retry_for_form([failed[sales_invoice.name].name])
		self.run_jobs()
		self.assertFalse(self.get_reposts())
		self.assert_billed_cost(sales_invoice, 150)

	def test_open_forms_are_reloaded(self):
		sales_invoice = self.deliver(self.day3)[0]
		reconciliation = self.reconcile(150)
		reposts = self.get_reposts()
		with (
			patch.object(repost, "notify_doc_update") as notify_doc_update,
			self.error_in(sales_invoice, frappe.ValidationError("Cost Center is disabled")),
		):
			self.run_jobs()

		notify_list = {}
		for call in notify_doc_update.call_args_list:
			doctype, name = call.args[:2]
			notify_list[doctype, name] = call.kwargs.get("notify_list", True)

		self.assertFalse(notify_list["Sales Invoice", sales_invoice.name])
		self.assertFalse(notify_list["Stock Reconciliation", reconciliation.name])
		self.assertTrue(notify_list["Stock Accounting Repost", reposts[sales_invoice.name].name])
		# deleted, as it was updated
		self.assertNotIn(("Stock Accounting Repost", reposts[self.delivery_note.name].name), notify_list)

	def test_affected_voucher_shows_its_status(self):
		def get_status():
			doc = frappe.get_doc("Sales Invoice", sales_invoice.name)
			doc.run_method("onload")
			return doc.get_onload("voucher_stock_accounting_repost")

		sales_invoice, reconciliation = self.fail_open_invoice()
		self.assertEqual(get_status(), {
			"failed": True,
			"overdue": False,
			"source_type": "Stock Reconciliation",
			"source": reconciliation.name,
			"error": "Cost Center is disabled",
		})

		make_restricted_user(self, ["Sales User"])
		self.assertEqual(get_status(), {"failed": True, "overdue": False})

		frappe.set_user("Administrator")
		repost.retry_for_form([self.get_reposts()[sales_invoice.name].name])
		self.assertFalse(get_status()["failed"])
		self.run_jobs()
		self.assertIsNone(get_status())

	def test_updated_message_is_shown_to_who_started_it(self):
		def get_messages():
			with patch.object(frappe, "publish_realtime") as publish_realtime:
				self.run_jobs()
			return {
				call.kwargs["user"]: call.args[1]["message"]
				for call in publish_realtime.call_args_list if call.args[0] == "msgprint"
			}

		make_restricted_user(self, ["Stock Manager"])
		frappe.set_user("Administrator")
		(sales_invoice,) = self.deliver(self.day3)
		self.reconcile(150)
		with self.error_in(sales_invoice, frappe.ValidationError("Cost Center is disabled")):
			messages = get_messages()
		# only the delivery note was updated
		self.assertEqual(set(messages), {"Administrator"})
		self.assertIn("<strong>1 voucher</strong>", messages["Administrator"])

		frappe.set_user("test_restricted@example.com")
		repost.retry_for_form([self.get_reposts()[sales_invoice.name].name])
		frappe.set_user("Administrator")
		self.assertEqual(set(get_messages()), {"test_restricted@example.com"})

	def test_failed_retry_notifies_only_who_retried(self):
		make_restricted_user(self, ["Stock Manager"])
		frappe.set_user("Administrator")
		sales_invoice, reconciliation = self.fail_open_invoice()
		name = self.get_reposts()[sales_invoice.name].name

		def fail_retry(user):
			frappe.db.delete("Notification Log", {"document_name": reconciliation.name})
			frappe.set_user(user)
			repost.retry_for_form([name])
			frappe.set_user("Administrator")
			with self.error_in(sales_invoice, frappe.ValidationError("Cost Center is disabled")):
				self.run_jobs()
			return dict(frappe.get_all("Notification Log", filters={"document_name": reconciliation.name},
				fields=["for_user", "subject"], as_list=True))

		subjects = fail_retry("test_restricted@example.com")
		self.assertEqual(set(subjects), {"test_restricted@example.com"})
		self.assertIn("<strong>1 voucher</strong>", subjects["test_restricted@example.com"])
		self.assertEqual(set(fail_retry("Administrator")), {"Administrator"})

		# overdue, and never notified
		frappe.db.set_value("Stock Accounting Repost", name, {
			"status": "Waiting",
			"retried_by": None,
			"notified": 0,
			"creation": add_to_date(now_datetime(), hours=-2),
		})
		self.assertIn("Administrator", fail_retry("test_restricted@example.com"))

	def test_failure_is_only_notified_to_users_of_the_company(self):
		_sales_invoice, reconciliation = self.fail_open_invoice()
		for company, is_notified in ((COMPANY, True), ("_Test Company 1", False)):
			with self.subTest(company):
				make_restricted_user(self, ["Accounts Manager"], allow="Company", for_value=company)
				frappe.set_user("Administrator")
				frappe.db.delete("Notification Log", {"document_name": reconciliation.name})
				frappe.db.set_value("Stock Accounting Repost", {"source": reconciliation.name}, "notified", 0)
				with self.transactions_as_savepoints():
					repost.notify_failed_reposts(reconciliation.doctype, reconciliation.name, "Administrator")
				users = frappe.get_all("Notification Log", filters={"document_name": reconciliation.name}, pluck="for_user")
				self.assertIn("Administrator", users)
				self.assertEqual("test_restricted@example.com" in users, is_notified)

	def test_submitter_without_access_is_sent_to_the_transaction(self):
		make_restricted_user(self, ["Stock User"])
		frappe.set_user("Administrator")
		sales_invoice, reconciliation = self.fail_open_invoice()
		frappe.db.set_value("Stock Accounting Repost", {"voucher_no": sales_invoice.name}, {
			"owner": "test_restricted@example.com",
			"notified": 0,
		})
		frappe.db.delete("Notification Log", {"document_name": reconciliation.name})

		with (
			self.transactions_as_savepoints(),
			patch.object(repost, "get_users_with_role", return_value=["Administrator"]) as get_users,
		):
			repost.notify_failed_reposts(reconciliation.doctype, reconciliation.name, "test_restricted@example.com")
		get_users.assert_called_once_with("Accounts Manager")
		links = dict(frappe.get_all("Notification Log", filters={"document_name": reconciliation.name},
			fields=["for_user", "link"], as_list=True))
		self.assertEqual(set(links), {"Administrator", "test_restricted@example.com"})
		self.assertIn("stock-accounting-repost", links["Administrator"])
		self.assertFalse(links["test_restricted@example.com"])

	def test_overdue_voucher_can_be_retried(self):
		(sales_invoice,) = self.deliver(self.day3)
		self.reconcile(150)
		self.jobs.clear()
		names = [d.name for d in self.get_reposts().values()]
		self.assert_refused(frappe.ValidationError, repost.retry_for_form, names)

		frappe.db.set_value("Stock Accounting Repost", {"name": ["in", names]}, "creation",
			add_to_date(now_datetime(), hours=-2))
		repost.retry_for_form(names)
		self.run_jobs()
		self.assertFalse(self.get_reposts())
		self.assert_billed_cost(sales_invoice, 150)

	def test_busy_voucher_is_tried_again(self):
		(sales_invoice,) = self.deliver(self.day3)
		self.reconcile(150)

		with self.error_in(sales_invoice, frappe.QueryTimeoutError()) as calls:
			self.run_jobs()
		self.assertEqual(len(calls), 2)
		waiting = self.get_reposts()
		self.assertEqual(set(waiting), {sales_invoice.name})
		self.assertEqual((waiting[sales_invoice.name].status, waiting[sales_invoice.name].attempts), ("Waiting", 0))

		repost.resume_stock_accounting_reposts()
		self.assertFalse(self.jobs)
		frappe.db.sql("update `tabStock Accounting Repost` set modified = %s", [add_to_date(now_datetime(), minutes=-11)])
		repost.resume_stock_accounting_reposts()
		with self.error_in(sales_invoice, frappe.QueryDeadlockError(), times=1):
			self.run_jobs()
		self.assertFalse(self.get_reposts())
		self.assert_billed_cost(sales_invoice, 150)

	def test_voucher_that_stops_the_job_fails_after_three_times(self):
		(sales_invoice,) = self.deliver(self.day3)
		self.reconcile(150)
		(job,) = self.jobs
		for _i in range(3):
			self.jobs = [job]
			with self.error_in(sales_invoice, SystemExit()), self.assertRaises(SystemExit):
				self.run_jobs()
			self.assertEqual(self.get_reposts()[sales_invoice.name].status, "Waiting")

		self.jobs = [job]
		self.run_jobs()
		failed = self.get_reposts()
		self.assertEqual(set(failed), {sales_invoice.name})
		self.assertEqual(failed[sales_invoice.name].status, "Failed")

	def test_failures_of_a_stopped_job_are_notified_later(self):
		sales_invoices = self.deliver(self.day3, self.day3)
		reconciliation = self.reconcile(150)
		(job,) = self.jobs
		update = stock_controller.update_gl_entries_for_stock_voucher

		def fail_then_stop(vouchers, *args, **kwargs):
			if vouchers == [("Sales Invoice", sales_invoices[0].name)]:
				raise frappe.ValidationError("Cost Center is disabled")
			if vouchers == [("Sales Invoice", sales_invoices[1].name)]:
				raise SystemExit
			return update(vouchers, *args, **kwargs)

		with patch.object(stock_controller, "update_gl_entries_for_stock_voucher", fail_then_stop), self.assertRaises(SystemExit):
			self.run_jobs()

		with patch.object(repost, "get_users_with_role", return_value=[]) as get_users:
			self.allow_adjustments()
			self.jobs = [job]
			self.run_jobs()
			self.jobs = [job]
			self.run_jobs()
		self.assertEqual(get_users.call_count, 1)
		self.assertEqual({k: d.status for k, d in self.get_reposts(source=reconciliation.name).items()},
			{sales_invoices[0].name: "Failed"})

	def test_closed_voucher_with_an_error_fails_alone(self):
		self.allow_adjustments()
		sales_invoices = self.deliver(self.day1, self.day1)
		self.close_period(self.day1)
		self.reconcile(150)

		get_gl_entries = SalesInvoice.get_gl_entries

		def get_or_raise(doc, *args, **kwargs):
			if doc.name == sales_invoices[0].name:
				raise frappe.ValidationError("Expense Account not set")
			return get_gl_entries(doc, *args, **kwargs)

		with patch.object(SalesInvoice, "get_gl_entries", get_or_raise):
			self.run_jobs()
		self.assert_adjustments(sales_invoices[1], [50])
		self.assertEqual({k: d.error for k, d in self.get_reposts().items()}, {sales_invoices[0].name: "Expense Account not set"})

	def test_other_closed_vouchers_are_adjusted_without_a_broken_one(self):
		get_gl_entries = DeliveryNote.get_gl_entries

		def get_unbalanced(doc, *args, **kwargs):
			gl_entries = get_gl_entries(doc, *args, **kwargs)
			gl_entries[0].debit += 5
			return gl_entries

		def raise_error(doc, *args, **kwargs):
			raise TypeError("unsupported operand")

		self.allow_adjustments()
		vouchers = self.receive_and_deliver_on_day1()
		self.close_stock_vouchers(self.day1)
		for method, error in ((get_unbalanced, "Debit and Credit not equal"), (raise_error, "unsupported operand")):
			with self.subTest(error):
				landed_cost_voucher = self.make_transaction("Landed Cost Voucher")
				landed_cost_voucher.submit()
				with patch.object(DeliveryNote, "get_gl_entries", method):
					self.run_jobs()
				((voucher_no, failed),) = self.get_reposts().items()
				self.assertEqual(voucher_no, self.delivery_note.name)
				self.assertIn(error, failed.error)
				self.assertEqual(len(self.get_adjustments_of_transaction(landed_cost_voucher)), 1)

				repost.retry_for_form([failed.name])
				self.run_jobs()
				self.assertFalse(self.get_reposts())
				self.assert_accounts_follow_stock(*vouchers)

	def test_failure_leaves_records_of_other_sources(self):
		(sales_invoice,) = self.deliver(self.day3)
		first, second = self.reconcile(150), self.reconcile(200, "11:00:00")
		self.jobs = self.jobs[:1]
		with self.error_in(sales_invoice, frappe.ValidationError("Cost Center is disabled")):
			self.run_jobs()
		self.assertEqual(self.get_reposts(source=first.name)[sales_invoice.name].status, "Failed")
		self.assertEqual(self.get_reposts(source=second.name)[sales_invoice.name].status, "Waiting")

	def test_failure_is_cleared_by_a_later_transaction(self):
		sales_invoice, _reconciliation = self.fail_open_invoice()
		self.set_limit(0)
		self.reconcile(200, "11:00:00")
		self.assert_billed_cost(sales_invoice, 200)
		self.assertFalse(self.get_reposts())

	def test_failure_is_cleared_when_corrected_from_the_report(self):
		sales_invoice, _reconciliation = self.fail_open_invoice()
		voucher = ("Sales Invoice", sales_invoice.name)
		stock_controller.update_gl_entries_for_stock_voucher([voucher], excluded_vouchers=[voucher])
		self.assertTrue(self.get_reposts())

		stock_controller.update_gl_entries_for_stock_voucher([voucher])
		self.assert_billed_cost(sales_invoice, 150)
		self.assertFalse(self.get_reposts())

	def test_failure_is_cleared_when_the_voucher_is_cancelled(self):
		sales_invoice, _reconciliation = self.fail_open_invoice()
		sales_invoice.reload()
		sales_invoice.cancel()
		self.assertFalse(self.get_reposts())

	def test_voucher_cancelled_and_deleted_while_waiting(self):
		(sales_invoice,) = self.deliver(self.day3)
		self.reconcile(150)
		sales_invoice.reload()
		sales_invoice.cancel()
		sales_invoice.delete()
		self.run_jobs()
		self.assertFalse(self.get_reposts())
		self.assertEqual(self.get_balance(self.delivery_note, self.unbilled_account), 600)

	def test_source_cancelled_while_waiting(self):
		self.allow_adjustments()
		closed_invoice, open_invoice = self.deliver(self.day1, self.day3)
		self.close_period(self.day1)
		reconciliation = self.reconcile(150)
		self.assertEqual(len(self.get_reposts()), 3)
		reconciliation.cancel()
		self.assertEqual(len(self.jobs), 2)
		self.assertEqual(repost.get_stock_accounting_repost_status("Stock Reconciliation", reconciliation.name),
			{"waiting": 3, "failed": 0, "overdue": 0})

		self.run_jobs()
		self.assertFalse(self.get_reposts())
		self.assertFalse(self.get_adjustments(closed_invoice))
		self.assert_billed_cost(closed_invoice, 100)
		self.assert_billed_cost(open_invoice, 100)
		self.assertEqual(self.get_balance(self.delivery_note, self.unbilled_account), 400)

	def test_source_can_not_be_deleted_before_its_adjustment(self):
		self.allow_adjustments()
		vouchers = self.receive_and_deliver_on_day1()
		landed_cost_voucher = self.make_transaction("Landed Cost Voucher")
		landed_cost_voucher.submit()
		self.run_jobs()

		self.close_stock_vouchers(self.day1)
		landed_cost_voucher.reload()
		landed_cost_voucher.cancel()
		message = self.assert_refused(frappe.LinkExistsError, landed_cost_voucher.delete)
		self.assertIn("adjusted", message)

		self.run_jobs()
		self.assertFalse(self.get_reposts())
		self.assert_accounts_follow_stock(*vouchers)

	def test_source_without_adjustments_can_be_deleted(self):
		(sales_invoice,) = self.deliver(self.day3)
		reconciliation = self.reconcile(150)
		reconciliation.cancel()
		reconciliation.delete()
		self.run_jobs()
		self.assertFalse(self.get_reposts())
		self.assert_billed_cost(sales_invoice, 100)

	def test_accounts_can_not_be_closed_while_vouchers_wait(self):
		self.deliver(self.day3)
		self.reconcile(150)

		self.assert_refused(frappe.ValidationError, freeze_accounts, COMPANY, self.day3, "Month end")
		freeze_accounts(COMPANY, self.day1, "Month end")
		self.assert_refused(frappe.ValidationError, self.close_period, self.day3, "Delivery Note")
		self.close_period(self.day3, "Purchase Receipt")

		period_closing_voucher = frappe.new_doc("Period Closing Voucher")
		period_closing_voucher.update({"company": COMPANY, "posting_date": self.day3})
		self.assert_refused(frappe.ValidationError, period_closing_voucher.before_submit)

		self.run_jobs()
		period_closing_voucher.before_submit()
		freeze_accounts(COMPANY, self.day3, "Month end")

	def test_no_manual_stock_journal_entry_while_vouchers_wait(self):
		journal_entry = frappe.new_doc("Journal Entry")
		journal_entry.update({"company": COMPANY, "posting_date": self.day3})
		journal_entry.append("accounts", {"account": self.get_stock_account(), "debit": 10})

		self.deliver(self.day3)
		self.reconcile(150)
		self.assertIn("background", self.assert_refused(StockAccountInvalidTransaction, journal_entry.validate_stock_accounts))

	def get_stock_account(self):
		return stock_controller.get_warehouse_account_map(COMPANY)["_Test Warehouse - _TC"].account

	def test_only_failed_vouchers_in_a_closed_period_are_dismissed(self):
		sales_invoice, _reconciliation = self.fail_open_invoice()
		name = self.get_reposts()[sales_invoice.name].name

		message = self.assert_refused(frappe.PermissionError, repost.dismiss_for_form, name, "Too old")
		self.assertIn("Please set the role", message)
		self.allow_adjustments()
		self.assert_refused(frappe.ValidationError, repost.dismiss_for_form, name, "Too old")

		self.close_period(sales_invoice.posting_date, "Purchase Receipt")
		self.assert_refused(frappe.ValidationError, repost.dismiss_for_form, name, "Too old")
		frappe.db.set_value("Company", COMPANY, "accounts_frozen_till_date", self.day3)
		self.assert_refused(frappe.MandatoryError, repost.dismiss_for_form, name, " ")
		repost.dismiss_for_form(name, "Too old")
		self.assertFalse(self.get_reposts())
		self.assertTrue(frappe.db.exists("Comment", {
			"reference_name": sales_invoice.name,
			"content": ["like", "%Too old%"],
		}))

	def test_retry_checks_permission(self):
		sales_invoice, _reconciliation = self.fail_open_invoice()
		name = self.get_reposts()[sales_invoice.name].name
		make_restricted_user(self, ["Sales User"])
		self.assert_refused(frappe.PermissionError, repost.retry_for_form, [name])

	def test_report_shows_waiting_vouchers(self):
		self.deliver(self.day3)
		self.reconcile(150)
		filters = {"company": COMPANY, "from_date": self.day1, "to_date": self.day3}
		status = {d.voucher_no: d.repost_status for d in execute(filters)[1]}
		self.assertEqual(status[self.delivery_note.name], "Waiting")
