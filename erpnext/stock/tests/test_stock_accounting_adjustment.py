from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.desk.notifications import get_open_count
from frappe.desk.query_report import run
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, flt, nowdate, strip_html

from erpnext.accounts.doctype.accounting_period.test_accounting_period import create_accounting_period
from erpnext.accounts.doctype.gl_entry.gl_entry import AccountsFrozen, ClosedAccountingPeriod
from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import make_debit_note
from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.general_ledger import StockAccountInvalidTransaction, delete_voucher_gl_entries, make_gl_entries
from erpnext.accounts.report.unbilled_stock_balance.unbilled_stock_balance import execute as unbilled_stock_balance
from erpnext.accounts.stock_accounting_adjustment import ADJUSTABLE_STOCK_VOUCHER_TYPES, get_rounded_gl_entries
from erpnext.assets.doctype.asset.test_asset import create_asset_data, set_depreciation_settings_in_company
from erpnext.controllers.stock_controller import repost_revalued_receipts, update_gl_entries_for_stock_voucher
from erpnext.stock import get_warehouse_account_map
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice, make_sales_return
from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.landed_cost_voucher.test_landed_cost_voucher import make_landed_cost_voucher
from erpnext.stock.doctype.packing_slip.test_packing_slip import create_packing_slip
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import (
	make_purchase_invoice as make_purchase_invoice_from_receipt,
)
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation import create_stock_reconciliation
from erpnext.stock.report.stock_and_account_value_comparison import stock_and_account_value_comparison as comparison
from erpnext.stock.report.stock_and_account_value_comparison.stock_and_account_value_comparison import (
	correct_vouchers,
	execute,
	post_journal_entry_for_report,
	repost_for_report,
)
from erpnext.stock.stock_balance import repost_stock_mismatch_gle
from erpnext.tests.utils import make_restricted_user, rollback_to_savepoint

COMPANY = "_Test Company"
WAREHOUSE = "_Test Warehouse - _TC"
FREIGHT = "Expenses Included In Valuation - _TC"


class StockAccountingTestCase(FrappeTestCase):
	"""Received on day 1, cost changed on day 2, delivered on day 3, invoiced on day 1 or 3"""

	def setUp(self):
		frappe.db.savepoint("stock_accounting_adjustment_test")
		self.addCleanup(rollback_to_savepoint, "stock_accounting_adjustment_test")
		self.item_code = make_item("_Test Stock Accounting Adjustment Item", {
			"is_stock_item": 1,
			"valuation_method": "Moving Average",
		}).name
		self.day1, self.day2, self.day3 = (add_days(nowdate(), -d) for d in (4, 3, 2))

		self.unbilled_account = frappe.get_doc({
			"doctype": "Account",
			"account_name": "_Test Cost Adjustment Delivered But Not Billed",
			"parent_account": "Current Assets - _TC",
			"company": COMPANY,
		}).insert().name
		frappe.db.set_value("Company", COMPANY, {
			"stock_delivered_but_not_billed": self.unbilled_account,
			"enable_perpetual_inventory": 1,
		})
		frappe.clear_document_cache("Company", COMPANY)
		self.addCleanup(frappe.clear_document_cache, "Company", COMPANY)
		frappe.local.enable_perpetual_inventory = {}
		self.addCleanup(setattr, frappe.local, "enable_perpetual_inventory", {})

		self.receive(10, 100, self.day1)

	def receive(self, qty, rate, posting_date, posting_time="10:00:00"):
		return make_stock_entry(item_code=self.item_code, target=WAREHOUSE, qty=qty, basic_rate=rate,
			posting_date=posting_date, posting_time=posting_time)

	def deliver(self, *invoice_dates):
		"""Delivers 4, and invoices 1 of them on each date"""
		self.delivery_note = create_delivery_note(item_code=self.item_code, qty=4, rate=150, posting_date=self.day3,
			posting_time="10:00:00")
		self.assertEqual(self.delivery_note.items[0].unbilled_stock_account, self.unbilled_account)

		sales_invoices = []
		for posting_date in invoice_dates:
			sales_invoice = make_sales_invoice(self.delivery_note.name)
			sales_invoice.update({"set_posting_time": 1, "posting_date": posting_date, "posting_time": "12:00:00"})
			sales_invoice.items[0].qty = 1
			sales_invoice.insert()
			sales_invoice.submit()
			sales_invoices.append(sales_invoice)

		self.expense_account = sales_invoices[0].items[0].expense_account
		return sales_invoices

	def reconcile(self, rate, posting_time="10:00:00", **kwargs):
		return create_stock_reconciliation(item_code=self.item_code, warehouse=WAREHOUSE, qty=10, rate=rate,
			posting_date=self.day2, posting_time=posting_time, **kwargs)

	def close_period(self, date, *document_types):
		document_types = document_types or ("Sales Invoice",)
		period = create_accounting_period(period_name=f"_Test Closed {document_types[0]} {date}", start_date=date,
			end_date=date, company=COMPANY)
		period.closed_documents = []
		for document_type in document_types:
			period.append("closed_documents", {"document_type": document_type, "closed": 1})
		period.insert()
		self.clear_closed_period_cache()
		self.addCleanup(self.clear_closed_period_cache)
		return period

	def reopen_period(self, period):
		period.delete()
		self.clear_closed_period_cache()

	def clear_closed_period_cache(self):
		frappe.local.cache.pop("get_closed_accounting_period", None)

	def freeze_accounts(self, date):
		frappe.db.set_value("Company", COMPANY, "accounts_frozen_till_date", date)
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", None)

	def get_balance(self, voucher, account):
		entries = frappe.get_all("GL Entry", filters={
			"voucher_type": voucher.doctype,
			"voucher_no": voucher.name,
			"account": account,
		}, fields=["debit", "credit"])
		return flt(sum(flt(d.debit) - flt(d.credit) for d in entries), 2)

	def assert_billed_cost(self, sales_invoice, cost):
		self.assertEqual(self.get_balance(sales_invoice, self.expense_account), cost)
		self.assertEqual(self.get_balance(sales_invoice, self.unbilled_account), -cost)

	def assert_refused(self, exception, method, *args, **kwargs):
		frappe.db.savepoint("refused")
		with self.assertRaises(exception) as error:
			method(*args, **kwargs)
		rollback_to_savepoint("refused")
		return str(error.exception)

	def allow_adjustments(self, role="Accounts Manager"):
		frappe.db.set_single_value("Accounts Settings", "stock_accounting_adjustment_role", role)

	def get_adjustments(self, voucher):
		names = frappe.get_all("Journal Entry Account", filters={
			"adjusted_stock_voucher_type": voucher.doctype,
			"adjusted_stock_voucher": voucher.name,
			"docstatus": 1,
		}, pluck="parent")
		return [frappe.get_doc("Journal Entry", name) for name in frappe.get_all("Journal Entry", filters={
			"name": ["in", names],
		}, order_by="creation, name", pluck="name")]

	def assert_adjustments(self, sales_invoice, amounts):
		adjustments = self.get_adjustments(sales_invoice)
		self.assertEqual(sorted(self.get_adjusted_amount(d, sales_invoice, self.expense_account) for d in adjustments),
			sorted(amounts))
		for d in adjustments:
			self.assertEqual(self.get_adjusted_amount(d, sales_invoice, self.unbilled_account),
				-self.get_adjusted_amount(d, sales_invoice, self.expense_account))
		return adjustments

	def get_adjusted_amount(self, adjustment, voucher, account):
		return flt(sum(d.debit - d.credit for d in adjustment.accounts
			if d.adjusted_stock_voucher == voucher.name and d.account == account), 2)

	def receive_and_deliver_on_day1(self):
		"""Receives 10 at 100, delivers 6 and invoices 4 of them"""
		self.item_code = make_item("_Test Landed Cost Adjustment Item", {
			"is_stock_item": 1,
			"valuation_method": "Moving Average",
		}).name
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		self.receipt = make_purchase_receipt(item_code=self.item_code, qty=10, rate=100, posting_date=self.day1,
			posting_time="10:00:00")
		self.delivery_note = create_delivery_note(item_code=self.item_code, qty=6, rate=150, posting_date=self.day1,
			posting_time="11:00:00")
		self.sales_invoice = make_sales_invoice(self.delivery_note.name)
		self.sales_invoice.items[0].qty = 4
		self.submit_on_day1(self.sales_invoice)
		self.expense_account = self.sales_invoice.items[0].expense_account
		return [self.receipt, self.delivery_note, self.sales_invoice]

	def submit_on_day1(self, voucher):
		voucher.update({"set_posting_time": 1, "posting_date": self.day1, "posting_time": "12:00:00"})
		voucher.insert()
		voucher.submit()

	def change_gl_entry(self, voucher, account, **values):
		values.update({f"{fieldname}_in_account_currency": value for fieldname, value in list(values.items())})
		frappe.db.set_value("GL Entry", {"voucher_no": voucher.name, "account": account}, values)

	def make_transaction(self, doctype, receipt=None, posting_date=None):
		"""Adds 100 to the cost of the receipt"""
		receipt = receipt or self.receipt
		if doctype == "Landed Cost Voucher":
			doc = make_landed_cost_voucher(receipt_document_type=receipt.doctype, receipt_document=receipt.name, charges=100,
				account_head=FREIGHT, do_not_save=True)
		else:
			doc = make_purchase_invoice_from_receipt(receipt.name)
			doc.set_posting_time = 1
			doc.items[0].rate = 110
		doc.posting_date = posting_date or self.day2
		return doc.insert()

	def close_stock_vouchers(self, date):
		return self.close_period(date, *ADJUSTABLE_STOCK_VOUCHER_TYPES)

	def get_adjustments_of_transaction(self, transaction):
		return [frappe.get_doc("Journal Entry", name) for name in frappe.get_all("Journal Entry", filters={
			"stock_adjustment_source_type": transaction.doctype,
			"stock_adjustment_source": transaction.name,
			"docstatus": 1,
		}, order_by="creation, name", pluck="name")]

	def get_corrected_balances(self, voucher):
		"""With its own part of the Journal Entries it shares with others"""
		balances = {}
		gl_entries = frappe.get_all("GL Entry", filters={"voucher_no": voucher.name}, fields=["account", "debit", "credit"])
		rows = frappe.get_all("Journal Entry Account", filters={"adjusted_stock_voucher": voucher.name, "docstatus": 1},
			fields=["account", "debit", "credit"])
		for d in gl_entries + rows:
			balances[d.account] = flt(balances.get(d.account, 0) + d.debit - d.credit, 2)
		return {account: balance for account, balance in balances.items() if balance}

	def assert_accounts_follow_stock(self, *vouchers):
		for voucher in vouchers:
			expected = {}
			for d in get_rounded_gl_entries(frappe.get_doc(voucher.doctype, voucher.name).get_gl_entries()):
				expected[d.account] = flt(expected.get(d.account, 0) + d.debit - d.credit, 2)
			self.assertEqual(self.get_corrected_balances(voucher), {k: v for k, v in expected.items() if v}, voucher.name)


