# Copyright (c) 2027, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cstr, flt

from erpnext.accounts.doctype.account.test_account import create_account
from erpnext.accounts.doctype.accounting_period.test_accounting_period import create_accounting_period
from erpnext.accounts.doctype.gl_entry.gl_entry import ClosedAccountingPeriod
from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.general_ledger import (
	GL_AMOUNT_FIELDS,
	delete_voucher_gl_entries,
	get_changed_values,
	make_gl_entries,
)
from erpnext.accounts.utils import get_fiscal_year
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.utils import assert_raises_and_rollback

COMPANY = "_Test Company"
ITEM = "_Test General Ledger Item"
WAREHOUSE = "_Test Warehouse - _TC"
POSTING_DATE = "2026-03-10"

STOCK = "_Test Stock Ledger Account - _TC"
COST = "_Test Account Cost for Goods Sold - _TC"
CHARGES = "Expenses Included In Valuation - _TC"
ROUND_OFF = "Round Off - _TC"
RECEIVABLE = "_Test Receivable - _TC"
BANK_USD = "_Test Bank USD - _TC"
COST_CENTER = "_Test Cost Center - _TC"
OTHER_COST_CENTER = "_Test Cost Center 2 - _TC"

test_dependencies = ["Account", "Cost Center", "Customer", "Project"]