class TestStockAccountingAdjustment(StockAccountingTestCase):
	def test_reconciliation_changes_cost_of_open_invoices(self):
		(sales_invoice,) = self.deliver(self.day1)
		self.assert_billed_cost(sales_invoice, 100)

		reconciliation = self.reconcile(150)
		self.assert_billed_cost(sales_invoice, 150)
		self.assertEqual(self.get_balance(self.delivery_note, self.unbilled_account), 600)

		reconciliation.cancel()
		self.assert_billed_cost(sales_invoice, 100)
		self.assertEqual(self.get_balance(self.delivery_note, self.unbilled_account), 400)

	def test_refused_without_the_role(self):
		closed_invoice, open_invoice = self.deliver(self.day1, self.day3)

		period = self.close_period(self.day1)
		message = self.assert_refused(ClosedAccountingPeriod, self.reconcile, 150)
		self.assertIn(closed_invoice.name, message)
		self.assertNotIn(open_invoice.name, message)

		self.reopen_period(period)
		self.freeze_accounts(self.day1)
		self.assert_refused(AccountsFrozen, self.reconcile, 150)

		for sales_invoice in (closed_invoice, open_invoice):
			self.assert_billed_cost(sales_invoice, 100)

	def get_adjustment_args(self):
		return frappe._dict({"posting_date": self.day2})

	def get_comments(self, doc):
		return frappe.get_all("Comment", filters={
			"reference_doctype": doc.doctype,
			"reference_name": doc.name,
			"content": ["like", "%tock accounting adjust%"],
		}, pluck="content")

	def test_closed_invoice_is_adjusted_by_a_journal_entry(self):
		self.allow_adjustments()
		closed_invoice, open_invoice = self.deliver(self.day1, self.day3)
		self.close_period(self.day1)

		reconciliation = self.reconcile(150)

		self.assert_billed_cost(closed_invoice, 100)
		self.assert_billed_cost(open_invoice, 150)
		self.assertFalse(self.get_adjustments(open_invoice))

		(adjustment,) = self.assert_adjustments(closed_invoice, [50])
		self.assertEqual(adjustment.voucher_type, "Stock Accounting Adjustment")
		self.assertEqual(str(adjustment.posting_date), self.day2)
		self.assertEqual(adjustment.stock_adjustment_source_type, "Stock Reconciliation")
		self.assertEqual(adjustment.stock_adjustment_source, reconciliation.name)
		connections = get_open_count("Stock Reconciliation", reconciliation.name)["count"]["external_links_found"]
		self.assertEqual([(d["doctype"], d["count"]) for d in connections], [("Journal Entry", 1)])
		self.assertTrue(adjustment.is_system_generated)

		balance = sum(self.get_balance(d, self.unbilled_account)
			for d in (self.delivery_note, closed_invoice, open_invoice, adjustment))
		self.assertEqual(balance, 300)

	def test_adjustment_takes_header_fields_from_the_invoice(self):
		for fieldname in ("branch", "cost_center"):
			make_property_setter("Journal Entry", fieldname, "reqd", 1, "Check", validate_fields_for_doctype=False)
		self.addCleanup(frappe.clear_cache, doctype="Journal Entry")
		branch = frappe.get_doc({"doctype": "Branch", "branch": "_Test Cost Adjustment Branch"}).insert().name

		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		sales_invoice.db_set({"branch": branch, "cost_center": "_Test Cost Center - _TC"})
		self.close_period(self.day1)
		self.reconcile(150)
		(adjustment,) = self.assert_adjustments(sales_invoice, [50])
		self.assertEqual((adjustment.branch, adjustment.cost_center), (branch, "_Test Cost Center - _TC"))

	def test_frozen_invoice_is_adjusted_by_a_journal_entry(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.freeze_accounts(self.day1)
		self.reconcile(150)
		self.assert_billed_cost(sales_invoice, 100)
		self.assert_adjustments(sales_invoice, [50])

	def test_closed_invoices_share_one_journal_entry(self):
		self.allow_adjustments()
		sales_invoices = self.deliver(self.day1, self.day1)
		for sales_invoice, cost_center in zip(sales_invoices, ("_Test Cost Center - _TC", "_Test Cost Center 2 - _TC"), strict=True):
			sales_invoice.db_set("cost_center", cost_center)
		self.close_period(self.day1)

		reconciliation = self.reconcile(150, do_not_submit=True)
		reconciliation.cost_center = "_Test Write Off Cost Center - _TC"
		reconciliation.submit()

		(adjustment,) = self.assert_adjustments(sales_invoices[0], [50])
		self.assertEqual([d.name for d in self.assert_adjustments(sales_invoices[1], [50])], [adjustment.name])
		self.assertEqual(self.get_balance(adjustment, self.expense_account), 100)

		# the invoices have different ones
		self.assertEqual(adjustment.cost_center, reconciliation.cost_center)

		reconciliation.cancel()
		first, second = self.get_adjustments(sales_invoices[0])
		self.assertEqual(first.name, adjustment.name)
		self.assertEqual(self.get_balance(second, self.expense_account), -100)

	def test_later_change_only_posts_what_is_missing(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.close_period(self.day1)
		self.reconcile(150)
		self.reconcile(160, "11:00:00")
		self.assert_adjustments(sales_invoice, [50, 10])

	def test_difference_from_before_the_reconciliation_is_posted_too(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)

		self.close_period(self.day1)
		self.reconcile(150)
		self.assert_billed_cost(sales_invoice, 90)
		self.assert_adjustments(sales_invoice, [60])

	def test_cancelling_the_reconciliation_adjusts_back(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.close_period(self.day1)
		reconciliation = self.reconcile(150)
		(adjustment,) = self.get_adjustments(sales_invoice)

		reconciliation.cancel()

		self.assert_billed_cost(sales_invoice, 100)
		adjustments = self.assert_adjustments(sales_invoice, [50, -50])
		self.assertIn(adjustment.name, [d.name for d in adjustments])
		for d in adjustments:
			self.assertEqual(str(d.posting_date), self.day2)

	def test_cancelling_the_reconciliation_after_another_change(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.close_period(self.day1)
		reconciliation = self.reconcile(150)

		# the reconciliation hides it from the delivery until it's cancelled: 20 at 200
		self.receive(10, 300, self.day1, "11:00:00")
		self.assert_adjustments(sales_invoice, [50])

		reconciliation.cancel()
		self.assert_adjustments(sales_invoice, [50, 50])

	def test_cancelling_the_reconciliation_after_the_period_was_opened_again(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		period = self.close_period(self.day1)
		reconciliation = self.reconcile(150)
		self.reopen_period(period)

		reconciliation.cancel()
		self.assert_billed_cost(sales_invoice, 100)
		self.assert_adjustments(sales_invoice, [50, -50])

	def test_two_reconciliations_cancelled_in_either_order(self):
		self.allow_adjustments()
		for first_to_cancel in (0, 1):
			frappe.db.savepoint("two_reconciliations")
			(sales_invoice,) = self.deliver(self.day1)
			self.close_period(self.day1)
			reconciliations = [self.reconcile(150), self.reconcile(170, "11:00:00")]
			self.assert_adjustments(sales_invoice, [50, 20])

			reconciliations[first_to_cancel].cancel()
			self.assert_adjustments(sales_invoice, [[50, 20], [50, 20, -20]][first_to_cancel])

			reconciliations[1 - first_to_cancel].cancel()
			adjustments = self.get_adjustments(sales_invoice)
			self.assertEqual(sum(self.get_balance(d, self.expense_account) for d in adjustments), 0)
			self.assert_billed_cost(sales_invoice, 100)
			rollback_to_savepoint("two_reconciliations")
			self.clear_closed_period_cache()

	def test_open_invoice_is_reposted_without_what_was_adjusted(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		period = self.close_period(self.day1)
		self.reconcile(150)
		self.reopen_period(period)

		# 20 at 200
		receipt = self.receive(10, 250, self.day2, "11:00:00")
		self.assert_billed_cost(sales_invoice, 150)
		self.assert_adjustments(sales_invoice, [50])

		sales_invoice.reload()
		delete_voucher_gl_entries(sales_invoice.doctype, sales_invoice.name)
		sales_invoice.make_gl_entries(repost_future_gle=False, from_repost=True)
		self.assert_billed_cost(sales_invoice, 150)

		receipt.cancel()
		self.assert_billed_cost(sales_invoice, 100)
		self.assert_adjustments(sales_invoice, [50])

	def test_adjusted_invoice_gets_comments(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.close_period(self.day1)
		self.reconcile(150)
		(adjustment,) = self.assert_adjustments(sales_invoice, [50])

		(comment,) = self.get_comments(sales_invoice)
		self.assertIn(adjustment.name, comment)
		adjustment.cancel()
		self.assertEqual(len(self.get_comments(sales_invoice)), 2)

	def test_reconciliation_gets_a_comment_with_its_adjustment(self):
		self.allow_adjustments()
		for posting_dates in ([self.day1], [self.day1, self.day1]):
			with self.subTest(no_of_invoices=len(posting_dates)):
				frappe.db.savepoint("comment_on_reconciliation")
				sales_invoices = self.deliver(*posting_dates)
				self.close_period(self.day1)

				reconciliation = self.reconcile(150)
				(comment,) = self.get_comments(reconciliation)
				(adjustment,) = self.get_adjustments(sales_invoices[0])
				self.assertIn(adjustment.name, comment)
				self.assertIn(sales_invoices[0].name if len(sales_invoices) == 1 else "for 2 vouchers", comment)

				reconciliation.cancel()
				self.assertEqual(len(self.get_comments(reconciliation)), 2)

				rollback_to_savepoint("comment_on_reconciliation")
				self.clear_closed_period_cache()

	def test_adjusted_invoice_can_not_be_cancelled(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		period = self.close_period(self.day1)
		reconciliation = self.reconcile(150)
		reconciliation.cancel()
		self.reopen_period(period)
		adjustments = self.assert_adjustments(sales_invoice, [50, -50])

		sales_invoice.reload()
		message = self.assert_refused(frappe.LinkExistsError, sales_invoice.cancel)
		for d in adjustments:
			self.assertIn(d.name, message)

		for d in adjustments:
			d.cancel()
		sales_invoice.reload()
		sales_invoice.cancel()
		self.assertFalse(frappe.get_all("GL Entry", filters={
			"voucher_no": ["in", [sales_invoice.name, *(d.name for d in adjustments)]],
		}))

	def test_journal_entry_shared_by_several_invoices(self):
		self.allow_adjustments()
		invoice1, invoice2 = self.deliver(self.day1, self.day1)
		self.change_gl_entry(invoice2, self.expense_account, debit=90)
		self.change_gl_entry(invoice2, self.unbilled_account, credit=90)

		# 10 posted for the first and 30 for the second
		journal_entry = frappe.new_doc("Journal Entry")
		journal_entry.update({"voucher_type": "Stock Accounting Adjustment", "posting_date": self.day2, "company": COMPANY})
		for sales_invoice, amount in ((invoice1, 10), (invoice2, 30)):
			for account, fieldname in ((self.expense_account, "debit"), (self.unbilled_account, "credit")):
				journal_entry.append("accounts", {
					"account": account,
					"cost_center": sales_invoice.items[0].cost_center,
					f"{fieldname}_in_account_currency": amount,
					"adjusted_stock_voucher_type": "Sales Invoice",
					"adjusted_stock_voucher": sales_invoice.name,
				})
		journal_entry.flags.stock_accounting_adjustment = True
		journal_entry.insert()
		journal_entry.submit()

		period = self.close_period(self.day1)
		self.reconcile(150)
		for sales_invoice, amount in ((invoice1, 40), (invoice2, 30)):
			(shared, adjustment) = self.get_adjustments(sales_invoice)
			self.assertEqual(shared.name, journal_entry.name)
			self.assertEqual(self.get_adjusted_amount(adjustment, sales_invoice, self.expense_account), amount)

		self.reopen_period(period)
		for sales_invoice in (invoice1, invoice2):
			sales_invoice.reload()
			self.assertIn(journal_entry.name, self.assert_refused(frappe.LinkExistsError, sales_invoice.cancel))

	def test_user_is_warned_when_a_shared_journal_entry_is_cancelled(self):
		self.allow_adjustments()
		for no_of_invoices in (1, 2):
			with self.subTest(no_of_invoices=no_of_invoices):
				frappe.db.savepoint("shared_journal_entry")
				sales_invoices = self.deliver(*[self.day1] * no_of_invoices)
				self.close_period(self.day1)
				self.reconcile(150)
				(adjustment,) = self.get_adjustments(sales_invoices[0])

				frappe.clear_messages()
				adjustment.cancel()
				messages = [strip_html(d["message"]) for d in frappe.get_message_log()]
				self.assertEqual(any("stock accounting of 2 vouchers" in d for d in messages), no_of_invoices > 1)

				rollback_to_savepoint("shared_journal_entry")
				self.clear_closed_period_cache()

	def test_refused_when_the_reconciliation_date_is_closed_for_journal_entries(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.close_period(self.day1)
		self.close_period(self.day2, "Journal Entry")
		message = self.assert_refused(ClosedAccountingPeriod, self.reconcile, 150)
		self.assertIn(sales_invoice.name, message)

	def test_refused_when_another_voucher_is_blocked(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.close_period(self.day1)
		self.close_period(self.day3, "Delivery Note")
		message = self.assert_refused(ClosedAccountingPeriod, self.reconcile, 150)
		self.assertIn(self.delivery_note.name, message)
		self.assertFalse(self.get_adjustments(sales_invoice))

	def test_nothing_is_adjusted_when_another_voucher_is_blocked(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		self.change_gl_entry(self.delivery_note, self.unbilled_account, debit=390)
		self.close_period(self.day1)
		self.close_period(self.day3, "Delivery Note")

		vouchers = [("Sales Invoice", sales_invoice.name), ("Delivery Note", self.delivery_note.name)]
		message = self.assert_refused(ClosedAccountingPeriod, update_gl_entries_for_stock_voucher, vouchers,
			adjustment_args=self.get_adjustment_args())
		self.assertIn(self.delivery_note.name, message)
		self.assertNotIn(sales_invoice.name, message)
		self.assertFalse(self.get_adjustments(sales_invoice))

		update_gl_entries_for_stock_voucher(vouchers[:1], adjustment_args=self.get_adjustment_args())
		self.assert_adjustments(sales_invoice, [10])

	def add_difference(self, voucher, contra_account, amount=10):
		for account, debit in ((self.stock_account, amount), (contra_account, -amount)):
			gl_entry = frappe.copy_doc(frappe.get_last_doc("GL Entry", {"account": self.stock_account}))
			gl_entry.update({
				"voucher_type": voucher.doctype,
				"voucher_no": voucher.name,
				"posting_date": voucher.posting_date,
				"account": account,
				"cost_center": frappe.db.get_value("GL Entry", {"voucher_no": voucher.name, "account": account}, "cost_center")
					or "_Test Cost Center - _TC",
				"debit": max(debit, 0),
				"debit_in_account_currency": max(debit, 0),
				"credit": max(-debit, 0),
				"credit_in_account_currency": max(-debit, 0),
			})
			gl_entry.db_insert()

	def make_stock_vouchers(self):
		"""Each with its contra account"""
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		uom = frappe.db.get_value("Item", self.item_code, "stock_uom")
		args = {"item_code": self.item_code, "warehouse": WAREHOUSE, "qty": 1, "rate": 100, "posting_date": self.day1,
			"uom": uom, "stock_uom": uom}

		self.receive(20, 100, self.day1, "00:01:00")
		yield self.receive(1, 100, self.day1), None
		yield make_purchase_receipt(**args), None
		yield create_delivery_note(**args), self.unbilled_account
		# has no GL Entries of its own
		yield self.make_packing_slip(), self.unbilled_account

		purchase_invoice = make_purchase_invoice(**args, update_stock=1, do_not_save=True)
		self.submit_on_day1(purchase_invoice)
		yield purchase_invoice, purchase_invoice.get_company_default("stock_adjustment_account")

		sales_invoice = create_sales_invoice(**args, update_stock=1, do_not_save=True)
		self.submit_on_day1(sales_invoice)
		yield sales_invoice, sales_invoice.items[0].expense_account

		yield create_stock_reconciliation(item_code=self.item_code, warehouse=WAREHOUSE, qty=30, rate=120,
			posting_date=self.day1, posting_time="23:00:00"), None

	def make_packing_slip(self):
		package_type = frappe.get_doc({
			"doctype": "Package Type",
			"package_type_name": "_Test Stock Accounting Adjustment Box",
			"package_uom": "Nos",
		}).insert().name
		packing_slip = create_packing_slip(items=[{"item_code": self.item_code, "qty": 1, "source_warehouse": WAREHOUSE}],
			package_type=package_type, do_not_save=True)
		self.submit_on_day1(packing_slip)
		return packing_slip

	def get_total_balance(self, voucher, account):
		return flt(self.get_balance(voucher, account)
			+ sum(self.get_balance(d, account) for d in self.get_adjustments(voucher)), 2)

	def test_each_voucher_type_is_adjusted_by_a_user(self):
		self.allow_adjustments()
		tested = []
		for voucher, contra_account in self.make_stock_vouchers():
			with self.subTest(voucher_type=voucher.doctype):
				contra_account = contra_account or frappe.db.get_value("GL Entry", {
					"voucher_no": voucher.name,
					"account": ["!=", self.stock_account],
				}, "account")
				accounts = (self.stock_account, contra_account)
				expected = [self.get_balance(voucher, account) for account in accounts]
				self.add_difference(voucher, contra_account)
				period = self.close_period(self.day1, voucher.doctype)

				key = (voucher.doctype, voucher.name)
				self.assert_refused(ClosedAccountingPeriod, correct_vouchers, [key])
				correct_vouchers([key], posting_date=self.day3)
				(adjustment,) = self.get_adjustments(voucher)
				self.assertEqual([self.get_balance(adjustment, account) for account in accounts], [-10, 10])
				self.assertEqual(str(adjustment.posting_date), self.day3)

				# nothing left to post
				correct_vouchers([key], posting_date=self.day3)
				self.assertEqual(len(self.get_adjustments(voucher)), 1)

				# not counted twice
				self.reopen_period(period)
				correct_vouchers([key])
				self.assertEqual([self.get_total_balance(voucher, account) for account in accounts], expected)

				voucher = frappe.get_doc(*key)
				voucher.run_method("onload")
				self.assertEqual(voucher.get_onload("stock_accounting_adjustments"), [adjustment.name])

				delete_voucher_gl_entries(*key)
				voucher.make_gl_entries(repost_future_gle=False, from_repost=True)
				self.assertEqual([self.get_total_balance(voucher, account) for account in accounts], expected)

				self.assertIn(adjustment.name, self.assert_refused(frappe.LinkExistsError, frappe.get_doc(*key).cancel))
				tested.append(voucher.doctype)

		self.assertEqual(sorted(tested), sorted(ADJUSTABLE_STOCK_VOUCHER_TYPES))

	def test_adjustment_keeps_rows_without_the_project_of_the_voucher(self):
		self.allow_adjustments()
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		receipt = self.receive(1, 100, self.day1, "11:00:00")
		contra_account = receipt.items[0].expense_account
		project = frappe.get_doc({"doctype": "Project", "project_name": "_Test Cost Adjustment", "company": COMPANY}).insert().name
		receipt.db_set("project", project)
		self.add_difference(receipt, contra_account)
		self.close_period(self.day1, "Stock Entry")

		for _i in range(2):
			correct_vouchers([(receipt.doctype, receipt.name)], posting_date=self.day3)
		(adjustment,) = self.get_adjustments(receipt)
		projects = frappe.get_all("GL Entry", filters={"voucher_no": adjustment.name, "account": contra_account}, pluck="project")
		expected_projects = {d.get("project") for d in frappe.get_doc(receipt.doctype, receipt.name).get_gl_entries()
			if d.account == contra_account}
		self.assertEqual(set(projects), expected_projects)

	def test_cost_without_a_cost_center_is_adjusted_once(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=110)
		gl_entry = frappe.copy_doc(frappe.get_doc("GL Entry", {
			"voucher_no": sales_invoice.name,
			"account": self.expense_account,
		}))
		gl_entry.update({"debit": 20, "debit_in_account_currency": 20, "cost_center": ""})
		gl_entry.db_insert()
		self.close_period(self.day1)

		for _i in range(2):
			correct_vouchers([("Sales Invoice", sales_invoice.name)], posting_date=self.day3)
		(adjustment,) = self.get_adjustments(sales_invoice)
		self.assertEqual(self.get_cost_by_cost_center(adjustment), {sales_invoice.items[0].cost_center: 10, "": -20})

	def test_header_only_takes_what_the_vouchers_share(self):
		projects = [frappe.get_doc({"doctype": "Project", "project_name": f"_Test Adjustment {i}", "company": COMPANY}).insert().name
			for i in range(3)]
		self.allow_adjustments()
		sales_invoices = self.deliver(self.day1, self.day1)
		for sales_invoice, project in zip(sales_invoices, projects, strict=False):
			sales_invoice.db_set("project", project)
			self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
			self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		self.close_period(self.day1)

		frappe.defaults.set_user_default("project", projects[2])
		self.addCleanup(frappe.clear_cache)
		frappe.local.new_doc_templates.clear()
		self.assertEqual(frappe.new_doc("Journal Entry").project, projects[2])

		correct_vouchers([("Sales Invoice", d.name) for d in sales_invoices], posting_date=self.day3, one_journal_entry=True)
		(adjustment,) = self.get_adjustments(sales_invoices[0])
		self.assertFalse(adjustment.project)

	def test_one_journal_entry_for_the_vouchers_a_user_selects(self):
		self.allow_adjustments()
		closed_invoice, open_invoice = self.deliver(self.day1, self.day3)
		for sales_invoice in (closed_invoice, open_invoice):
			self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
			self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		receipt = self.receive(1, 100, self.day1, "11:00:00")
		self.add_difference(receipt, receipt.items[0].expense_account)
		self.close_period(self.day1, "Sales Invoice", "Stock Entry")

		vouchers = [(d.doctype, d.name) for d in (closed_invoice, open_invoice, receipt)]
		correct_vouchers(vouchers, posting_date=self.day3, one_journal_entry=True)

		(adjustment,) = self.assert_adjustments(closed_invoice, [10])
		self.assertEqual([d.name for d in self.get_adjustments(receipt)], [adjustment.name])
		self.assertEqual(self.get_balance(adjustment, self.stock_account), -10)
		self.assertEqual({d.adjusted_stock_voucher for d in adjustment.accounts}, {closed_invoice.name, receipt.name})
		gl_entries = frappe.get_all("GL Entry", filters={"voucher_no": adjustment.name},
			fields=["reference_no", "reference_date"])
		self.assertEqual({(d.reference_no, str(d.reference_date)) for d in gl_entries},
			{(closed_invoice.name, self.day1), (receipt.name, self.day1)})

		self.assertFalse(self.get_adjustments(open_invoice))
		self.assert_billed_cost(open_invoice, 100)

	def test_user_enters_the_mandatory_dimensions_of_one_journal_entry(self):
		for fieldname in ("branch", "cost_center"):
			make_property_setter("Journal Entry", fieldname, "reqd", 1, "Check", validate_fields_for_doctype=False)
		self.addCleanup(frappe.clear_cache, doctype="Journal Entry")
		branches = [frappe.get_doc({"doctype": "Branch", "branch": f"_Test Adjustment Branch {i}"}).insert().name for i in (1, 2)]

		self.allow_adjustments()
		sales_invoices = self.deliver(self.day1, self.day1)
		for sales_invoice in sales_invoices:
			self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
			self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		self.close_period(self.day1)
		vouchers = [("Sales Invoice", d.name) for d in sales_invoices]

		args = {"posting_date": self.day3, "one_journal_entry": 1}
		message = self.assert_refused(frappe.ValidationError, post_journal_entry_for_report, vouchers, **args)
		self.assertIn("Branch", message)

		sales_invoices[0].db_set("branch", branches[0])
		cost_center = "_Test Cost Center 2 - _TC"
		post_journal_entry_for_report(vouchers, header_dimensions={"branch": branches[1], "cost_center": cost_center}, **args)
		for sales_invoice in sales_invoices:
			(adjustment,) = self.assert_adjustments(sales_invoice, [10])
			self.assertEqual((adjustment.branch, adjustment.cost_center), (branches[1], cost_center))
			self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": adjustment.name, "cost_center": cost_center}))

	def test_voucher_adjusted_by_a_user_is_marked_as_modified(self):
		self.allow_adjustments()
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		receipt = self.receive(1, 100, self.day1, "11:00:00")
		receipt.reload()
		self.add_difference(receipt, receipt.items[0].expense_account)
		period = self.close_period(self.day1, "Stock Entry")
		correct_vouchers([(receipt.doctype, receipt.name)], posting_date=self.day3)
		self.reopen_period(period)
		self.assert_refused(frappe.TimestampMismatchError, receipt.cancel)

	def test_user_who_may_change_a_frozen_period_posts_a_journal_entry_too(self):
		self.allow_adjustments()
		adjusted_invoice, reposted_invoice = self.deliver(self.day1, self.day1)
		for sales_invoice in (adjusted_invoice, reposted_invoice):
			self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
			self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		self.freeze_accounts(self.day1)
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", "Accounts Manager")

		frappe.clear_messages()
		frappe.local.request_cache.clear()
		vouchers = [("Sales Invoice", adjusted_invoice.name)]
		self.assert_refused(AccountsFrozen, correct_vouchers, vouchers, posting_date=self.day1)
		correct_vouchers(vouchers, posting_date=self.day3)
		self.assert_billed_cost(adjusted_invoice, 90)
		self.assert_adjustments(adjusted_invoice, [10])
		self.assertNotIn("Frozen Period", [d.get("title") for d in frappe.get_message_log()])

		correct_vouchers([("Sales Invoice", reposted_invoice.name)])
		self.assert_billed_cost(reposted_invoice, 100)
		self.assertIn("Frozen Period", [d.get("title") for d in frappe.get_message_log()])

	def test_only_submitted_vouchers_are_corrected(self):
		reconciliation = self.reconcile(150, do_not_submit=True)
		self.assert_refused(frappe.ValidationError, correct_vouchers, [(reconciliation.doctype, reconciliation.name)])

	def test_difference_that_does_not_balance_is_refused(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		self.close_period(self.day1)
		message = self.assert_refused(ClosedAccountingPeriod, self.reconcile, 150)
		self.assertIn(sales_invoice.name, message)

	def test_invoice_that_updates_stock_is_still_refused(self):
		self.allow_adjustments()
		sales_invoice = create_sales_invoice(item_code=self.item_code, warehouse=WAREHOUSE, qty=1, rate=150, update_stock=1,
			posting_date=self.day3, do_not_save=True)
		sales_invoice.set_posting_time = 1
		sales_invoice.insert()
		sales_invoice.submit()
		self.close_period(self.day3)
		self.assert_refused(ClosedAccountingPeriod, self.reconcile, 150)

		row = sales_invoice.items[0]
		self.change_gl_entry(sales_invoice, row.expense_account, debit=90)
		message = self.assert_refused(ClosedAccountingPeriod, update_gl_entries_for_stock_voucher,
			[("Sales Invoice", sales_invoice.name)], adjustment_args=self.get_adjustment_args())
		self.assertIn(sales_invoice.name, message)

	def test_other_stock_transactions_are_still_refused(self):
		self.allow_adjustments()
		self.deliver(self.day1)
		self.close_period(self.day1)
		self.assert_refused(ClosedAccountingPeriod, self.receive, 10, 200, self.day2)

	def test_stock_user_posts_adjustments_without_access_to_journal_entries(self):
		user = "test_stock_accounting_adjustment@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc({"doctype": "User", "email": user, "first_name": "Stock", "send_welcome_email": 0}).insert()
		frappe.get_doc("User", user).add_roles("Stock Manager")
		self.addCleanup(frappe.set_user, "Administrator")
		(sales_invoice,) = self.deliver(self.day1)
		self.close_period(self.day1)
		reconciliation = self.reconcile(150, do_not_submit=True)

		self.allow_adjustments("Accounts Manager")
		frappe.set_user(user)
		self.assertFalse(frappe.has_permission("Journal Entry", "create"))
		self.assert_refused(ClosedAccountingPeriod, frappe.get_doc("Stock Reconciliation", reconciliation.name).submit)

		self.allow_adjustments("Stock Manager")
		reconciliation = frappe.get_doc("Stock Reconciliation", reconciliation.name)
		reconciliation.submit()
		self.assert_adjustments(sales_invoice, [50])
		reconciliation.cancel()
		self.assert_adjustments(sales_invoice, [50, -50])

	def test_adjustment_can_not_be_entered_by_hand(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.close_period(self.day1)
		self.reconcile(150)
		(adjustment,) = self.get_adjustments(sales_invoice)
		self.assertRaises(frappe.ValidationError, frappe.copy_doc(adjustment).insert)

	def test_only_the_role_posts_journal_entries_to_stock_accounts(self):
		stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		self.change_gl_entry(self.receive(1, 100, self.day2), stock_account, debit=50)

		def post(voucher_type="Journal Entry"):
			journal_entry = make_journal_entry(stock_account, self.unbilled_account, 5, save=False)
			journal_entry.voucher_type = voucher_type
			journal_entry.insert()
			journal_entry.submit()

		make_restricted_user(self, ["Accounts User"])
		post()

		self.allow_adjustments("Accounts Manager")
		message = self.assert_refused(StockAccountInvalidTransaction, post)
		self.assertIn("Stock and Account Value Comparison", message)
		self.assert_refused(StockAccountInvalidTransaction, post, "Opening Entry")

		self.allow_adjustments("Accounts User")
		post()

	def test_cost_centers_and_rounding(self):
		self.allow_adjustments()
		self.deliver(self.day3)
		sales_invoice = make_sales_invoice(self.delivery_note.name)
		sales_invoice.update({"set_posting_time": 1, "posting_date": self.day1, "posting_time": "12:00:00"})
		row = sales_invoice.items[0]
		row.qty = 1
		for cost_center in ("_Test Cost Center - _TC", "_Test Cost Center 2 - _TC"):
			sales_invoice.append("items", {**frappe.copy_doc(row).as_dict(), "cost_center": cost_center})
		sales_invoice.insert()
		sales_invoice.submit()

		self.close_period(self.day1)
		self.reconcile(100.3375)
		self.reconcile(133.3375, "11:00:00")
		self.assertEqual(len(self.get_adjustments(sales_invoice)), 2)
		for adjustment in self.get_adjustments(sales_invoice):
			self.assertEqual(adjustment.total_debit, adjustment.total_credit)

		cost = self.get_balance(sales_invoice, self.expense_account) + sum(
			self.get_balance(d, self.expense_account) for d in self.get_adjustments(sales_invoice))
		self.assertAlmostEqual(cost, 3 * 133.3375, delta=0.02)

		# nothing left to post
		count = len(self.get_adjustments(sales_invoice))
		update_gl_entries_for_stock_voucher([("Sales Invoice", sales_invoice.name)],
			adjustment_args=frappe._dict({"posting_date": self.day2}))
		self.assertEqual(len(self.get_adjustments(sales_invoice)), count)

	def get_cost_by_cost_center(self, voucher):
		entries = frappe.get_all("GL Entry", filters={"voucher_no": voucher.name, "account": self.expense_account},
			fields=["cost_center", "debit", "credit"])
		costs = {}
		for d in entries:
			costs[d.cost_center] = flt(costs.get(d.cost_center, 0) + d.debit - d.credit, 2)
		return costs

	def test_cost_centers_that_had_or_get_no_cost(self):
		other_item = make_item("_Test Stock Accounting Adjustment Item 2", {
			"is_stock_item": 1,
			"valuation_method": "Moving Average",
		}).name
		cost_centers = ("_Test Cost Center - _TC", "_Test Cost Center 2 - _TC")

		for free_items, rate in (([other_item], 140), ([self.item_code, other_item], 140), ([other_item], 0)):
			frappe.db.savepoint("no_cost_before")
			for item_code in (self.item_code, other_item):
				create_stock_reconciliation(item_code=item_code, warehouse=WAREHOUSE, qty=11,
					rate=0 if item_code in free_items else 100, posting_date=self.day1, posting_time="11:00:00",
					allow_zero_valuation_rate=1)

			delivery_note = create_delivery_note(item_code=self.item_code, qty=1, rate=150, posting_date=self.day3,
				posting_time="10:00:00", do_not_save=True)
			delivery_note.append("items", {**delivery_note.items[0].as_dict(), "name": None, "item_code": other_item})
			for d, cost_center in zip(delivery_note.items, cost_centers, strict=True):
				d.update({"cost_center": cost_center, "allow_zero_valuation_rate": 1})
			delivery_note.insert()
			delivery_note.submit()
			sales_invoice = make_sales_invoice(delivery_note.name)
			sales_invoice.update({"set_posting_time": 1, "posting_date": self.day1, "posting_time": "12:00:00"})
			sales_invoice.insert()
			sales_invoice.submit()
			self.expense_account = sales_invoice.items[0].expense_account

			self.allow_adjustments()
			self.close_period(self.day1)
			reconciliation = frappe.copy_doc(self.reconcile(140, do_not_submit=True))
			reconciliation.items[0].update({"valuation_rate": rate, "allow_zero_valuation_rate": 1})
			reconciliation.append("items", {**reconciliation.items[0].as_dict(), "name": None, "item_code": other_item,
				"valuation_rate": 30})
			reconciliation.insert()
			reconciliation.submit()

			(adjustment,) = self.get_adjustments(sales_invoice)
			own_cost = 0 if self.item_code in free_items else 100
			self.assertEqual(self.get_cost_by_cost_center(adjustment),
				{cost_centers[0]: rate - own_cost, cost_centers[1]: 30})

			reconciliation.cancel()
			total = {}
			for d in self.get_adjustments(sales_invoice):
				for cost_center, cost in self.get_cost_by_cost_center(d).items():
					total[cost_center] = total.get(cost_center, 0) + cost
			self.assertEqual(total, dict.fromkeys(cost_centers, 0))
			rollback_to_savepoint("no_cost_before")
			self.clear_closed_period_cache()

	def test_cent_moved_to_balance_an_adjustment_does_not_block_others(self):
		other_item = make_item("_Test Stock Accounting Adjustment Item 2", {
			"is_stock_item": 1,
			"valuation_method": "Moving Average",
		}).name
		make_stock_entry(item_code=other_item, target=WAREHOUSE, qty=10, basic_rate=30, posting_date=self.day1,
			posting_time="09:00:00")
		delivery_note = create_delivery_note(item_code=self.item_code, qty=2, rate=150, posting_date=self.day3,
			posting_time="10:00:00", do_not_save=True)
		delivery_note.append("items", {**delivery_note.items[0].as_dict(), "name": None, "item_code": other_item})
		delivery_note.insert()
		delivery_note.submit()

		sales_invoice = make_sales_invoice(delivery_note.name)
		sales_invoice.update({"set_posting_time": 1, "posting_date": self.day1, "posting_time": "12:00:00"})
		(row,) = (d for d in sales_invoice.items if d.item_code == self.item_code)
		row.qty = 1
		sales_invoice.items = [row]
		sales_invoice.append("items", {**frappe.copy_doc(row).as_dict(), "cost_center": "_Test Cost Center 2 - _TC"})
		sales_invoice.insert()
		sales_invoice.submit()

		self.allow_adjustments()
		self.close_period(self.day1)
		self.reconcile(33.335)
		(adjustment,) = self.get_adjustments(sales_invoice)
		self.assertEqual(adjustment.total_debit, 133.32)

		make_stock_entry(item_code=other_item, target=WAREHOUSE, qty=5, basic_rate=90, posting_date=self.day2,
			posting_time="12:00:00")
		self.assertEqual(len(self.get_adjustments(sales_invoice)), 1)

	def test_cost_without_a_project_is_not_adjusted_in_the_invoice_project(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		project = frappe.get_doc({
			"doctype": "Project",
			"project_name": "_Test Stock Accounting Adjustment",
			"company": COMPANY,
		}).insert().name
		sales_invoice.db_set("project", project)
		self.close_period(self.day1)

		reconciliation = frappe.copy_doc(self.reconcile(1, do_not_submit=True))
		reconciliation.items[0].update({"valuation_rate": 0, "allow_zero_valuation_rate": 1})
		reconciliation.insert()
		reconciliation.submit()
		update_gl_entries_for_stock_voucher([("Sales Invoice", sales_invoice.name)],
			adjustment_args=frappe._dict({"posting_date": self.day2}))

		(adjustment,) = self.assert_adjustments(sales_invoice, [-100])
		self.assertEqual(adjustment.project, project)
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": adjustment.name, "project": project}))

	def test_cost_moved_between_projects_only_is_not_adjusted(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		project = frappe.get_doc({
			"doctype": "Project",
			"project_name": "_Test Stock Accounting Adjustment",
			"company": COMPANY,
		}).insert().name
		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		gl_entry = frappe.copy_doc(frappe.get_last_doc("GL Entry", {
			"voucher_no": sales_invoice.name,
			"account": self.expense_account,
		}))
		gl_entry.update({"project": project, "debit": 10, "debit_in_account_currency": 10})
		gl_entry.db_insert()
		self.assert_billed_cost(sales_invoice, 100)
		self.close_period(self.day1)

		update_gl_entries_for_stock_voucher([("Sales Invoice", sales_invoice.name)],
			adjustment_args=self.get_adjustment_args())
		self.assertFalse(self.get_adjustments(sales_invoice))

	def test_cost_center_changed_after_posting(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		cost_center = sales_invoice.items[0].cost_center
		frappe.db.set_value("GL Entry", {"voucher_no": sales_invoice.name, "account": self.expense_account},
			"cost_center", "_Test Cost Center 2 - _TC")
		self.close_period(self.day1)

		self.reconcile(150)

		(adjustment,) = self.assert_adjustments(sales_invoice, [50])
		self.assertEqual(self.get_cost_by_cost_center(adjustment), {cost_center: 50})

	def test_only_stock_cost_is_adjusted(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		income_account = sales_invoice.items[0].income_account
		for account, debit, credit in (("Temporary Opening - _TC", 30, 0), (income_account, 0, 30)):
			gl_entry = frappe.copy_doc(frappe.get_doc("GL Entry", {
				"voucher_no": sales_invoice.name,
				"account": self.expense_account,
			}))
			gl_entry.update({
				"account": account,
				"debit": debit,
				"debit_in_account_currency": debit,
				"credit": credit,
				"credit_in_account_currency": credit,
			})
			gl_entry.db_insert()

		self.close_period(self.day1)
		self.reconcile(150)
		(adjustment,) = self.assert_adjustments(sales_invoice, [50])
		self.assertEqual({d.account for d in adjustment.accounts}, {self.expense_account, self.unbilled_account})

	def test_cost_on_the_round_off_account(self):
		self.allow_adjustments()
		self.deliver(self.day3)
		sales_invoice = make_sales_invoice(self.delivery_note.name)
		sales_invoice.update({"set_posting_time": 1, "posting_date": self.day1, "posting_time": "12:00:00"})
		self.expense_account = frappe.db.get_value("Company", COMPANY, "round_off_account")
		sales_invoice.items[0].update({"qty": 1, "expense_account": self.expense_account})
		sales_invoice.insert()
		sales_invoice.submit()
		self.assert_billed_cost(sales_invoice, 100)

		self.close_period(self.day1)
		self.reconcile(150)
		self.assert_adjustments(sales_invoice, [50])

	def test_adjustment_posted_by_another_transaction_is_counted(self):
		"""As if they were posted after this transaction started"""
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		period = self.close_period(self.day1)
		self.reconcile(150)
		voucher = ("Sales Invoice", sales_invoice.name)

		update_gl_entries_for_stock_voucher([voucher], adjustment_args=self.get_adjustment_args(), adjustments={})
		self.assert_adjustments(sales_invoice, [50])
		self.assert_billed_cost(sales_invoice, 100)

		self.reopen_period(period)
		update_gl_entries_for_stock_voucher([voucher], adjustments={})
		self.assert_adjustments(sales_invoice, [50])
		self.assert_billed_cost(sales_invoice, 100)

	def test_locks(self):
		self.allow_adjustments()
		self.deliver(self.day1, self.day3)
		self.close_period(self.day1)
		receipt = self.receive(1, 100, self.day3, "11:00:00")

		# doesn't wait for transactions that post adjustments
		with self.record_locks() as locks:
			receipt.cancel()
		self.assertNotIn("Singles", locks)
		self.assertLess(locks.index("Stock Ledger Entry"), locks.index("Journal Entry Account"))

		with self.record_locks() as locks:
			self.reconcile(150)
		self.assertIn("Journal Entry Account", locks)
		self.assertLess(locks.index("Singles"), locks.index("Journal Entry Account"))

	@contextmanager
	def record_locks(self):
		locks = []
		sql = frappe.db.sql

		def record(query, *args, **kwargs):
			query_text = str(query).strip().lower()
			if query_text.endswith(("for update", "lock in share mode")):
				locks.extend(d for d in ("Singles", "Journal Entry Account", "Stock Ledger Entry", "Delivery Note Item")
					if f"from `tab{d.lower()}`" in query_text)
			return sql(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", record):
			yield locks

	def get_own_gl_entries(self, vouchers):
		return frappe.get_all("GL Entry", filters={"voucher_no": ["in", [d.name for d in vouchers]]},
			fields=["name", "account", "debit", "credit"], order_by="name")

	@change_settings("Buying Settings", {"maintain_same_rate": 0})
	def test_revalued_receipt_and_later_vouchers_are_adjusted(self):
		for doctype in ("Landed Cost Voucher", "Purchase Invoice"):
			for block in (self.close_stock_vouchers, self.freeze_accounts):
				with self.subTest(doctype=doctype, block=block.__name__):
					frappe.db.savepoint("revalued_receipt")
					self.allow_adjustments()
					vouchers = self.receive_and_deliver_on_day1()
					own_gl_entries = self.get_own_gl_entries(vouchers)
					block(self.day1)

					transaction = self.make_transaction(doctype)
					transaction.submit()
					(adjustment,) = self.get_adjustments_of_transaction(transaction)
					self.assertEqual(str(adjustment.posting_date), self.day2)
					self.assertEqual(self.get_own_gl_entries(vouchers), own_gl_entries)
					self.assertEqual(self.get_balance(adjustment, self.stock_account), 40)
					self.assertEqual(self.get_balance(adjustment, self.unbilled_account), 20)
					self.assertEqual(self.get_balance(adjustment, self.expense_account), 40)
					self.assertEqual({d.adjusted_stock_voucher for d in adjustment.accounts}, {d.name for d in vouchers})
					self.assert_accounts_follow_stock(*vouchers)

					(comment,) = self.get_comments(transaction)
					self.assertIn("for 3 vouchers", comment)

					transaction.cancel()
					first, second = self.get_adjustments_of_transaction(transaction)
					self.assertEqual(first.name, adjustment.name)
					self.assertEqual(str(second.posting_date), self.day2)
					for account in (self.stock_account, self.unbilled_account, self.expense_account):
						self.assertEqual(self.get_balance(first, account), -self.get_balance(second, account))
					self.assertEqual(self.get_own_gl_entries(vouchers), own_gl_entries)
					self.assert_accounts_follow_stock(*vouchers)

					rollback_to_savepoint("revalued_receipt")
					self.clear_closed_period_cache()

	@change_settings("Buying Settings", {"maintain_same_rate": 0})
	def test_revalued_receipt_is_refused_without_the_role(self):
		self.allow_adjustments("")
		vouchers = self.receive_and_deliver_on_day1()
		self.close_stock_vouchers(self.day1)
		for doctype in ("Landed Cost Voucher", "Purchase Invoice"):
			with self.subTest(doctype=doctype):
				message = self.assert_refused(ClosedAccountingPeriod, self.make_transaction(doctype).submit)
				for voucher in vouchers:
					self.assertIn(voucher.name, message)

	@change_settings("Buying Settings", {"maintain_same_rate": 0})
	def test_date_of_the_transaction_has_to_be_open(self):
		self.allow_adjustments()
		self.receive_and_deliver_on_day1()
		self.close_period(self.day2, "Landed Cost Voucher", "Purchase Invoice")
		self.close_stock_vouchers(self.day1)
		for doctype in ("Landed Cost Voucher", "Purchase Invoice"):
			with self.subTest(doctype=doctype):
				# only its own date is the problem
				message = self.assert_refused(ClosedAccountingPeriod, self.make_transaction(doctype).submit)
				self.assertNotIn(self.receipt.name, message)

				transaction = self.make_transaction(doctype, posting_date=self.day3)
				transaction.submit()
				self.freeze_accounts(self.day3)
				message = self.assert_refused(AccountsFrozen, transaction.cancel)
				self.assertNotIn(self.receipt.name, message)
				self.freeze_accounts(None)
				transaction.reload()
				transaction.cancel()

	def test_date_closed_for_journal_entries(self):
		self.allow_adjustments()
		self.receive_and_deliver_on_day1()
		self.close_stock_vouchers(self.day1)
		self.close_period(self.day2, "Journal Entry")
		message = self.assert_refused(ClosedAccountingPeriod, self.make_transaction("Landed Cost Voucher").submit)
		self.assertIn(self.receipt.name, message)
		self.assertIn("if the Posting Date is changed", message)

	def test_only_vouchers_in_the_closed_period_are_adjusted(self):
		self.allow_adjustments()
		vouchers = self.receive_and_deliver_on_day1()
		delivery_note = create_delivery_note(item_code=self.item_code, qty=2, rate=150, posting_date=self.day3)
		self.close_stock_vouchers(self.day1)

		landed_cost_voucher = self.make_transaction("Landed Cost Voucher")
		landed_cost_voucher.submit()
		(adjustment,) = self.get_adjustments_of_transaction(landed_cost_voucher)
		self.assertEqual({d.adjusted_stock_voucher for d in adjustment.accounts}, {d.name for d in vouchers})
		self.assertEqual(self.get_balance(delivery_note, self.stock_account), -220)
		self.assert_accounts_follow_stock(*vouchers, delivery_note)

	def test_period_opened_again_before_cancelling(self):
		self.allow_adjustments()
		vouchers = self.receive_and_deliver_on_day1()
		own_gl_entries = self.get_own_gl_entries(vouchers)
		period = self.close_stock_vouchers(self.day1)
		landed_cost_voucher = self.make_transaction("Landed Cost Voucher")
		landed_cost_voucher.submit()

		self.reopen_period(period)
		landed_cost_voucher.cancel()
		self.assertEqual(len(self.get_adjustments_of_transaction(landed_cost_voucher)), 2)
		self.assertEqual(self.get_own_gl_entries(vouchers), own_gl_entries)
		self.assert_accounts_follow_stock(*vouchers)

		# amended with the same cost
		amended = frappe.copy_doc(landed_cost_voucher)
		amended.amended_from = landed_cost_voucher.name
		amended.submit()
		self.assertFalse(self.get_adjustments_of_transaction(amended))
		self.assert_accounts_follow_stock(*vouchers)

	def test_landed_costs_with_different_cost_centers(self):
		self.allow_adjustments()
		vouchers = self.receive_and_deliver_on_day1()
		cost_centers = ("_Test Cost Center - _TC", "_Test Cost Center 2 - _TC")
		landed_cost_vouchers = []
		for cost_center in cost_centers:
			landed_cost_voucher = self.make_transaction("Landed Cost Voucher")
			landed_cost_voucher.taxes[0].cost_center = cost_center
			landed_cost_voucher.submit()
			landed_cost_vouchers.append(landed_cost_voucher)
			# the first one is in the receipt's own entries
			if len(landed_cost_vouchers) == 1:
				self.close_stock_vouchers(self.day1)

		landed_cost_vouchers[0].cancel()
		self.assert_accounts_follow_stock(*vouchers)
		costs = {}
		for name in [self.receipt.name, *[d.name for d in self.get_adjustments(self.receipt)]]:
			for d in frappe.get_all("GL Entry", {"voucher_no": name, "account": FREIGHT}, ["cost_center", "debit", "credit"]):
				costs[d.cost_center] = costs.get(d.cost_center, 0) + d.debit - d.credit
		self.assertEqual(costs, dict(zip(cost_centers, (0, -100), strict=True)))

	def test_landed_cost_of_invoice_that_updates_stock(self):
		self.allow_adjustments()
		purchase_invoice = make_purchase_invoice(item_code=self.item_code, qty=10, rate=100, update_stock=1, do_not_save=True)
		self.submit_on_day1(purchase_invoice)
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		self.close_stock_vouchers(self.day1)

		landed_cost_voucher = self.make_transaction("Landed Cost Voucher", purchase_invoice)
		landed_cost_voucher.submit()
		self.assertEqual(self.get_total_balance(purchase_invoice, self.stock_account), 1100)
		self.assertEqual(self.get_total_balance(purchase_invoice, FREIGHT), -100)
		self.assert_refused(frappe.LinkExistsError, purchase_invoice.cancel)

		landed_cost_voucher.cancel()
		self.assertEqual(self.get_total_balance(purchase_invoice, self.stock_account), 1000)
		self.assertEqual(self.get_total_balance(purchase_invoice, FREIGHT), 0)

	def test_debit_note_of_invoice_that_updates_stock(self):
		self.allow_adjustments()
		purchase_invoice = make_purchase_invoice(item_code=self.item_code, qty=10, rate=100, update_stock=1, do_not_save=True)
		self.submit_on_day1(purchase_invoice)
		self.close_stock_vouchers(self.day1)

		debit_note = make_debit_note(purchase_invoice.name)
		debit_note.update({"update_stock": 0, "set_posting_time": 1, "posting_date": self.day2})
		debit_note.items[0].rate = 20
		debit_note.insert()
		debit_note.submit()

		(adjustment,) = self.get_adjustments_of_transaction(debit_note)
		self.assertEqual(str(adjustment.posting_date), self.day2)
		self.assertEqual({d.adjusted_stock_voucher for d in adjustment.accounts}, {purchase_invoice.name})
		self.assertEqual(self.get_balance(adjustment, "Stock Received But Not Billed - _TC"), 200)
		self.assert_accounts_follow_stock(purchase_invoice)

		debit_note.cancel()
		self.assertEqual(len(self.get_adjustments_of_transaction(debit_note)), 2)
		self.assert_accounts_follow_stock(purchase_invoice)

	def test_deferred_expense_is_not_adjusted(self):
		self.allow_adjustments()
		service_item = make_item("_Test Landed Cost Adjustment Service Item", {
			"is_stock_item": 0,
			"enable_deferred_expense": 1,
			"no_of_months_exp": 12,
		}).name
		deferred_account = frappe.get_doc({
			"doctype": "Account",
			"account_name": "_Test Cost Adjustment Deferred Expense",
			"parent_account": "Current Assets - _TC",
			"company": COMPANY,
		}).insert().name

		purchase_invoice = make_purchase_invoice(item_code=self.item_code, qty=10, rate=100, update_stock=1, do_not_save=True)
		row = purchase_invoice.items[0].as_dict()
		row.update({
			"name": None,
			"idx": None,
			"item_code": service_item,
			"qty": 1,
			"rate": 1200,
			"enable_deferred_expense": 1,
			"service_start_date": self.day1,
			"service_end_date": add_days(self.day1, 364),
			"deferred_expense_account": deferred_account,
		})
		purchase_invoice.append("items", row)
		self.submit_on_day1(purchase_invoice)
		# as posted each month, but that commits
		make_gl_entries([purchase_invoice.get_gl_dict({
			"account": account,
			"debit": debit,
			"debit_in_account_currency": debit,
			"credit": 50 - debit,
			"credit_in_account_currency": 50 - debit,
			"voucher_detail_no": purchase_invoice.items[1].name,
			"posting_date": self.day2,
		}, item=purchase_invoice.items[1]) for account, debit in (
			(purchase_invoice.items[1].expense_account, 50), (deferred_account, 0),
		)])
		self.assertEqual(self.get_balance(purchase_invoice, deferred_account), 1150)
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		self.close_stock_vouchers(self.day1)

		landed_cost_voucher = self.make_transaction("Landed Cost Voucher", purchase_invoice)
		landed_cost_voucher.submit()
		(adjustment,) = self.get_adjustments_of_transaction(landed_cost_voucher)
		self.assertEqual({d.account for d in adjustment.accounts}, {self.stock_account, FREIGHT})
		self.assertEqual(self.get_balance(purchase_invoice, deferred_account), 1150)

	def test_landed_cost_through_production(self):
		self.allow_adjustments()
		vouchers = self.receive_and_deliver_on_day1()
		finished_item = make_item("_Test Landed Cost Adjustment Finished Item", {
			"is_stock_item": 1,
			"valuation_method": "Moving Average",
		}).name
		repack = make_stock_entry(item_code=self.item_code, source=WAREHOUSE, qty=2, purpose="Repack",
			posting_date=self.day1, posting_time="13:00:00", do_not_save=True)
		row = repack.items[0].as_dict()
		row.update({"name": None, "idx": None, "item_code": finished_item, "s_warehouse": None, "t_warehouse": WAREHOUSE, "qty": 1})
		repack.append("items", row)
		repack.insert()
		repack.submit()
		delivery_note = create_delivery_note(item_code=finished_item, qty=1, rate=150, posting_date=self.day1,
			posting_time="14:00:00")
		self.close_stock_vouchers(self.day1)

		landed_cost_voucher = self.make_transaction("Landed Cost Voucher")
		landed_cost_voucher.submit()
		self.assertEqual(len(self.get_adjustments_of_transaction(landed_cost_voucher)), 1)
		self.assertEqual(self.get_corrected_balances(delivery_note)[self.unbilled_account], 220)
		self.assert_accounts_follow_stock(*vouchers, repack, delivery_note)
		landed_cost_voucher.cancel()
		self.assert_accounts_follow_stock(*vouchers, repack, delivery_note)

	@change_settings("Buying Settings", {"maintain_same_rate": 0})
	@change_settings("Accounts Settings", {"unlink_payment_on_cancellation_of_invoice": 0})
	def test_payment_prevents_cancelling_the_transaction(self):
		self.allow_adjustments()
		self.receive_and_deliver_on_day1()
		self.close_stock_vouchers(self.day1)
		purchase_invoice = self.make_transaction("Purchase Invoice")
		purchase_invoice.submit()
		self.assertEqual(len(self.get_adjustments_of_transaction(purchase_invoice)), 1)

		payment = make_journal_entry(purchase_invoice.credit_to, "_Test Cash - _TC", 100, save=False)
		payment.accounts[0].update({
			"party_type": "Supplier",
			"party": purchase_invoice.supplier,
			"reference_type": purchase_invoice.doctype,
			"reference_name": purchase_invoice.name,
		})
		payment.submit()
		purchase_invoice.reload()
		message = self.assert_refused(frappe.LinkExistsError, purchase_invoice.cancel)
		self.assertIn(payment.name, message)

		payment.cancel()
		purchase_invoice.reload()
		purchase_invoice.cancel()
		self.assertEqual(len(self.get_adjustments_of_transaction(purchase_invoice)), 2)

	def test_adjustment_takes_header_fields_from_the_receipts(self):
		self.allow_adjustments()
		vouchers = self.receive_and_deliver_on_day1()
		branch = frappe.get_doc({"doctype": "Branch", "branch": "_Test Cost Adjustment Branch"}).insert().name
		self.receipt.db_set("branch", branch)
		self.close_stock_vouchers(self.day1)
		landed_cost_voucher = self.make_transaction("Landed Cost Voucher")
		landed_cost_voucher.submit()
		(adjustment,) = self.get_adjustments_of_transaction(landed_cost_voucher)
		self.assertGreater(len(vouchers), 1)
		self.assertEqual((adjustment.branch, adjustment.cost_center), (branch, landed_cost_voucher.cost_center))

	def test_header_the_vouchers_share_wins_over_the_transaction(self):
		self.allow_adjustments()
		for voucher in self.receive_and_deliver_on_day1():
			voucher.db_set("cost_center", "_Test Cost Center 2 - _TC")
		self.close_stock_vouchers(self.day1)
		landed_cost_voucher = self.make_transaction("Landed Cost Voucher")
		landed_cost_voucher.submit()
		(adjustment,) = self.get_adjustments_of_transaction(landed_cost_voucher)
		self.assertNotEqual(landed_cost_voucher.cost_center, "_Test Cost Center 2 - _TC")
		self.assertEqual(adjustment.cost_center, "_Test Cost Center 2 - _TC")

	def test_landed_cost_on_asset_of_adjusted_invoice(self):
		set_depreciation_settings_in_company()
		create_asset_data()
		purchase_invoice = make_purchase_invoice(item_code=self.item_code, qty=10, rate=100, update_stock=1,
			posting_date=self.day1, do_not_save=True)
		purchase_invoice.set_posting_time = 1
		purchase_invoice.append("items", {
			"item_code": "Macbook Pro",
			"warehouse": WAREHOUSE,
			"qty": 1,
			"rate": 1000,
			"asset_location": "Test Location",
			"cost_center": purchase_invoice.items[0].cost_center,
		})
		purchase_invoice.submit()

		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		self.add_difference(purchase_invoice, purchase_invoice.get_company_default("stock_adjustment_account"))
		self.close_period(self.day1, "Purchase Invoice")
		self.allow_adjustments()
		correct_vouchers([(purchase_invoice.doctype, purchase_invoice.name)], posting_date=self.day2)
		self.assertEqual(len(self.get_adjustments(purchase_invoice)), 1)

		# only its asset account changes
		landed_cost_voucher = make_landed_cost_voucher(receipt_document_type=purchase_invoice.doctype,
			receipt_document=purchase_invoice.name, charges=400, account_head="Expenses Included In Valuation - _TC",
			do_not_save=True)
		landed_cost_voucher.items = [d for d in landed_cost_voucher.items if d.is_fixed_asset]
		landed_cost_voucher.insert()

		self.allow_adjustments("")
		message = self.assert_refused(ClosedAccountingPeriod, landed_cost_voucher.submit)
		self.assertIn(purchase_invoice.name, message)

		self.allow_adjustments()
		landed_cost_voucher.reload()
		landed_cost_voucher.submit()
		_first_adjustment, adjustment = self.get_adjustments(purchase_invoice)
		self.assertEqual(self.get_balance(adjustment, "Expenses Included In Valuation - _TC"), -400)
		self.assertEqual(sum(d.debit for d in adjustment.accounts), 400)

	def test_unchanged_receipt_with_an_adjustment_is_not_refused(self):
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		receipt = make_purchase_receipt(item_code=self.item_code, qty=10, rate=100, posting_date=self.day1)
		make_landed_cost_voucher(receipt_document_type=receipt.doctype, receipt_document=receipt.name, charges=50,
			account_head="Expenses Included In Valuation - _TC")
		# as posted before the landed cost, which its Journal Entry then adds
		frappe.db.delete("GL Entry", {"voucher_no": receipt.name, "account": "Expenses Included In Valuation - _TC"})
		self.change_gl_entry(receipt, self.stock_account, debit=1000)

		self.close_period(self.day1, "Purchase Receipt")
		self.allow_adjustments()
		correct_vouchers([(receipt.doctype, receipt.name)], posting_date=self.day2)
		self.assertEqual(len(self.get_adjustments(receipt)), 1)

		repost_revalued_receipts([frappe.get_doc(receipt.doctype, receipt.name)])
		self.assertEqual(self.get_balance(receipt, self.stock_account), 1000)

	def test_round_off_of_the_invoice_is_not_a_cost_difference(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		debtors = {"voucher_no": sales_invoice.name, "account": sales_invoice.debit_to}
		round_off = frappe.copy_doc(frappe.get_doc("GL Entry", debtors))
		round_off.update({"account": frappe.db.get_value("Company", COMPANY, "round_off_account"), "party_type": None,
			"party": None, "debit": 0.03, "debit_in_account_currency": 0.03, "credit": 0})
		round_off.db_insert()

		self.close_period(self.day1)
		self.reconcile(105)
		self.assert_adjustments(sales_invoice, [5])

	def test_credit_note_is_adjusted_too(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		delivery_return = make_sales_return(self.delivery_note.name)
		delivery_return.items[0].qty = -1
		delivery_return.insert()
		delivery_return.submit()
		credit_note = make_sales_invoice(delivery_return.name)
		credit_note.update({"set_posting_time": 1, "posting_date": self.day1, "posting_time": "13:00:00"})
		credit_note.insert()
		credit_note.submit()
		self.close_period(self.day1)
		self.reconcile(150)
		self.assert_billed_cost(credit_note, -100)
		self.assert_adjustments(credit_note, [-50])
		self.assert_adjustments(sales_invoice, [50])

	def test_adjustment_cancelled_by_hand_is_reposted_in_the_open_invoice(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		period = self.close_period(self.day1)
		self.reconcile(150)
		self.reopen_period(period)

		(adjustment,) = self.get_adjustments(sales_invoice)
		adjustment.cancel()
		self.assert_billed_cost(sales_invoice, 100)
		update_gl_entries_for_stock_voucher([("Sales Invoice", sales_invoice.name)])
		self.assert_billed_cost(sales_invoice, 150)

		amended = frappe.copy_doc(adjustment)
		amended.update({"amended_from": adjustment.name, "voucher_type": "Journal Entry"})
		for d in amended.accounts:
			d.update({"adjusted_stock_voucher_type": "Sales Invoice", "adjusted_stock_voucher": sales_invoice.name})
		self.assertRaises(frappe.ValidationError, amended.insert)

	def transfer_to_other_account(self):
		stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		other_account = frappe.copy_doc(frappe.get_doc("Account", stock_account))
		other_account.account_name = "_Test Other Stock"
		other_account.insert()
		frappe.db.set_value("Warehouse", "_Test Warehouse 1 - _TC", "account", other_account.name)
		transfer = make_stock_entry(item_code=self.item_code, source=WAREHOUSE, target="_Test Warehouse 1 - _TC", qty=1,
			posting_date=self.day3, posting_time="15:00:00")
		return transfer, stock_account, other_account.name

	def test_balance_is_moved_between_the_accounts_of_a_transfer(self):
		self.allow_adjustments()
		transfer, stock_account, other_account = self.transfer_to_other_account()
		self.change_gl_entry(transfer, stock_account, credit=70)
		self.change_gl_entry(transfer, other_account, debit=70)
		self.close_period(self.day3, "Stock Entry")

		correct_vouchers([(transfer.doctype, transfer.name)], posting_date=nowdate())
		(adjustment,) = self.get_adjustments(transfer)
		self.assertEqual({d.account: d.debit - d.credit for d in adjustment.accounts}, {stock_account: -30, other_account: 30})

	def test_report_totals_each_comparison(self):
		(sales_invoice,) = self.deliver(self.day1)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		filters = frappe._dict({"company": COMPANY, "from_date": self.day1, "to_date": nowdate()})

		_columns, rows, _message, _chart, cards, skip_total_row = execute(
			frappe._dict(filters, compared_with="Unbilled Stock Account"))
		self.assertFalse(skip_total_row)

		(card,) = cards
		self.assertAlmostEqual(card["value"], sum(d.difference_value for d in rows), 2)
		self.assertIn(sales_invoice.name, [d.voucher_no for d in rows])

		transfer, stock_account, other_account = self.transfer_to_other_account()
		self.change_gl_entry(transfer, stock_account, credit=70)

		_columns, rows, _message, _chart, cards, skip_total_row = execute(filters)
		self.assertEqual({d.account: d.difference_value for d in rows if d.voucher_no == transfer.name}, {stock_account: -30})
		self.change_gl_entry(transfer, other_account, debit=80)

		_columns, rows, _message, _chart, cards, skip_total_row = execute(filters)
		self.assertEqual({d.account: d.difference_value for d in rows if d.voucher_no == transfer.name},
			{stock_account: -30, other_account: 20})
		values = {d["label"]: d["value"] for d in cards}
		self.assertEqual(values, {
			"_Test Other Stock Difference": 20,
			"Stock In Hand Difference": -30,
			"Total Stock Account Difference": -10,
			card["label"]: card["value"],
		})
		self.assertTrue(skip_total_row)

	def test_account_filter_shows_vouchers_posted_to_another_account(self):
		transfer, stock_account, other_account = self.transfer_to_other_account()
		receipt = self.receive(1, 100, self.day3, "16:00:00")
		frappe.db.set_value("GL Entry", {"voucher_no": receipt.name, "account": stock_account}, "account", other_account)
		filters = frappe._dict({"company": COMPANY, "from_date": self.day3, "to_date": self.day3})

		for account, difference in ((stock_account, 100), (other_account, -100)):
			_columns, rows, _message, _chart, cards, _skip_total_row = execute(frappe._dict(filters, account=account))
			self.assertEqual([(d.voucher_no, d.account, d.difference_value) for d in rows], [(receipt.name, account, difference)])
			self.assertEqual([d["value"] for d in cards], [difference])

	def test_report_shows_manual_journal_entries_on_stock_accounts(self):
		self.allow_adjustments()
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		receipt = self.receive(1, 100, self.day1, "11:00:00")
		self.add_difference(receipt, receipt.items[0].expense_account)
		journal_entry = make_journal_entry(self.stock_account, self.unbilled_account, 5, save=False)
		journal_entry.posting_date = self.day3
		journal_entry.insert()
		journal_entry.submit()

		# also on the unbilled account
		_columns, rows, *_others = execute(frappe._dict({
			"company": COMPANY,
			"from_date": self.day1,
			"to_date": nowdate(),
			"compared_with": "Unbilled Stock Account",
		}))
		self.assertEqual([(d.voucher_no, d.account, d.difference_value) for d in rows],
			[(journal_entry.name, self.unbilled_account, 5)])

		def get_differences():
			_columns, rows, _message, _chart, cards, skip_total_row = execute(frappe._dict({
				"company": COMPANY,
				"from_date": self.day1,
				"to_date": nowdate(),
				"compared_with": "Stock Account",
				"show_adjusted": 1,
			}))
			self.assertEqual({d["label"]: d["value"] for d in cards}, {
				"Stock In Hand Difference": sum(d.difference_value for d in rows),
				"Manual Entries on Stock Accounts": -5,
			})
			self.assertFalse(skip_total_row)
			return {d.voucher_no: d.difference_value for d in rows
				if d.voucher_type == "Journal Entry" or d.voucher_no == receipt.name}

		self.assertEqual(get_differences(), {receipt.name: -10, journal_entry.name: -5})

		# the adjustment is counted with its voucher
		self.close_period(self.day1, "Stock Entry")
		correct_vouchers([(receipt.doctype, receipt.name)], posting_date=self.day3)
		self.assertTrue(self.get_adjustments(receipt))
		self.assertEqual(get_differences(), {receipt.name: 0, journal_entry.name: -5})

	def test_repost_of_differences_leaves_manual_journal_entries(self):
		stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		receipt = self.receive(1, 100, self.day2)
		self.change_gl_entry(receipt, stock_account, debit=50)
		journal_entry = make_journal_entry(stock_account, self.unbilled_account, 5, save=False)
		journal_entry.posting_date = self.day3
		journal_entry.insert()
		journal_entry.submit()

		repost_stock_mismatch_gle(COMPANY, from_date=self.day2, to_date=self.day3)
		self.assertEqual(self.get_balance(receipt, stock_account), 100)
		self.assertEqual(self.get_balance(journal_entry, stock_account), 5)

	def test_stock_user_sees_journal_entries_in_the_report(self):
		self.allow_adjustments()
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		receipt = self.receive(1, 100, self.day1)
		contra_account = frappe.db.get_value("GL Entry", {
			"voucher_no": receipt.name,
			"account": ["!=", self.stock_account],
		}, "account")
		self.add_difference(receipt, contra_account)
		journal_entry = make_journal_entry(self.stock_account, contra_account, 5, save=False)
		journal_entry.posting_date = self.day3
		journal_entry.insert()
		journal_entry.submit()

		self.close_period(self.day1, receipt.doctype)
		correct_vouchers([(receipt.doctype, receipt.name)], posting_date=self.day3)
		(adjustment,) = self.get_adjustments(receipt)

		make_restricted_user(self, ["Stock User"])
		self.assertFalse(frappe.has_permission("Account", "read"))
		self.assertFalse(frappe.has_permission("Journal Entry", "read"))
		report = run("Stock and Account Value Comparison", {
			"company": COMPANY,
			"from_date": self.day1,
			"to_date": self.day3,
			"show_adjusted": 1,
		})
		rows = {d["voucher_no"]: d.get("journal_entry_1") for d in report["result"] if isinstance(d, dict)}
		self.assertEqual(rows.get(receipt.name), adjustment.name)
		self.assertIn(journal_entry.name, rows)

	def test_report_does_not_lock(self):
		self.deliver(self.day1)
		with self.record_locks() as locks:
			self.get_comparison()
		self.assertEqual(locks, [])

	def test_report_rounds_invoices_as_their_gl_entries(self):
		self.item_code = make_item("_Test Stock Accounting Adjustment Rounding", {"is_stock_item": 1}).name
		self.receive(4, 33.335, self.day1)
		self.delivery_note = create_delivery_note(item_code=self.item_code, qty=2, rate=150, posting_date=self.day3,
			posting_time="10:00:00", do_not_save=True)
		self.delivery_note.append("items", frappe.copy_doc(self.delivery_note.items[0]).as_dict())
		self.delivery_note.items[1].cost_center = "_Test Cost Center 2 - _TC"
		self.delivery_note.insert()
		self.delivery_note.submit()

		sales_invoice = make_sales_invoice(self.delivery_note.name)
		for d in sales_invoice.items:
			d.qty = 1
		sales_invoice.insert()
		sales_invoice.submit()
		self.sales_invoices = [sales_invoice.name]
		self.assertEqual(len({d.cost_center for d in sales_invoice.items}), 2)
		self.assertEqual(self.get_balance(sales_invoice, self.unbilled_account), -66.67)
		self.assertEqual(self.get_comparison(), {})

	def get_comparison(self, **filters):
		columns, rows, *_others = execute(frappe._dict({"company": COMPANY, "from_date": self.day1, "to_date": nowdate(), **filters}))
		journal_entry_fields = [d["fieldname"] for d in columns if d.get("options") == "Journal Entry"]
		self.assertTrue(journal_entry_fields)
		return {
			d.voucher_no: (flt(d.stock_value, 2), flt(d.account_value, 2), flt(d.adjusted_value, 2), flt(d.difference_value, 2),
				[d[fieldname] for fieldname in journal_entry_fields if d.get(fieldname)])
			for d in rows if d.voucher_no in (self.delivery_note.name, *self.sales_invoices)
		}

	def test_comparison_report_includes_invoices_and_adjustments(self):
		self.allow_adjustments()
		sales_invoice, matching_invoice = self.deliver(self.day1, self.day1)
		self.sales_invoices = [sales_invoice.name, matching_invoice.name]
		self.assertEqual(self.get_comparison(), {})

		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		self.assertEqual(self.get_comparison(), {sales_invoice.name: (-100, -90, 0, -10, [])})
		self.assertEqual(self.get_comparison(compared_with="Stock Account"), {})
		self.assertEqual(self.get_comparison(account=get_warehouse_account_map(COMPANY)[WAREHOUSE].account), {})

		self.close_period(self.day1)
		correct_vouchers([("Sales Invoice", sales_invoice.name)], posting_date=self.day3)
		(adjustment,) = self.assert_adjustments(sales_invoice, [10])
		self.assertEqual(self.get_comparison(), {})
		self.assertEqual(self.get_comparison(show_adjusted=1), {sales_invoice.name: (-100, -90, -10, 0, [adjustment.name])})
		self.assertEqual(self.get_comparison(to_date=self.day2)[sales_invoice.name][3], -10)

		# partly adjusted
		self.change_gl_entry(sales_invoice, self.expense_account, debit=80)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=80)
		self.assertEqual(self.get_comparison(), {sales_invoice.name: (-100, -80, -10, -10, [adjustment.name])})
		correct_vouchers([("Sales Invoice", sales_invoice.name)], posting_date=self.day3)
		names = [d.name for d in self.get_adjustments(sales_invoice)]
		self.assertEqual(self.get_comparison(show_adjusted=1), {sales_invoice.name: (-100, -80, -20, 0, names)})

		other_adjustment = next(d for d in self.get_adjustments(sales_invoice) if d.name != adjustment.name)
		other_adjustment.cancel()
		adjustment.cancel()
		self.assertEqual(self.get_comparison(), {sales_invoice.name: (-100, -80, 0, -20, [])})

	def test_report_hides_invoices_the_user_can_not_read(self):
		(sales_invoice,) = self.deliver(self.day1)
		self.sales_invoices = [sales_invoice.name]
		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)

		for customer, visible in ((sales_invoice.customer, True), ("_Test Customer 1", False)):
			make_restricted_user(self, ["Accounts Manager", "Stock Manager"], allow="Customer", for_value=customer)
			self.assertEqual(sales_invoice.name in self.get_comparison(compared_with="Unbilled Stock Account"), visible)

	def test_only_the_selected_voucher_is_corrected(self):
		self.allow_adjustments()
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		(sales_invoice,) = self.deliver(self.day1)
		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		self.change_gl_entry(self.delivery_note, self.unbilled_account, debit=390)
		self.change_gl_entry(self.delivery_note, self.stock_account, credit=390)
		self.close_period(self.day1)
		invoice, delivery = [["Sales Invoice", sales_invoice.name]], [["Delivery Note", self.delivery_note.name]]

		message = self.assert_refused(ClosedAccountingPeriod, repost_for_report, invoice)
		self.assertIn("Repost and Adjust", message)
		post_journal_entry_for_report(invoice, self.day3)
		self.assert_adjustments(sales_invoice, [10])
		self.assertEqual(self.get_balance(self.delivery_note, self.stock_account), -390)

		repost_for_report(delivery)
		self.assertEqual(self.get_balance(self.delivery_note, self.stock_account), -400)
		self.assert_adjustments(sales_invoice, [10])

	def test_report_methods_check_permissions(self):
		(sales_invoice,) = self.deliver(self.day1)
		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		self.close_period(self.day1)
		vouchers = [["Sales Invoice", sales_invoice.name]]

		# no role is set
		self.assert_refused(frappe.PermissionError, post_journal_entry_for_report, vouchers, self.day3)
		self.allow_adjustments()
		self.assert_refused(frappe.ValidationError, post_journal_entry_for_report, [["Journal Entry", "x"]], self.day3)
		self.assert_refused(frappe.ValidationError, post_journal_entry_for_report, [], self.day3)

		make_restricted_user(self, ["Stock User"])
		self.assert_refused(frappe.PermissionError, post_journal_entry_for_report, vouchers, self.day3)
		self.assert_refused(frappe.PermissionError, repost_for_report, vouchers)
		frappe.set_user("Administrator")

		# the database ignores case
		vouchers.append(["Sales Invoice", sales_invoice.name.lower()])
		self.assertNotEqual(*vouchers)
		post_journal_entry_for_report(vouchers, self.day3)
		self.assert_adjustments(sales_invoice, [10])

	def test_many_vouchers_are_corrected_in_the_background(self):
		(sales_invoice,) = self.deliver(self.day3)
		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		with patch.object(comparison, "MAX_VOUCHERS_IN_REQUEST", 0):
			repost_for_report([["Sales Invoice", sales_invoice.name]])
		self.assert_billed_cost(sales_invoice, 100)

	def test_nothing_is_corrected_when_the_background_run_fails(self):
		open_invoice, closed_invoice = self.deliver(self.day3, self.day1)
		for sales_invoice in (open_invoice, closed_invoice):
			self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
			self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		self.close_period(self.day1)

		rollback = frappe.db.rollback
		frappe.db.savepoint("background_run")
		with (
			patch.object(comparison, "MAX_VOUCHERS_IN_REQUEST", 0),
			patch.object(frappe.db, "rollback", lambda: rollback(save_point="background_run")),
			patch.object(frappe, "publish_realtime") as publish_realtime,
			self.assertRaises(ClosedAccountingPeriod),
		):
			repost_for_report([["Sales Invoice", d.name] for d in (open_invoice, closed_invoice)])

		self.assert_billed_cost(open_invoice, 90)
		self.assertIn(closed_invoice.name, publish_realtime.call_args.args[1]["message"])

	def test_user_is_told_how_many_vouchers_were_corrected(self):
		wrong_invoice, matching_invoice = self.deliver(self.day3, self.day3)
		self.change_gl_entry(wrong_invoice, self.expense_account, debit=90)
		self.change_gl_entry(wrong_invoice, self.unbilled_account, credit=90)
		vouchers = [["Sales Invoice", d.name] for d in (wrong_invoice, matching_invoice)]

		for message in ("1 of 2 vouchers corrected. The others didn't need it", "None of the 2 vouchers needed a correction"):
			frappe.clear_messages()
			repost_for_report(vouchers)
			self.assertIn(message, [d["message"] for d in frappe.get_message_log()])

	def test_adjusted_vouchers_count_as_corrected(self):
		self.allow_adjustments()
		(sales_invoice,) = self.deliver(self.day1)
		self.change_gl_entry(sales_invoice, self.expense_account, debit=90)
		self.change_gl_entry(sales_invoice, self.unbilled_account, credit=90)
		self.close_period(self.day1)
		vouchers = [("Sales Invoice", sales_invoice.name)]
		self.assertEqual(correct_vouchers(vouchers, posting_date=self.day3), set(vouchers))
		self.assertEqual(correct_vouchers(vouchers, posting_date=self.day3), set())

	def test_unbilled_stock_balance_counts_adjustments_of_deliveries(self):
		self.allow_adjustments()
		self.deliver(self.day3)
		self.stock_account = get_warehouse_account_map(COMPANY)[WAREHOUSE].account
		self.add_difference(self.delivery_note, self.unbilled_account)
		self.close_period(self.day3, "Delivery Note")
		correct_vouchers([("Delivery Note", self.delivery_note.name)], posting_date=nowdate())

		_columns, rows = unbilled_stock_balance({"company": COMPANY, "from_date": self.day1, "to_date": nowdate()})
		rows = [d for d in rows if d.unbilled_stock_account == self.unbilled_account]
		self.assertEqual([(d.delivery_note, d.delivered_value, d.billed_value, d.difference) for d in rows],
			[(self.delivery_note.name, 400, 100, 300)])

	def test_unbilled_stock_balance_leaves_out_adjustments(self):
		self.allow_adjustments()
		self.deliver(self.day1)
		self.close_period(self.day1)
		self.reconcile(150)

		_columns, rows = unbilled_stock_balance({"company": COMPANY, "from_date": self.day1, "to_date": self.day3})
		rows = [d for d in rows if d.unbilled_stock_account == self.unbilled_account]
		self.assertEqual([(d.delivery_note, d.delivered_value, d.billed_value, d.difference) for d in rows],
			[(self.delivery_note.name, 600, 150, 450)])

	def test_reconciliation_can_not_be_cancelled_without_the_role(self):
		self.deliver(self.day1)
		reconciliation = self.reconcile(150)
		self.close_period(self.day1)
		self.assert_refused(ClosedAccountingPeriod, reconciliation.cancel)