class TestUpdateChangedGLEntries(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(ITEM, {"is_stock_item": 1, "valuation_method": "FIFO"})
		create_account(account_name="_Test Stock Ledger Account", parent_account="Current Assets - _TC", company=COMPANY)
		cls.voucher_no = make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=1, basic_rate=100,
			posting_date=POSTING_DATE).name

	def setUp(self):
		frappe.db.savepoint("before_test_general_ledger")
		self.addCleanup(frappe.db.value_cache.clear)
		self.addCleanup(frappe.clear_document_cache, "Company", COMPANY)
		self.addCleanup(frappe.db.rollback, save_point="before_test_general_ledger")

		frappe.db.set_value("Company", COMPANY, {
			"enable_perpetual_inventory": 1, "round_off_account": ROUND_OFF, "round_off_cost_center": COST_CENTER,
		})
		frappe.clear_document_cache("Company", COMPANY)
		frappe.local.enable_perpetual_inventory = {}
		self.addCleanup(setattr, frappe.local, "enable_perpetual_inventory", {})
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", None)
		self.fiscal_year = get_fiscal_year(POSTING_DATE, company=COMPANY)[0]
		delete_voucher_gl_entries("Stock Entry", self.voucher_no)
		self.item = make_item(f"{ITEM} {frappe.generate_hash(length=6)}", {"is_stock_item": 1, "valuation_method": "FIFO"}).name

	def test_same_result_as_making_them_again(self):
		posted = [self.entry(STOCK, 120), self.entry(COST, -100), self.entry(CHARGES, -20)]
		several_rows = [
			self.entry(COST, 10, remarks="Row 1"), self.entry(COST, 20, remarks="Row 2"), self.entry(COST, 30, remarks="Row 3"),
			self.entry(STOCK, -60),
		]
		in_usd = {"account_currency": "USD"}
		for name, existing, expected in [
			("nothing posted", [], posted),
			("nothing changed", posted, posted),
			("amounts", posted, [self.entry(STOCK, 170), self.entry(COST, -150), self.entry(CHARGES, -20)]),
			("negative cost", posted, [self.entry(STOCK, -80), self.entry(COST, 100), self.entry(CHARGES, -20)]),
			("a negative debit", posted, [self.entry(STOCK, 0, debit=-80), self.entry(COST, 80)]),
			("an account less", posted, [self.entry(STOCK, 100), self.entry(COST, -100)]),
			("an account more", posted[:1] + [self.entry(COST, -120)], posted),
			("another account", posted, [self.entry(BANK_USD, 120), self.entry(COST, -100), self.entry(CHARGES, -20)]),
			("other accounts only", posted, [self.entry(BANK_USD, 50), self.entry(ROUND_OFF, -50)]),
			("a row less in the middle", several_rows, [several_rows[0], several_rows[2], self.entry(STOCK, -40)]),
			("a row more in the middle", [several_rows[0], several_rows[2], self.entry(STOCK, -40)], several_rows),
			("rows in another order", several_rows, several_rows[::-1]),
			("rows of the same amount", several_rows, [self.entry(COST, 20, remarks=f"Row {i}") for i in range(3)]
				+ [self.entry(STOCK, -60)]),
			("cost centers and projects", several_rows, [
				self.entry(COST, 30, cost_center=OTHER_COST_CENTER, project="_Test Project"), self.entry(COST, 30), self.entry(STOCK, -60),
			]),
			("party and voucher", [self.receivable(120), self.entry(COST, -120)], [
				self.receivable(120, party="_Test Customer 1", against_voucher_type="Stock Entry", against_voucher=self.voucher_no,
					due_date="2026-04-10"),
				self.entry(COST, -120),
			]),
			("party of one of two rows", [self.receivable(60), self.receivable(60, party="_Test Customer 1"), self.entry(COST, -120)],
				[self.receivable(60, party="_Test Customer 1"), self.receivable(60), self.entry(COST, -120)]),
			("text", posted, [
				self.entry(STOCK, 120, remarks="Größe <b>10 & 12</b>", against="Any, Other"),
				self.entry(COST, -100, reference_no="BILL-1", reference_date="2026-03-01"),
				self.entry(CHARGES, -20, remarks=None, against=""),
			]),
			("round off added", posted, [self.entry(STOCK, 120.02), self.entry(COST, -100), self.entry(CHARGES, -20)]),
			("round off removed", [self.entry(STOCK, 120.02), self.entry(COST, -120)], [self.entry(STOCK, 120), self.entry(COST, -120)]),
			("round off changed", [self.entry(STOCK, 120.02), self.entry(COST, -120)], [self.entry(STOCK, 119.99), self.entry(COST, -120)]),
			("round off account of an item", [self.entry(STOCK, 120), self.entry(ROUND_OFF, -120)],
				[self.entry(STOCK, 130.01), self.entry(ROUND_OFF, -130)]),
			("account currency", [self.entry(BANK_USD, 120, debit_in_account_currency=2, **in_usd), self.entry(COST, -120)],
				[self.entry(BANK_USD, 120, debit_in_account_currency=3, **in_usd), self.entry(COST, -120)]),
			("deferred revenue posted later", [*posted,
				self.entry(STOCK, -10, posting_date="2026-04-30", voucher_detail_no="row"),
				self.entry(COST, 10, posting_date="2026-04-30", voucher_detail_no="row"),
			], posted),
		]:
			for merge_entries in (False, True):
				with self.subTest(name, merge_entries=merge_entries):
					self.assert_same_as_making_them_again(existing, expected, merge_entries)

	def test_unchanged_entries_are_left_alone(self):
		self.post([self.entry(STOCK, 120), self.entry(COST, -100), self.entry(CHARGES, -20)])
		posted = self.get_entries()

		self.repost([self.entry(STOCK, 120), self.entry(COST, -100), self.entry(CHARGES, -20)])
		self.assertEqual(self.get_entries(), posted)

		self.repost([self.entry(STOCK, 70), self.entry(COST, -50), self.entry(CHARGES, -20)])
		stock, cost, charges = self.get_entries()
		self.assertEqual(charges, posted[2])
		self.assertEqual([stock.debit, cost.credit], [70, 50])
		for updated, before in ((stock, posted[0]), (cost, posted[1])):
			self.assertEqual([updated.name, updated.creation], [before.name, before.creation])
			self.assertGreater(updated.modified, before.modified)

	def test_rows_of_one_account_are_matched_in_order(self):
		rows = [self.entry(STOCK, amount, remarks=f"Row {amount}") for amount in range(1, 8)]
		self.post([*rows, self.entry(COST, -28)])
		posted = self.get_entries()

		rows[3] = self.entry(STOCK, 10, remarks="Row 4")
		self.repost([*rows, self.entry(COST, -34)])
		updated = self.get_entries()
		self.assertEqual([d.name for d in updated], [d.name for d in posted])
		self.assertEqual([i for i in range(8) if updated[i] != posted[i]], [3, 7])

	def test_difference_below_the_precision_is_not_a_change(self):
		usd = {"account_currency": "USD"}
		self.post([self.entry(BANK_USD, 120, debit_in_account_currency=1.234, **usd), self.entry(COST, -120)])
		posted = self.get_entries()

		self.repost([self.entry(BANK_USD, 120.0004, debit_in_account_currency=1.2312, **usd), self.entry(COST, -120)])
		self.assertEqual(self.get_entries(), posted)

	def test_precision_of_each_currency(self):
		frappe.db.set_single_value("System Settings", "use_number_format_from_currency", 1)
		frappe.db.set_value("Currency", "USD", "number_format", "#,###.###")
		for key in ("system_settings", "field_currency"):
			setattr(frappe.local, key, None)
			self.addCleanup(setattr, frappe.local, key, None)

		cost, usd = self.entry(COST, -120), {"account_currency": "USD"}
		self.post([cost, self.entry(BANK_USD, 120, debit_in_account_currency=1.234, **usd)])
		self.repost([cost, self.entry(BANK_USD, 120, debit_in_account_currency=1.232, **usd)])
		self.assertEqual(self.get_entries()[1].debit_in_account_currency, 1.232)

	def test_custom_fields_without_a_value_are_not_changes(self):
		fieldtypes = ["Check", "Int", "Float", "Percent", "Currency", "Data", "Link", "Date"]
		meta = frappe._dict(fields=[frappe._dict(fieldname=d, fieldtype=d) for d in fieldtypes])
		numeric_fields = fieldtypes[:5]
		stored = frappe._dict({d: 0 if d in numeric_fields else None for d in fieldtypes})

		gle = frappe._dict(meta=meta, precision=lambda _fieldname: 2)
		self.assertEqual(get_changed_values(stored, gle), {})

		stored.update({d: 1 for d in numeric_fields})
		self.assertEqual(get_changed_values(stored, gle), {d: 0 for d in numeric_fields})

	def test_unbalanced_entries_are_refused(self):
		self.post([self.entry(STOCK, 120), self.entry(COST, -120)])
		posted = self.get_entries()

		for entries in ([self.entry(STOCK, 130), self.entry(COST, -120)], [self.entry(STOCK, 120)]):
			assert_raises_and_rollback(self, frappe.ValidationError, self.repost, entries)
			self.assertEqual(self.get_entries(), posted)

	def test_frozen_account_only_blocks_changes_to_its_amount(self):
		self.post([self.entry(STOCK, 120), self.entry(COST, -100), self.entry(CHARGES, -20)])
		frappe.db.set_value("Account", CHARGES, "freeze_account", "Yes")

		self.repost([self.entry(STOCK, 170), self.entry(COST, -150), self.entry(CHARGES, -20)])
		self.assertEqual([flt(d.debit - d.credit) for d in self.get_entries()], [170, -150, -20])

		self.repost([self.entry(STOCK, 170), self.entry(COST, -150),
			self.entry(CHARGES, -20, cost_center=OTHER_COST_CENTER, reference_no="BILL-1")])
		self.assertEqual(self.get_entries()[2].cost_center, OTHER_COST_CENTER)
		self.assertEqual(self.get_entries()[2].reference_no, "BILL-1")

		for entries in (
			[self.entry(STOCK, 170), self.entry(COST, -140), self.entry(CHARGES, -30)],
			[self.entry(STOCK, 150), self.entry(COST, -150)],
			[self.entry(STOCK, 180), self.entry(COST, -150), self.entry(CHARGES, -20), self.entry(CHARGES, -10, remarks="More")],
		):
			self.assert_refused(f"Account {CHARGES} is frozen", entries)

		# the role may change it
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", "Accounts Manager")
		self.repost([self.entry(STOCK, 150), self.entry(COST, -150)])
		self.assertEqual(len(self.get_entries()), 2)

	def test_closed_period_only_blocks_changed_amounts(self):
		entries = [self.entry(STOCK, 120), self.entry(COST, -120)]
		self.post(entries)
		period = create_accounting_period(period_name="_Test General Ledger Period", start_date=POSTING_DATE, end_date=POSTING_DATE)
		period.append("closed_documents", {"document_type": "Stock Entry", "closed": 1})
		period.insert()
		frappe.local.cache.pop("get_closed_accounting_period", None)
		self.addCleanup(frappe.local.cache.pop, "get_closed_accounting_period", None)

		self.repost(entries)
		assert_raises_and_rollback(self, ClosedAccountingPeriod, self.repost, [self.entry(STOCK, 130), self.entry(COST, -130)])
		assert_raises_and_rollback(self, ClosedAccountingPeriod, self.repost,
			[self.entry(STOCK, 120), self.entry(COST, -120), self.entry(CHARGES, 10), self.entry(ROUND_OFF, -10)])

	def test_journal_entry_in_a_closed_period(self):
		"""Entries whose reference changes are made again with adv_adj, which closed periods allow"""
		journal_entry = make_journal_entry(COST, CHARGES, 100, posting_date=POSTING_DATE, submit=True)
		posted = self.get_entries(journal_entry.name)
		period = create_accounting_period(period_name="_Test General Ledger Period", start_date=POSTING_DATE, end_date=POSTING_DATE)
		period.append("closed_documents", {"document_type": "Journal Entry", "closed": 1})
		period.insert()
		frappe.db.set_value("Account", CHARGES, "freeze_account", "Yes")
		frappe.local.cache.pop("get_closed_accounting_period", None)
		self.addCleanup(frappe.local.cache.pop, "get_closed_accounting_period", None)

		delete_voucher_gl_entries("Journal Entry", journal_entry.name)
		journal_entry.flags.stock_accounting_adjustment = True
		assert_raises_and_rollback(self, ClosedAccountingPeriod, journal_entry.make_gl_entries)
		journal_entry.make_gl_entries(adv_adj=1)
		self.assertEqual([(d.account, d.debit, d.credit) for d in self.get_entries(journal_entry.name)],
			[(d.account, d.debit, d.credit) for d in posted])

	def test_balance_that_must_be_debit(self):
		self.post([self.entry(STOCK, 120), self.entry(COST, -120)])
		frappe.db.set_value("Account", STOCK, "balance_must_be", "Debit")

		self.repost([self.entry(STOCK, 20), self.entry(COST, -20)])
		self.assert_refused(f"Balance for Account {STOCK} must always be Debit", [self.entry(STOCK, -20), self.entry(COST, 20)])

		# the balance counts once all rows are updated, whatever their order
		self.repost([self.entry(STOCK, -50), self.entry(STOCK, 70, remarks="Second"), self.entry(COST, -20)])
		self.repost([self.entry(STOCK, -90), self.entry(STOCK, 110, remarks="Second"), self.entry(COST, -20)])

		# already wrong, but not changed
		frappe.db.set_value("Account", STOCK, "balance_must_be", "Credit")
		self.repost([self.entry(STOCK, -90), self.entry(STOCK, 110, remarks="New"), self.entry(COST, -20)])

	def test_group_cost_center_is_refused(self):
		self.post([self.entry(STOCK, 120), self.entry(COST, -120)])
		self.assert_refused("is a group cost center",
			[self.entry(STOCK, 130), self.entry(COST, -130, cost_center="_Test Company - _TC")])

	def test_other_vouchers_are_not_touched(self):
		other = make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=1, basic_rate=100, posting_date=POSTING_DATE).name
		posted = self.get_entries(other)
		self.assertTrue(posted)

		self.post([self.entry(STOCK, 120), self.entry(COST, -120)])
		self.repost([self.entry(STOCK, 130), self.entry(COST, -130)])
		self.repost([self.entry(STOCK, 0), self.entry(COST, 0)], merge_entries=True)
		self.assertEqual(self.get_entries(), [])
		self.assertEqual(self.get_entries(other), posted)

	def test_backdated_receipt_only_changes_cost_of_an_invoice(self):
		self.receive(rate=100, posting_date="2026-03-05")
		sales_invoice = self.make_sales_invoice()
		posted = {d.account: d for d in self.get_entries(sales_invoice.name)}
		self.assertEqual(posted[COST].debit, 100)

		receipt = self.receive(rate=250, posting_date="2026-03-01")
		updated = {d.account: d for d in self.get_entries(sales_invoice.name)}
		self.assertEqual(updated[COST].debit, 250)
		for account, d in updated.items():
			self.assertEqual(d.name, posted[account].name)
			if d.against_voucher or account == "Sales - _TC":
				self.assertEqual(d, posted[account])

		receipt.cancel()
		self.assertEqual({d.account: (d.name, d.debit, d.credit) for d in self.get_entries(sales_invoice.name)},
			{account: (d.name, d.debit, d.credit) for account, d in posted.items()})

	def test_invoice_that_gets_and_loses_its_cost(self):
		self.receive(rate=0, posting_date="2026-03-05", allow_zero_valuation_rate=1)
		sales_invoice = self.make_sales_invoice()
		without_cost = self.get_entries(sales_invoice.name)
		self.assertNotIn(COST, [d.account for d in without_cost])

		receipt = self.receive(rate=250, posting_date="2026-03-01")
		with_cost = self.get_entries(sales_invoice.name)
		self.assertEqual([d for d in with_cost if d.name in [e.name for e in without_cost]], without_cost)
		self.assertEqual([d.debit for d in with_cost if d.account == COST], [250])

		receipt.cancel()
		self.assertEqual(self.get_entries(sales_invoice.name), without_cost)

	def test_frozen_account_of_an_issue_that_loses_its_cost(self):
		self.receive(rate=0, posting_date="2026-03-05", allow_zero_valuation_rate=1)
		issue = make_stock_entry(item_code=self.item, source=WAREHOUSE, qty=1, expense_account=COST, posting_date=POSTING_DATE)
		receipt = self.receive(rate=250, posting_date="2026-03-01")
		posted = self.get_entries(issue.name)
		self.assertEqual([d.debit for d in posted if d.account == COST], [250])

		frappe.db.set_value("Account", COST, "freeze_account", "Yes")
		frappe.db.savepoint("before_cancel")
		self.assertRaisesRegex(frappe.ValidationError, f"Account {COST} is frozen", receipt.cancel)
		frappe.db.rollback(save_point="before_cancel")
		self.assertEqual(self.get_entries(issue.name), posted)

		frappe.db.set_value("Account", COST, "freeze_account", "No")
		receipt.reload()
		receipt.cancel()
		self.assertEqual(self.get_entries(issue.name), [])

	def receive(self, rate, posting_date, **kwargs):
		receipt = make_stock_entry(item_code=self.item, target=WAREHOUSE, qty=5, basic_rate=rate, posting_date=posting_date,
			do_not_save=True)
		receipt.items[0].update(kwargs)
		receipt.insert()
		receipt.submit()
		return receipt

	def make_sales_invoice(self):
		return create_sales_invoice(item=self.item, warehouse=WAREHOUSE, qty=1, rate=500, update_stock=1, expense_account=COST,
			cost_center=COST_CENTER, posting_date=POSTING_DATE)

	def assert_same_as_making_them_again(self, existing, expected, merge_entries):
		self.post(existing, merge_entries=False)

		frappe.db.savepoint("before_repost")
		self.repost(expected, merge_entries)
		updated = self.get_values()
		frappe.db.rollback(save_point="before_repost")

		delete_voucher_gl_entries("Stock Entry", self.voucher_no)
		self.repost(expected, merge_entries)
		self.assertEqual(updated, self.get_values())
		delete_voucher_gl_entries("Stock Entry", self.voucher_no)

	def assert_refused(self, message, entries):
		posted = self.get_entries()
		frappe.db.savepoint("before_refused")
		self.assertRaisesRegex(frappe.ValidationError, message, self.repost, entries)
		frappe.db.rollback(save_point="before_refused")
		self.assertEqual(self.get_entries(), posted)

	def post(self, entries, merge_entries=False):
		delete_voucher_gl_entries("Stock Entry", self.voucher_no)
		self.repost(entries, merge_entries)

	def repost(self, entries, merge_entries=False):
		make_gl_entries([frappe._dict(d) for d in entries], merge_entries=merge_entries, from_repost=True)

	def entry(self, account, amount, **kwargs):
		debit, credit = (amount, 0) if amount > 0 else (0, -amount)
		return frappe._dict({
			"company": COMPANY, "voucher_type": "Stock Entry", "voucher_no": self.voucher_no, "posting_date": POSTING_DATE,
			"fiscal_year": self.fiscal_year, "account": account, "account_currency": "INR", "cost_center": COST_CENTER,
			"debit": debit, "credit": credit, "debit_in_account_currency": debit, "credit_in_account_currency": credit,
			"is_opening": "No", "remarks": "Test",
			**kwargs,
		})

	def receivable(self, amount, **kwargs):
		return self.entry(RECEIVABLE, amount, **{"party_type": "Customer", "party": "_Test Customer", **kwargs})

	def get_entries(self, voucher_no=None):
		return frappe.db.sql("select * from `tabGL Entry` where voucher_no = %s order by creation", voucher_no or self.voucher_no,
			as_dict=True)

	def get_values(self):
		"""All that isn't different for entries made again, in any order"""
		ignored = ["name", "creation", "modified", "modified_by", "owner"]
		precision = frappe.get_precision("GL Entry", "debit")
		return sorted(
			[(k, f"{flt(v, precision) or 0:.3f}" if k in GL_AMOUNT_FIELDS else cstr(v)) for k, v in d.items() if k not in ignored]
			for d in self.get_entries()
		)
