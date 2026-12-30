# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import json

import frappe
import frappe.defaults
from frappe.permissions import add_user_permission, remove_user_permission
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, flt, nowdate, nowtime

from erpnext import set_perpetual_inventory
from erpnext.accounts.doctype.account.test_account import get_inventory_account
from erpnext.accounts.doctype.gl_entry.gl_entry import AccountsFrozen
from erpnext.stock.doctype.batch.batch import get_batch_qty
from erpnext.stock.doctype.item.test_item import create_item, make_item, make_item_variant
from erpnext.stock.doctype.serial_no.serial_no import *
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from erpnext.stock.doctype.stock_entry.stock_entry import (
	get_expired_batch_items,
	get_expired_batches,
	get_work_order_details,
	make_expired_stock_write_off,
	make_stock_in_entry,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.doctype.stock_reconciliation.stock_reconciliation import OpeningEntryAccountError
from erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation import create_stock_reconciliation
from erpnext.stock.stock_ledger import get_previous_sle
from erpnext.tests.utils import assert_raises_and_rollback, get_user_without_roles, rollback_to_savepoint


def get_sle(**args):
	condition, values = "", []
	for key, value in args.items():
		condition += " and " if condition else " where "
		condition += "`{0}`=%s".format(key)
		values.append(value)

	return frappe.db.sql("""select * from `tabStock Ledger Entry` %s
		order by timestamp(posting_date, posting_time) desc, creation desc limit 1""" % condition,
		values, as_dict=1)


def make_stock_entry_type(test, name, **values):
	test.addCleanup(frappe.clear_document_cache, "Stock Entry Type", name)
	return frappe.get_doc({"doctype": "Stock Entry Type", "name": name, **values}).insert()


class TestStockEntry(FrappeTestCase):
	def setUp(self):
		# tests reuse serial nos and check stock balances, so undo each test's entries even when it fails
		frappe.db.savepoint("stock_entry_test")

	def tearDown(self):
		frappe.set_user("Administrator")
		rollback_to_savepoint("stock_entry_test")
		set_perpetual_inventory(0)

	def test_fifo(self):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)
		item_code = "_Test Item 2"
		warehouse = "_Test Warehouse - _TC"

		create_stock_reconciliation(item_code="_Test Item 2", warehouse="_Test Warehouse - _TC",
			qty=0, rate=100)

		make_stock_entry(item_code=item_code, target=warehouse, qty=1, basic_rate=10)
		sle = get_sle(item_code=item_code, warehouse=warehouse)[0]

		self.assertEqual([[1, 10]], frappe.safe_eval(sle.stock_queue))

		# negative qty
		make_stock_entry(item_code=item_code, source=warehouse, qty=2, basic_rate=10)
		sle = get_sle(item_code=item_code, warehouse=warehouse)[0]

		self.assertEqual([[-1, 10]], frappe.safe_eval(sle.stock_queue))

		# further negative
		make_stock_entry(item_code=item_code, source=warehouse, qty=1)
		sle = get_sle(item_code=item_code, warehouse=warehouse)[0]

		self.assertEqual([[-2, 10]], frappe.safe_eval(sle.stock_queue))

		# move stock to positive
		make_stock_entry(item_code=item_code, target=warehouse, qty=3, basic_rate=20)
		sle = get_sle(item_code=item_code, warehouse=warehouse)[0]
		self.assertEqual([[1, 20]], frappe.safe_eval(sle.stock_queue))

		# incoming entry with diff rate
		make_stock_entry(item_code=item_code, target=warehouse, qty=1, basic_rate=30)
		sle = get_sle(item_code=item_code, warehouse=warehouse)[0]

		self.assertEqual([[1, 20], [1, 30]], frappe.safe_eval(sle.stock_queue))

		frappe.db.set_default("allow_negative_stock", 0)

	def test_batch_wise_valuation(self):
		item_code = "_Test Batch Wise Valuation Item"
		warehouse = "_Test Warehouse - _TC"

		for d in frappe.get_all("Stock Entry", filters={"item_code": item_code, "docstatus": 1}):
			frappe.get_doc("Stock Entry", d.name).cancel()

		# stock can't be posted on a future date, so the entries before Out 2 are posted yesterday
		yesterday = frappe.utils.add_days(nowdate(), -1)

		def assert_sle(sle, values):
			# expected values are rounded, ledger values have 9 decimals
			for k, v in values.items():
				self.assertAlmostEqual(flt(sle.get(k)), v, places=2)

		# For a spreadsheet view go to
		# https://docs.google.com/spreadsheets/d/10GOG70ZuKPm4pjF8ZpvjniNHmo05i6Gs6jJedhaXKso/edit?usp=sharing

		# In 1
		in1_1 = make_stock_entry(posting_date=yesterday, item_code=item_code, target=warehouse, qty=10, basic_rate=100)
		batch1 = in1_1.items[0].batch_no
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch1,
			voucher_type=in1_1.doctype, voucher_no=in1_1.name)[0], {
			"stock_value_difference": 1000, "batch_stock_value": 1000, "stock_value": 1000,
			"batch_valuation_rate": 100, "valuation_rate": 100,
			"batch_qty_after_transaction": 10, "qty_after_transaction": 10,
		})

		in1_2 = make_stock_entry(posting_date=yesterday, item_code=item_code, target=warehouse, qty=10, basic_rate=80)
		batch2 = in1_2.items[0].batch_no
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch2,
			voucher_type=in1_2.doctype, voucher_no=in1_2.name)[0], {
			"stock_value_difference": 800, "batch_stock_value": 800, "stock_value": 1800,
			"batch_valuation_rate": 80, "valuation_rate": 90,
			"batch_qty_after_transaction": 10, "qty_after_transaction": 20,
		})

		in1_3 = make_stock_entry(posting_date=yesterday, item_code=item_code, target=warehouse, qty=10, basic_rate=120)
		batch3 = in1_3.items[0].batch_no
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch3,
			voucher_type=in1_3.doctype, voucher_no=in1_3.name)[0], {
			"stock_value_difference": 1200, "batch_stock_value": 1200, "stock_value": 3000,
			"batch_valuation_rate": 120, "valuation_rate": 100,
			"batch_qty_after_transaction": 10, "qty_after_transaction": 30,
		})

		# Out 1
		# Batch 2 first then Batch 1!
		out1_2 = make_stock_entry(posting_date=yesterday, item_code=item_code, source=warehouse, batch_no=batch2, qty=5)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch2,
			voucher_type=out1_2.doctype, voucher_no=out1_2.name)[0], {
			"stock_value_difference": -400, "batch_stock_value": 400, "stock_value": 2600,
			"batch_valuation_rate": 80, "valuation_rate": 104,
			"batch_qty_after_transaction": 5, "qty_after_transaction": 25,
		})

		out1_1 = make_stock_entry(posting_date=yesterday, item_code=item_code, source=warehouse, batch_no=batch1, qty=5)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch1,
			voucher_type=out1_1.doctype, voucher_no=out1_1.name)[0], {
			"stock_value_difference": -500, "batch_stock_value": 500, "stock_value": 2100,
			"batch_valuation_rate": 100, "valuation_rate": 105,
			"batch_qty_after_transaction": 5, "qty_after_transaction": 20,
		})

		out1_3 = make_stock_entry(posting_date=yesterday, item_code=item_code, source=warehouse, batch_no=batch3, qty=5)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch3,
			voucher_type=out1_3.doctype, voucher_no=out1_3.name)[0], {
			"stock_value_difference": -600, "batch_stock_value": 600, "stock_value": 1500,
			"batch_valuation_rate": 120, "valuation_rate": 100,
			"batch_qty_after_transaction": 5, "qty_after_transaction": 15,
		})

		# In 2
		in2_1 = make_stock_entry(posting_date=yesterday, item_code=item_code, target=warehouse, qty=5, batch_no=batch1, basic_rate=200)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch1,
			voucher_type=in2_1.doctype, voucher_no=in2_1.name)[0], {
			"stock_value_difference": 1000, "batch_stock_value": 1500, "stock_value": 2500,
			"batch_valuation_rate": 150, "valuation_rate": 125,
			"batch_qty_after_transaction": 10, "qty_after_transaction": 20,
		})

		in2_2 = make_stock_entry(posting_date=yesterday, item_code=item_code, target=warehouse, qty=5, batch_no=batch2, basic_rate=160)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch2,
			voucher_type=in2_2.doctype, voucher_no=in2_2.name)[0], {
			"stock_value_difference": 800, "batch_stock_value": 1200, "stock_value": 3300,
			"batch_valuation_rate": 120, "valuation_rate": 132,
			"batch_qty_after_transaction": 10, "qty_after_transaction": 25,
		})

		in2_3 = make_stock_entry(posting_date=yesterday, item_code=item_code, target=warehouse, qty=5, batch_no=batch3, basic_rate=240)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch3,
			voucher_type=in2_3.doctype, voucher_no=in2_3.name)[0], {
			"stock_value_difference": 1200, "batch_stock_value": 1800, "stock_value": 4500,
			"batch_valuation_rate": 180, "valuation_rate": 150,
			"batch_qty_after_transaction": 10, "qty_after_transaction": 30,
		})

		# Out 2
		posting_datetime = frappe.utils.now_datetime()
		posting_date = posting_datetime.date()
		posting_time = posting_datetime.time()

		out2_1 = make_stock_entry(item_code=item_code, source=warehouse, batch_no=batch1, qty=10,
			posting_date=posting_date, posting_time=posting_time, edit_posting_time=1)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch1,
			voucher_type=out2_1.doctype, voucher_no=out2_1.name)[0], {
			"stock_value_difference": -1500, "batch_stock_value": 0, "stock_value": 3000,
			"batch_valuation_rate": 150, "valuation_rate": 150,
			"batch_qty_after_transaction": 0, "qty_after_transaction": 20,
		})

		out2_2 = make_stock_entry(item_code=item_code, source=warehouse, batch_no=batch2, qty=10,
			posting_date=posting_date, posting_time=posting_time, edit_posting_time=1)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch2,
			voucher_type=out2_2.doctype, voucher_no=out2_2.name)[0], {
			"stock_value_difference": -1200, "batch_stock_value": 0, "stock_value": 1800,
			"batch_valuation_rate": 120, "valuation_rate": 180,
			"batch_qty_after_transaction": 0, "qty_after_transaction": 10,
		})

		out2_3 = make_stock_entry(item_code=item_code, source=warehouse, batch_no=batch3, qty=10,
			posting_date=posting_date, posting_time=posting_time, edit_posting_time=1)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch3,
			voucher_type=out2_3.doctype, voucher_no=out2_3.name)[0], {
			"stock_value_difference": -1800, "batch_stock_value": 0, "stock_value": 0,
			"batch_valuation_rate": 180, "valuation_rate": 180,
			"batch_qty_after_transaction": 0, "qty_after_transaction": 0,
		})

		# In 3 (backdated)
		in3_1 = make_stock_entry(posting_date=yesterday, item_code=item_code, target=warehouse, qty=2, batch_no=batch1, basic_rate=100)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch1,
			voucher_type=in3_1.doctype, voucher_no=in3_1.name)[0], {
			"stock_value_difference": 200, "batch_stock_value": 1700, "stock_value": 4700,
			"batch_valuation_rate": 141.666667, "valuation_rate": 146.875,
			"batch_qty_after_transaction": 12, "qty_after_transaction": 32,
		})

		in3_2 = make_stock_entry(posting_date=yesterday, item_code=item_code, target=warehouse, qty=2, batch_no=batch2, basic_rate=80)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch2,
			voucher_type=in3_2.doctype, voucher_no=in3_2.name)[0], {
			"stock_value_difference": 160, "batch_stock_value": 1360, "stock_value": 4860,
			"batch_valuation_rate": 113.333333, "valuation_rate": 142.941176,
			"batch_qty_after_transaction": 12, "qty_after_transaction": 34,
		})

		in3_3 = make_stock_entry(posting_date=yesterday, item_code=item_code, target=warehouse, qty=2, batch_no=batch3, basic_rate=120)
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch3,
			voucher_type=in3_3.doctype, voucher_no=in3_3.name)[0], {
			"stock_value_difference": 240, "batch_stock_value": 2040, "stock_value": 5100,
			"batch_valuation_rate": 170, "valuation_rate": 141.666667,
			"batch_qty_after_transaction": 12, "qty_after_transaction": 36,
		})

		# Validate reposted SLEs for Out 2
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch1,
			voucher_type=out2_1.doctype, voucher_no=out2_1.name)[0], {
			"stock_value_difference": -1416.67, "batch_stock_value": 283.33, "stock_value": 3683.33,
			"batch_valuation_rate": 141.666667, "valuation_rate": 141.666667,
			"batch_qty_after_transaction": 2, "qty_after_transaction": 26,
		})
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch2,
			voucher_type=out2_2.doctype, voucher_no=out2_2.name)[0], {
			"stock_value_difference": -1133.33, "batch_stock_value": 226.67, "stock_value": 2550,
			"batch_valuation_rate": 113.333333, "valuation_rate": 159.374792,
			"batch_qty_after_transaction": 2, "qty_after_transaction": 16,
		})
		assert_sle(get_sle(item_code=item_code, warehouse=warehouse, batch_no=batch3,
			voucher_type=out2_3.doctype, voucher_no=out2_3.name)[0], {
			"stock_value_difference": -1700, "batch_stock_value": 340, "stock_value": 850,
			"batch_valuation_rate": 170, "valuation_rate": 141.666667,
			"batch_qty_after_transaction": 2, "qty_after_transaction": 6,
		})

	def test_material_receipt_gl_entry(self):
		company = frappe.db.get_value("Warehouse", "Stores - TCP1", "company")

		mr = make_stock_entry(item_code="_Test Item", target="Stores - TCP1", company=company,
			qty=50, basic_rate=100, expense_account="Stock Adjustment - TCP1")

		stock_in_hand_account = get_inventory_account(mr.company, mr.get("items")[0].t_warehouse)
		self.check_stock_ledger_entries("Stock Entry", mr.name,
			[["_Test Item", "Stores - TCP1", 50.0]])

		self.check_gl_entries("Stock Entry", mr.name,
			sorted([
				[stock_in_hand_account, 5000.0, 0.0],
				["Stock Adjustment - TCP1", 0.0, 5000.0],
			]),
		)

		mr.cancel()

		self.assertFalse(frappe.db.sql("""select * from `tabStock Ledger Entry`
			where voucher_type='Stock Entry' and voucher_no=%s""", mr.name))

		self.assertFalse(frappe.db.sql("""select * from `tabGL Entry`
			where voucher_type='Stock Entry' and voucher_no=%s""", mr.name))

	def test_material_issue_gl_entry(self):
		company = frappe.db.get_value("Warehouse", "Stores - TCP1", "company")
		make_stock_entry(item_code="_Test Item", target="Stores - TCP1", company=company,
			qty=50, basic_rate=100, expense_account="Stock Adjustment - TCP1")

		mi = make_stock_entry(item_code="_Test Item", source="Stores - TCP1", company=company,
			qty=40, expense_account="Stock Adjustment - TCP1")

		self.check_stock_ledger_entries("Stock Entry", mi.name,
			[["_Test Item", "Stores - TCP1", -40.0]])

		stock_in_hand_account = get_inventory_account(mi.company, "Stores - TCP1")
		stock_value_diff = abs(frappe.db.get_value("Stock Ledger Entry", {"voucher_type": "Stock Entry",
			"voucher_no": mi.name}, "stock_value_difference"))

		self.check_gl_entries("Stock Entry", mi.name,
			sorted([
				[stock_in_hand_account, 0.0, stock_value_diff],
				["Stock Adjustment - TCP1", stock_value_diff, 0.0],
			]),
		)
		mi.cancel()

		self.assertFalse(frappe.db.sql("""select name from `tabStock Ledger Entry`
			where voucher_type='Stock Entry' and voucher_no=%s""", mi.name))

		self.assertFalse(frappe.db.sql("""select name from `tabGL Entry`
			where voucher_type='Stock Entry' and voucher_no=%s""", mi.name))

	def test_material_transfer_gl_entry(self):
		create_stock_reconciliation(qty=100, rate=100, warehouse="Stores - TCP1",
			company="_Test Company with perpetual inventory", expense_account="Stock Adjustment - TCP1")

		mtn = make_stock_entry(item_code="_Test Item", source="Stores - TCP1",
			target="Finished Goods - TCP1", qty=45)

		self.check_stock_ledger_entries("Stock Entry", mtn.name,
			[["_Test Item", "Stores - TCP1", -45.0], ["_Test Item", "Finished Goods - TCP1", 45.0]])

		stock_in_hand_account = get_inventory_account(mtn.company, mtn.get("items")[0].s_warehouse)

		fixed_asset_account = get_inventory_account(mtn.company, mtn.get("items")[0].t_warehouse)

		if stock_in_hand_account == fixed_asset_account:
			# no gl entry as both source and target warehouse has linked to same account.
			self.assertFalse(frappe.db.sql("""select * from `tabGL Entry`
				where voucher_type='Stock Entry' and voucher_no=%s""", mtn.name))

		else:
			stock_value_diff = abs(frappe.db.get_value("Stock Ledger Entry", {"voucher_type": "Stock Entry",
				"voucher_no": mtn.name, "warehouse": "Stores - TCP1"}, "stock_value_difference"))

			self.check_gl_entries("Stock Entry", mtn.name,
				sorted([
					[stock_in_hand_account, 0.0, stock_value_diff],
					[fixed_asset_account, stock_value_diff, 0.0],
				]),
			)

		mtn.cancel()
		self.assertFalse(frappe.db.sql("""select * from `tabStock Ledger Entry`
			where voucher_type='Stock Entry' and voucher_no=%s""", mtn.name))

		self.assertFalse(frappe.db.sql("""select * from `tabGL Entry`
			where voucher_type='Stock Entry' and voucher_no=%s""", mtn.name))

	def test_repack_no_change_in_valuation(self):
		company = frappe.db.get_value("Warehouse", "_Test Warehouse - _TC", "company")
		set_perpetual_inventory(0, company)

		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=50, basic_rate=100)
		make_stock_entry(item_code="_Test Item Home Desktop 100", target="_Test Warehouse - _TC",
			qty=50, basic_rate=100)

		repack = frappe.copy_doc(test_records[3])
		repack.posting_date = nowdate()
		repack.posting_time = nowtime()
		repack.set_stock_entry_type()
		repack.insert()
		repack.submit()

		self.check_stock_ledger_entries("Stock Entry", repack.name,
			[["_Test Item", "_Test Warehouse - _TC", -50.0],
				["_Test Item Home Desktop 100", "_Test Warehouse - _TC", 1]])

		gl_entries = frappe.db.sql("""select account, debit, credit
			from `tabGL Entry` where voucher_type='Stock Entry' and voucher_no=%s
			order by account desc""", repack.name, as_dict=1)
		self.assertFalse(gl_entries)

		set_perpetual_inventory(0, repack.company)

	def test_expired_batch_is_issued_only_with_an_allowed_type(self):
		from erpnext.stock.doctype.batch.test_batch import make_batch_with_stock

		item_code = make_item("_Test Stock Entry Expired Batch Item", {"has_batch_no": 1, "is_stock_item": 1}).name
		warehouse = "_Test Warehouse - _TC"
		batch_no = make_batch_with_stock(item_code, "_TBS Stock Entry Expired", expiry_date=add_days(nowdate(), -1))
		write_off_type = make_stock_entry_type(self, "_Test SE Write-off", purpose="Material Issue", allow_expired_stock=1)

		for purpose in ("Repack", "Material Consumption for Manufacture"):
			entry = make_stock_entry(item_code=item_code, source=warehouse, qty=1, batch_no=batch_no,
				purpose=purpose, do_not_save=True)
			self.assertRaisesRegex(frappe.ValidationError, "Row #1: .* has expired", entry.validate_batch)

		issue = make_stock_entry(item_code=item_code, source=warehouse, qty=1, batch_no=batch_no, do_not_save=True)
		self.assertEqual(issue.stock_entry_type, "Material Issue")
		self.assertRaisesRegex(frappe.ValidationError, "Row #1: .* has expired", issue.insert)

		issue.stock_entry_type = write_off_type.name
		issue.insert()
		issue.submit()
		self.assertEqual(get_batch_qty(batch_no, warehouse), 4)

		# still moved, e.g. to a scrap warehouse
		transfer = make_stock_entry(item_code=item_code, source=warehouse, target="_Test Warehouse 1 - _TC", qty=1,
			batch_no=batch_no)
		self.assertEqual(transfer.docstatus, 1)

	def test_disabled_batch_is_issued_only_with_an_allowed_type(self):
		from erpnext.stock.doctype.batch.test_batch import make_batch_with_stock

		item_code = make_item("_Test Stock Entry Expired Batch Item", {"has_batch_no": 1, "is_stock_item": 1}).name
		batch_no = make_batch_with_stock(item_code, "_TBS Stock Entry Disabled", disabled=1)
		write_off_type = make_stock_entry_type(self, "_Test SE Write-off", purpose="Material Issue", allow_expired_stock=1)

		issue = make_stock_entry(item_code=item_code, source="_Test Warehouse - _TC", qty=1, batch_no=batch_no,
			do_not_save=True)
		self.assertRaisesRegex(frappe.ValidationError, "Row #1: .* is disabled", issue.insert)

		issue.stock_entry_type = write_off_type.name
		issue.insert()
		issue.submit()
		self.assertEqual(issue.docstatus, 1)

	def test_get_expired_batch_items(self):
		from erpnext.stock.doctype.batch.test_batch import make_batch_with_stock

		item_code = make_item("_Test Stock Entry Expired Batch Item", {"has_batch_no": 1, "is_stock_item": 1}).name
		warehouse = "_Test Warehouse - _TC"
		expired = make_batch_with_stock(item_code, "_TBS Expired", expiry_date=add_days(nowdate(), -1))
		written_off = make_batch_with_stock(item_code, "_TBS Written Off", expiry_date=add_days(nowdate(), -1))
		make_batch_with_stock(item_code, "_TBS Expires Today", expiry_date=nowdate())

		write_off_type = make_stock_entry_type(self, "_Test SE Write-off", purpose="Material Issue", allow_expired_stock=1)
		make_stock_entry(item_code=item_code, source=warehouse, qty=5, batch_no=written_off,
			stock_entry_type=write_off_type.name)

		def get_batches(**filters):
			return [d.batch_no for d in get_expired_batch_items({"item_code": item_code, **filters})]

		self.assertEqual(get_batches(company="_Test Company"), [expired])
		self.assertEqual(get_batches(company="_Test Company 1"), [])
		self.assertEqual(get_batches(item_group="All Item Groups", warehouse=warehouse), [expired])
		self.assertEqual(get_batches(warehouse=["subtree of", "_Test Warehouse 1 - _TC"]), [])
		self.assertEqual(get_batches(brand="_Test Brand"), [])

	def test_expired_batches_dialog_and_rows(self):
		from erpnext.stock.doctype.batch.test_batch import make_batch_with_stock

		item_code = make_item("_Test Stock Entry Expired Batch Item", {"has_batch_no": 1, "is_stock_item": 1}).name
		warehouse, other_warehouse = "_Test Warehouse - _TC", "_Test Warehouse 1 - _TC"
		first = make_batch_with_stock(item_code, "_TBS Expired 1", expiry_date=add_days(nowdate(), -2))
		second = make_batch_with_stock(item_code, "_TBS Expired 2", expiry_date=add_days(nowdate(), -1))
		make_stock_entry(item_code=item_code, source=warehouse, target=other_warehouse, qty=2, batch_no=first)

		filters = {"company": "_Test Company", "item_code": item_code}
		batches = get_expired_batches("Batch", "", "name", 0, 20, filters, as_dict=True)
		self.assertEqual([(d.name, d.warehouse) for d in batches], [
			(first, f"{warehouse}, {other_warehouse}"), (second, warehouse),
		])
		self.assertEqual(len(get_expired_batches("Batch", "expired 2", "name", 0, 20, filters, as_dict=True)), 1)

		write_off_type = make_stock_entry_type(self, "_Test SE Write-off", purpose="Material Issue", allow_expired_stock=1)
		entry = frappe.new_doc("Stock Entry")
		entry.update({"company": "_Test Company", "stock_entry_type": write_off_type.name, "purpose": "Material Issue"})
		entry.append("items", {})
		entry.add_expired_batches(batches=[first], filters={"warehouse": other_warehouse})
		entry.add_expired_batches(batches=[first, second])

		# the warehouse already added isn't repeated
		self.assertEqual([(d.batch_no, d.s_warehouse, d.qty, d.stock_qty) for d in entry.items], [
			(first, other_warehouse, 2, 2), (first, warehouse, 3, 3), (second, warehouse, 5, 5),
		])
		self.assertTrue(all(d.basic_rate and d.expense_account and d.item_name for d in entry.items))
		entry.insert()

	def test_make_expired_stock_write_off(self):
		from erpnext.stock.doctype.batch.test_batch import make_batch_with_stock

		item_code = make_item("_Test Stock Entry Expired Batch Item", {"has_batch_no": 1, "is_stock_item": 1}).name
		filters = {"company": "_Test Company", "item_code": item_code}

		frappe.db.set_value("Stock Entry Type", {"allow_expired_stock": 1}, "disabled", 1)
		self.assertRaisesRegex(frappe.ValidationError, "enable a Stock Entry Type", make_expired_stock_write_off, filters)

		write_off_type = make_stock_entry_type(self, "_Test SE Write-off", purpose="Material Issue", allow_expired_stock=1)
		self.assertRaisesRegex(frappe.ValidationError, "No expired stock", make_expired_stock_write_off, filters)

		batch_no = make_batch_with_stock(item_code, "_TBS Expired", expiry_date=add_days(nowdate(), -1))
		entry = make_expired_stock_write_off(filters)
		self.assertEqual((entry.stock_entry_type, entry.items[0].batch_no), (write_off_type.name, batch_no))
		entry.insert()
		entry.submit()
		self.assertEqual(get_batch_qty(batch_no, "_Test Warehouse - _TC"), 0)

	def test_repack_with_additional_costs(self):
		company = frappe.db.get_value("Warehouse", "Stores - TCP1", "company")

		make_stock_entry(item_code="_Test Item", target="Stores - TCP1", company=company,
			qty=50, basic_rate=100, expense_account="Stock Adjustment - TCP1")

		repack = make_stock_entry(company=company, purpose="Repack", do_not_save=True)
		repack.posting_date = nowdate()
		repack.posting_time = nowtime()

		expenses_included_in_valuation = frappe.get_value("Company", company, "expenses_included_in_valuation")

		items = get_multiple_items()
		repack.items = []
		for item in items:
			repack.append("items", item)

		repack.set("additional_costs", [
			{
				"expense_account": expenses_included_in_valuation,
				"description": "Actual Operating Cost",
				"amount": 1000,
			},
			{
				"expense_account": expenses_included_in_valuation,
				"description": "Additional Operating Cost",
				"amount": 200,
			},
		])

		repack.set_stock_entry_type()
		repack.insert()
		repack.submit()

		stock_in_hand_account = get_inventory_account(repack.company, repack.get("items")[1].t_warehouse)
		rm_stock_value_diff = abs(frappe.db.get_value("Stock Ledger Entry", {"voucher_type": "Stock Entry",
			"voucher_no": repack.name, "item_code": "_Test Item"}, "stock_value_difference"))

		fg_stock_value_diff = abs(frappe.db.get_value("Stock Ledger Entry", {"voucher_type": "Stock Entry",
			"voucher_no": repack.name, "item_code": "_Test Item Home Desktop 100"}, "stock_value_difference"))

		stock_value_diff = flt(fg_stock_value_diff - rm_stock_value_diff, 2)

		self.assertEqual(stock_value_diff, 1200)

		self.check_gl_entries("Stock Entry", repack.name,
			sorted([
				[stock_in_hand_account, 1200, 0.0],
				["Expenses Included In Valuation - TCP1", 0.0, 1200.0],
			]),
		)

	def check_stock_ledger_entries(self, voucher_type, voucher_no, expected_sle):
		expected_sle.sort(key=lambda x: x[1])

		# check stock ledger entries
		sle = frappe.db.sql("""select item_code, warehouse, actual_qty
			from `tabStock Ledger Entry` where voucher_type = %s
			and voucher_no = %s order by item_code, warehouse, actual_qty""",
			(voucher_type, voucher_no), as_list=1)
		self.assertTrue(sle)
		sle.sort(key=lambda x: x[1])

		for i, sle_row in enumerate(sle):
			self.assertEqual(expected_sle[i][0], sle_row[0])
			self.assertEqual(expected_sle[i][1], sle_row[1])
			self.assertEqual(expected_sle[i][2], sle_row[2])

	def check_gl_entries(self, voucher_type, voucher_no, expected_gl_entries):
		expected_gl_entries.sort(key=lambda x: x[0])

		gl_entries = frappe.db.sql("""select account, debit, credit
			from `tabGL Entry` where voucher_type=%s and voucher_no=%s
			order by account asc, debit asc""", (voucher_type, voucher_no), as_list=1)

		self.assertTrue(gl_entries)
		gl_entries.sort(key=lambda x: x[0])
		for i, gle in enumerate(gl_entries):
			self.assertEqual(expected_gl_entries[i][0], gle[0])
			self.assertEqual(expected_gl_entries[i][1], gle[1])
			self.assertEqual(expected_gl_entries[i][2], gle[2])

	def test_serial_no_not_reqd(self):
		se = frappe.copy_doc(test_records[0])
		se.get("items")[0].serial_no = "ABCD"
		se.set_stock_entry_type()
		se.insert()
		assert_raises_and_rollback(self, SerialNoNotRequiredError, se.submit)

	def test_serial_no_reqd(self):
		se = frappe.copy_doc(test_records[0])
		se.get("items")[0].item_code = "_Test Serialized Item"
		se.get("items")[0].qty = 2
		se.get("items")[0].stock_qty = 2
		se.set_stock_entry_type()
		se.insert()
		assert_raises_and_rollback(self, SerialNoRequiredError, se.submit)

	def test_serial_no_qty_more(self):
		se = frappe.copy_doc(test_records[0])
		se.get("items")[0].item_code = "_Test Serialized Item"
		se.get("items")[0].qty = 2
		se.get("items")[0].serial_no = "ABCD\nEFGH\nXYZ"
		se.get("items")[0].stock_qty = 2
		se.set_stock_entry_type()
		se.insert()
		assert_raises_and_rollback(self, SerialNoQtyError, se.submit)

	def test_serial_no_qty_less(self):
		se = frappe.copy_doc(test_records[0])
		se.get("items")[0].item_code = "_Test Serialized Item"
		se.get("items")[0].qty = 2
		se.get("items")[0].serial_no = "ABCD"
		se.get("items")[0].stock_qty = 2
		se.set_stock_entry_type()
		se.insert()
		assert_raises_and_rollback(self, SerialNoQtyError, se.submit)

	def test_serial_no_transfer_in(self):
		se = frappe.copy_doc(test_records[0])
		se.get("items")[0].item_code = "_Test Serialized Item"
		se.get("items")[0].qty = 2
		se.get("items")[0].serial_no = "ABCD\nEFGH"
		se.get("items")[0].stock_qty = 2
		se.set_stock_entry_type()
		se.insert()
		se.submit()

		self.assertTrue(frappe.db.exists("Serial No", "ABCD"))
		self.assertTrue(frappe.db.exists("Serial No", "EFGH"))

		se.cancel()
		self.assertFalse(frappe.db.get_value("Serial No", "ABCD", "warehouse"))

	def test_serial_no_not_exists(self):
		frappe.db.sql("delete from `tabSerial No` where name in ('ABCD', 'EFGH')")
		make_serialized_item(target_warehouse="_Test Warehouse 1 - _TC")
		se = frappe.copy_doc(test_records[0])
		se.purpose = "Material Issue"
		se.get("items")[0].item_code = "_Test Serialized Item With Series"
		se.get("items")[0].qty = 2
		se.get("items")[0].s_warehouse = "_Test Warehouse 1 - _TC"
		se.get("items")[0].t_warehouse = None
		se.get("items")[0].serial_no = "ABCD\nEFGH"
		se.get("items")[0].stock_qty = 2
		se.set_stock_entry_type()
		se.insert()

		assert_raises_and_rollback(self, SerialNoNotExistsError, se.submit)

	def test_serial_duplicate(self):
		se, serial_nos = self.test_serial_by_series()

		se = frappe.copy_doc(test_records[0])
		se.get("items")[0].item_code = "_Test Serialized Item With Series"
		se.get("items")[0].qty = 1
		se.get("items")[0].serial_no = serial_nos[0]
		se.get("items")[0].stock_qty = 1
		se.set_stock_entry_type()
		se.insert()
		# a serial no in stock can't be received again
		assert_raises_and_rollback(self, frappe.ValidationError, se.submit)

	def test_serial_by_series(self):
		se = make_serialized_item()

		serial_nos = get_serial_nos(se.get("items")[0].serial_no)

		self.assertTrue(frappe.db.exists("Serial No", serial_nos[0]))
		self.assertTrue(frappe.db.exists("Serial No", serial_nos[1]))

		return se, serial_nos

	def test_serial_item_error(self):
		se, serial_nos = self.test_serial_by_series()
		if not frappe.db.exists("Serial No", "ABCD"):
			make_serialized_item("_Test Serialized Item", "ABCD\nEFGH")

		se = frappe.copy_doc(test_records[0])
		se.purpose = "Material Transfer"
		se.get("items")[0].item_code = "_Test Serialized Item"
		se.get("items")[0].qty = 1
		se.get("items")[0].stock_qty = 1
		se.get("items")[0].serial_no = serial_nos[0]
		se.get("items")[0].s_warehouse = "_Test Warehouse - _TC"
		se.get("items")[0].t_warehouse = "_Test Warehouse 1 - _TC"
		se.set_stock_entry_type()
		se.insert()
		assert_raises_and_rollback(self, SerialNoItemError, se.submit)

	def test_serial_move(self):
		se = make_serialized_item()
		serial_no = get_serial_nos(se.get("items")[0].serial_no)[0]

		se = frappe.copy_doc(test_records[0])
		se.purpose = "Material Transfer"
		se.get("items")[0].item_code = "_Test Serialized Item With Series"
		se.get("items")[0].qty = 1
		se.get("items")[0].stock_qty = 1
		se.get("items")[0].serial_no = serial_no
		se.get("items")[0].s_warehouse = "_Test Warehouse - _TC"
		se.get("items")[0].t_warehouse = "_Test Warehouse 1 - _TC"
		se.set_stock_entry_type()
		se.insert()
		se.submit()
		self.assertTrue(frappe.db.get_value("Serial No", serial_no, "warehouse"), "_Test Warehouse 1 - _TC")

		se.cancel()
		self.assertTrue(frappe.db.get_value("Serial No", serial_no, "warehouse"), "_Test Warehouse - _TC")

	def test_serial_warehouse_error(self):
		make_serialized_item(target_warehouse="_Test Warehouse 1 - _TC")

		t = make_serialized_item()
		serial_nos = get_serial_nos(t.get("items")[0].serial_no)

		se = frappe.copy_doc(test_records[0])
		se.purpose = "Material Transfer"
		se.get("items")[0].item_code = "_Test Serialized Item With Series"
		se.get("items")[0].qty = 1
		se.get("items")[0].stock_qty = 1
		se.get("items")[0].serial_no = serial_nos[0]
		se.get("items")[0].s_warehouse = "_Test Warehouse 1 - _TC"
		se.get("items")[0].t_warehouse = "_Test Warehouse - _TC"
		se.set_stock_entry_type()
		se.insert()
		# not in the source warehouse
		assert_raises_and_rollback(self, frappe.ValidationError, se.submit)

	def test_serial_cancel(self):
		se, _serial_nos = self.test_serial_by_series()
		se.cancel()

		serial_no = get_serial_nos(se.get("items")[0].serial_no)[0]
		self.assertFalse(frappe.db.get_value("Serial No", serial_no, "warehouse"))

	def test_serial_batch_item_stock_entry(self):
		"""
			Behaviour: 1) Submit Stock Entry (Receipt) with Serial & Batched Item
				2) Cancel same Stock Entry
			Expected Result: 1) Batch is created with Reference in Serial No
				2) Batch is deleted and Serial No is Inactive
		"""
		from erpnext.stock.doctype.batch.batch import get_batch_qty

		item = frappe.db.exists("Item", {"item_name": "Batched and Serialised Item"})
		if not item:
			item = create_item("Batched and Serialised Item")
			item.has_batch_no = 1
			item.create_new_batch = 1
			item.has_serial_no = 1
			item.batch_number_series = "B-BATCH-.##"
			item.serial_no_series = "S-.####"
			item.save()
		else:
			item = frappe.get_doc("Item", {"item_name": "Batched and Serialised Item"})

		se = make_stock_entry(item_code=item.item_code, target="_Test Warehouse - _TC", qty=1, basic_rate=100)
		batch_no = se.items[0].batch_no
		serial_no = get_serial_nos(se.items[0].serial_no)[0]
		batch_qty = get_batch_qty(batch_no, "_Test Warehouse - _TC", item.item_code)

		batch_in_serial_no = frappe.db.get_value("Serial No", serial_no, "batch_no")
		self.assertEqual(batch_in_serial_no, batch_no)

		self.assertEqual(batch_qty, 1)

		se.cancel()

		# auto created batches are unlinked on cancel, not deleted, and the Serial No keeps its batch
		batch_in_serial_no = frappe.db.get_value("Serial No", serial_no, "batch_no")
		self.assertEqual(batch_in_serial_no, batch_no)

		self.assertEqual(frappe.db.get_value("Serial No", serial_no, "status"), "Inactive")
		self.assertTrue(frappe.db.exists("Batch", batch_no))
		self.assertFalse(frappe.db.get_value("Batch", batch_no, "reference_name"))

	def test_serial_batch_item_qty_deduction(self):
		"""
			Behaviour: Create 2 Stock Entries, both adding Serial Nos to same batch
			Expected Result: Cancelling second Stock Entry should make Serial Nos that are, linked to mentioned batch
				and in that transaction only, Inactive.
		"""
		from erpnext.stock.doctype.batch.batch import get_batch_qty

		item = frappe.db.exists("Item", {"item_name": "Batched and Serialised Item"})
		if not item:
			item = create_item("Batched and Serialised Item")
			item.has_batch_no = 1
			item.create_new_batch = 1
			item.has_serial_no = 1
			item.batch_number_series = "B-BATCH-.##"
			item.serial_no_series = "S-.####"
			item.save()
		else:
			item = frappe.get_doc("Item", {"item_name": "Batched and Serialised Item"})

		se1 = make_stock_entry(item_code=item.item_code, target="_Test Warehouse - _TC", qty=1, basic_rate=100)
		batch_no = se1.items[0].batch_no
		serial_no1 = get_serial_nos(se1.items[0].serial_no)[0]

		# Check Source (Origin) Document of Batch
		self.assertEqual(frappe.db.get_value("Batch", batch_no, "reference_name"), se1.name)

		se2 = make_stock_entry(item_code=item.item_code, target="_Test Warehouse - _TC", qty=1, basic_rate=100,
			batch_no=batch_no)
		serial_no2 = get_serial_nos(se2.items[0].serial_no)[0]

		batch_qty = get_batch_qty(batch_no, "_Test Warehouse - _TC", item.item_code)
		self.assertEqual(batch_qty, 2)

		se2.cancel()

		# Check decrease in Batch Qty
		batch_qty = get_batch_qty(batch_no, "_Test Warehouse - _TC", item.item_code)
		self.assertEqual(batch_qty, 1)

		# Check if Serial No from Stock Entry 1 is intact
		self.assertEqual(frappe.db.get_value("Serial No", serial_no1, "batch_no"), batch_no)
		self.assertEqual(frappe.db.get_value("Serial No", serial_no1, "status"), "Active")

		# Check if Serial No from Stock Entry 2 is Inactive, it keeps its batch
		self.assertEqual(frappe.db.get_value("Serial No", serial_no2, "batch_no"), batch_no)
		self.assertEqual(frappe.db.get_value("Serial No", serial_no2, "status"), "Inactive")

	def test_warehouse_company_validation(self):
		company = frappe.db.get_value("Warehouse", "_Test Warehouse 2 - _TC1", "company")
		set_perpetual_inventory(0, company)
		frappe.get_doc("User", "test2@example.com")\
			.add_roles("Sales User", "Sales Manager", "Stock User", "Stock Manager")
		frappe.set_user("test2@example.com")

		from erpnext.stock.utils import InvalidWarehouseCompany
		st1 = frappe.copy_doc(test_records[0])
		st1.get("items")[0].t_warehouse = "_Test Warehouse 2 - _TC1"
		st1.set_stock_entry_type()
		st1.insert()
		self.assertRaises(InvalidWarehouseCompany, st1.submit)

	# permission tests
	def test_warehouse_user(self):
		add_user_permission("Warehouse", "_Test Warehouse 1 - _TC", "test@example.com")
		add_user_permission("Warehouse", "_Test Warehouse 2 - _TC1", "test2@example.com")
		add_user_permission("Company", "_Test Company 1", "test2@example.com")
		test_user = frappe.get_doc("User", "test@example.com")
		test_user.add_roles("Sales User", "Sales Manager", "Stock User")
		test_user.remove_roles("Stock Manager", "System Manager")

		frappe.get_doc("User", "test2@example.com")\
			.add_roles("Sales User", "Sales Manager", "Stock User", "Stock Manager")

		st1 = frappe.copy_doc(test_records[0])
		st1.company = "_Test Company 1"
		set_perpetual_inventory(0, st1.company)
		frappe.set_user("test@example.com")
		st1.get("items")[0].t_warehouse = "_Test Warehouse 2 - _TC1"
		self.assertRaises(frappe.PermissionError, st1.insert)

		test_user.add_roles("System Manager")

		frappe.set_user("test2@example.com")
		st1 = frappe.copy_doc(test_records[0])
		st1.company = "_Test Company 1"
		st1.get("items")[0].t_warehouse = "_Test Warehouse 2 - _TC1"
		st1.get("items")[0].expense_account = "Stock Adjustment - _TC1"
		st1.get("items")[0].cost_center = "Main - _TC1"
		st1.set_stock_entry_type()
		st1.insert()
		st1.submit()

		frappe.set_user("Administrator")
		remove_user_permission("Warehouse", "_Test Warehouse 1 - _TC", "test@example.com")
		remove_user_permission("Warehouse", "_Test Warehouse 2 - _TC1", "test2@example.com")
		remove_user_permission("Company", "_Test Company 1", "test2@example.com")

	def test_stock_is_frozen_with_accounts(self):
		# without accounting entries
		set_perpetual_inventory(0, "_Test Company")
		frozen_date = add_days(nowdate(), -5)
		self.addCleanup(frappe.db.set_value, "Company", "_Test Company", "accounts_frozen_till_date", None)
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", None)

		def make_transfer(posting_date, do_not_submit=False):
			return make_stock_entry(item_code="_Test Item", source="_Test Warehouse - _TC",
				target="_Test Warehouse 1 - _TC", qty=1, posting_date=posting_date, do_not_submit=do_not_submit)

		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=5, basic_rate=100,
			posting_date=add_days(frozen_date, -1))
		transfer = make_transfer(frozen_date)
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": transfer.name}))
		draft = make_transfer(frozen_date, do_not_submit=True)

		frappe.db.set_value("Company", "_Test Company", "accounts_frozen_till_date", frozen_date)
		assert_raises_and_rollback(self, AccountsFrozen, draft.submit)
		assert_raises_and_rollback(self, AccountsFrozen, transfer.cancel)
		make_transfer(add_days(frozen_date, 1))

		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", "Accounts Manager")
		frappe.get_doc("Stock Entry", transfer.name).cancel()

	@change_settings("Manufacturing Settings", {"backflush_raw_materials_based_on": "BOM"})
	def test_work_order(self):
		from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry as _make_stock_entry
		bom_no, bom_operation_cost = frappe.db.get_value("BOM", {"item": "_Test FG Item 2",
			"is_default": 1, "docstatus": 1}, ["name", "base_operating_cost"])

		work_order = frappe.new_doc("Work Order")
		work_order.update({
			"company": "_Test Company",
			"fg_warehouse": "_Test Warehouse 1 - _TC",
			"production_item": "_Test FG Item 2",
			"bom_no": bom_no,
			"qty": 1.0,
			"stock_uom": "_Test UOM",
			"wip_warehouse": "_Test Warehouse - _TC",
		})
		# as the form does when the BOM is selected
		work_order.get_items_and_operations_from_bom()
		work_order.append("additional_costs", {
			"description": "Additional Operating Cost",
			"expense_account": "Expenses Included In Valuation - _TC",
			"rate": 1000,
			"amount": 1000,
		})
		work_order.insert()
		work_order.submit()

		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=50, basic_rate=100)
		make_stock_entry(item_code="_Test Item 2", target="_Test Warehouse - _TC", qty=50, basic_rate=20)

		stock_entry = _make_stock_entry(work_order.name, "Manufacture", 1)

		rm_cost = 0
		for d in stock_entry.get("items"):
			if d.item_code != "_Test FG Item 2":
				rm_cost += flt(d.amount)
		fg_cost = list(filter(lambda x: x.item_code == "_Test FG Item 2", stock_entry.get("items")))[0].amount
		self.assertEqual(fg_cost,
			flt(rm_cost + bom_operation_cost + work_order.additional_operating_cost, 2))

	def test_variant_work_order(self):
		make_item_variant()
		bom_no = frappe.db.get_value("BOM", {"item": "_Test Variant Item",
			"is_default": 1, "docstatus": 1})

		work_order = frappe.new_doc("Work Order")
		work_order.update({
			"company": "_Test Company",
			"fg_warehouse": "_Test Warehouse 1 - _TC",
			"production_item": "_Test Variant Item-S",
			"bom_no": bom_no,
			"qty": 1.0,
			"stock_uom": "_Test UOM",
			"wip_warehouse": "_Test Warehouse - _TC",
			"skip_transfer": 1,
		})
		work_order.insert()
		work_order.submit()

		from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

		stock_entry = frappe.get_doc(make_stock_entry(work_order.name, "Manufacture", 1))
		stock_entry.insert()
		self.assertTrue("_Test Variant Item-S" in [d.item_code for d in stock_entry.items])

	def test_quality_check(self):
		item_code = "_Test Item For QC"
		if not frappe.db.exists("Item", item_code):
			create_item(item_code)

		repack = frappe.copy_doc(test_records[3])
		repack.inspection_required = 1
		for d in repack.items:
			if not d.s_warehouse and d.t_warehouse:
				d.item_code = item_code
				d.qty = 1
				d.uom = "Nos"
				d.stock_uom = "Nos"
				d.basic_rate = 5000

		repack.insert()
		self.assertRaises(frappe.ValidationError, repack.submit)

	@change_settings("Manufacturing Settings", {"backflush_raw_materials_based_on": "BOM"})
	def test_material_consumption(self):
		from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry as _make_stock_entry
		bom_no = frappe.db.get_value("BOM", {"item": "_Test FG Item 2",
			"is_default": 1, "docstatus": 1})

		work_order = frappe.new_doc("Work Order")
		work_order.update({
			"company": "_Test Company",
			"fg_warehouse": "_Test Warehouse 1 - _TC",
			"production_item": "_Test FG Item 2",
			"bom_no": bom_no,
			"qty": 4.0,
			"stock_uom": "_Test UOM",
			"wip_warehouse": "_Test Warehouse - _TC",
			"additional_operating_cost": 1000,
		})
		work_order.insert()
		work_order.submit()

		make_stock_entry(item_code="_Test Serialized Item With Series", target="_Test Warehouse - _TC", qty=50, basic_rate=100)
		make_stock_entry(item_code="_Test Item 2", target="_Test Warehouse - _TC", qty=50, basic_rate=20)

		# the BOM's quantities for 2 units: 1 _Test Item and 3 _Test Item Home Desktop Manufactured, which explodes
		# into 2 _Test Item 2 and 1 _Test Serialized Item With Series
		item_quantity = {
			"_Test Item": 2.0,
			"_Test Item 2": 12.0,
			"_Test Serialized Item With Series": 6.0,
		}

		stock_entry = frappe.get_doc(_make_stock_entry(work_order.name, "Material Consumption for Manufacture", 2))
		for d in stock_entry.get("items"):
			self.assertEqual(item_quantity.get(d.item_code), d.qty)

	def test_customer_provided_parts_se(self):
		create_item("CUST-0987", is_customer_provided_item=1, customer="_Test Customer", is_purchase_item=0)
		se = make_stock_entry(item_code="CUST-0987", purpose="Material Receipt", qty=4, to_warehouse="_Test Warehouse - _TC")
		self.assertEqual(se.get("items")[0].allow_zero_valuation_rate, 1)
		self.assertEqual(se.get("items")[0].amount, 0)

	def test_goods_in_transit(self):
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
		warehouse = "_Test Warehouse FG 1 - _TC"

		if not frappe.db.exists("Warehouse", warehouse):
			create_warehouse("_Test Warehouse FG 1")

		transit_warehouse = set_test_transit_warehouse(self)

		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=60, basic_rate=100)
		outward_entry = make_stock_entry(item_code="_Test Item",
			purpose="Send to Warehouse",
			source="_Test Warehouse - _TC",
			target=transit_warehouse, qty=50, basic_rate=100)

		inward_entry1 = make_stock_in_entry(outward_entry.name)
		inward_entry1.items[0].t_warehouse = warehouse
		inward_entry1.items[0].qty = 25
		inward_entry1.submit()

		doc = frappe.get_doc("Stock Entry", outward_entry.name)
		self.assertEqual(doc.per_transferred, 50)

		# rows of another send can't be received in the same entry
		other_outward_entry = make_stock_entry(item_code="_Test Item",
			purpose="Send to Warehouse",
			source="_Test Warehouse - _TC",
			target=transit_warehouse, qty=10, basic_rate=100)
		mixed_inward_entry = make_stock_in_entry(outward_entry.name)
		mixed_inward_entry.items[0].t_warehouse = warehouse
		other_row = make_stock_in_entry(other_outward_entry.name).items[0]
		other_row.t_warehouse = warehouse
		mixed_inward_entry.append("items", other_row.as_dict(no_default_fields=True))
		self.assertRaises(frappe.MappingMismatchError, mixed_inward_entry.insert)

		inward_entry2 = make_stock_in_entry(outward_entry.name)
		inward_entry2.items[0].t_warehouse = warehouse
		inward_entry2.items[0].qty = 25
		inward_entry2.submit()

		doc = frappe.get_doc("Stock Entry", outward_entry.name)
		self.assertEqual(doc.per_transferred, 100)

	def test_in_transit_qty(self):
		"""Stock sent to a warehouse stays in its projected qty until it is received there"""
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse

		item_code = make_item("_Test In Transit Item", {
			"is_stock_item": 1,
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [{"from_qty": 1, "from_uom": "_Test UOM 1", "to_qty": 5, "to_uom": "_Test UOM"}],
		}).name
		source, target, other = "_Test Warehouse - _TC", "_Test Warehouse FG 1 - _TC", "_Test Warehouse 1 - _TC"
		create_warehouse("_Test Warehouse FG 1")
		transit = set_test_transit_warehouse(self)

		def assert_bin_qty(warehouse, actual_qty, in_transit_qty, projected_qty):
			bin_qty = frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse},
				["actual_qty", "in_transit_qty", "projected_qty"], as_dict=True) or {}
			self.assertEqual(
				[flt(bin_qty.get("actual_qty")), flt(bin_qty.get("in_transit_qty")), flt(bin_qty.get("projected_qty"))],
				[actual_qty, in_transit_qty, projected_qty],
				warehouse,
			)

		make_stock_entry(item_code=item_code, target=source, qty=50, basic_rate=100)

		# sent without a Material Request, 6 x 5 in another UOM
		send = make_stock_entry(item_code=item_code, purpose="Send to Warehouse", source=source, qty=6,
			basic_rate=100, do_not_save=True)
		send.to_warehouse = target
		send.items[0].uom = "_Test UOM 1"
		send.items[0].conversion_factor = 5
		send.insert()
		send.submit()

		assert_bin_qty(source, 20, 0, 20)
		assert_bin_qty(transit, 30, -30, 0)
		assert_bin_qty(target, 0, 30, 30)

		# partly received at the target
		receive1 = make_stock_in_entry(send.name)
		receive1.items[0].qty = 2
		receive1.submit()

		assert_bin_qty(transit, 20, -20, 0)
		assert_bin_qty(target, 10, 20, 30)

		# received in another warehouse: the target no longer expects it
		receive2 = make_stock_in_entry(send.name)
		receive2.items[0].qty = 1
		receive2.items[0].t_warehouse = other
		receive2.submit()

		assert_bin_qty(transit, 15, -15, 0)
		assert_bin_qty(target, 10, 15, 25)

		receive2.cancel()
		assert_bin_qty(transit, 20, -20, 0)
		assert_bin_qty(target, 10, 20, 30)

		receive1.cancel()
		assert_bin_qty(transit, 30, -30, 0)
		assert_bin_qty(target, 0, 30, 30)

		send.reload()
		send.cancel()
		assert_bin_qty(source, 50, 0, 50)
		assert_bin_qty(transit, 0, 0, 0)
		assert_bin_qty(target, 0, 0, 0)

	def test_in_transit_qty_repost(self):
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
		from erpnext.stock.stock_balance import repost_stock

		item_code = make_item("_Test In Transit Repost Item", {"is_stock_item": 1}).name
		target = create_warehouse("_Test Warehouse FG 1")
		transit = set_test_transit_warehouse(self)

		make_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=10, basic_rate=100)
		send = make_stock_entry(item_code=item_code, purpose="Send to Warehouse", source="_Test Warehouse - _TC",
			qty=4, basic_rate=100, do_not_save=True)
		send.to_warehouse = target
		send.insert()
		send.submit()

		frappe.db.set_value("Bin", {"item_code": item_code, "warehouse": ["in", [target, transit]]}, {
			"in_transit_qty": 0, "projected_qty": 0,
		})
		for warehouse in (target, transit):
			repost_stock(item_code, warehouse, only_bin=True)

		self.assertEqual(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": target},
			["in_transit_qty", "projected_qty"]), (4, 4))
		self.assertEqual(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": transit},
			["in_transit_qty", "projected_qty"]), (-4, 0))

	def test_gle_for_opening_stock_entry(self):
		mr = make_stock_entry(item_code="_Test Item", target="Stores - TCP1", company="_Test Company with perpetual inventory", qty=50, basic_rate=100, expense_account="Stock Adjustment - TCP1", is_opening="Yes", do_not_save=True)

		self.assertRaises(OpeningEntryAccountError, mr.save)

		mr.items[0].expense_account = "Temporary Opening - TCP1"

		mr.save()
		mr.submit()

		is_opening = frappe.db.get_value("GL Entry",
			filters={"voucher_type": "Stock Entry", "voucher_no": mr.name}, fieldname="is_opening")
		self.assertEqual(is_opening, "Yes")

	def test_total_basic_amount_zero(self):
		create_item("Basil Leaves")
		se = frappe.get_doc({"doctype": "Stock Entry",
		"purpose": "Material Receipt",
		"stock_entry_type": "Material Receipt",
		"posting_date": nowdate(),
		"company": "_Test Company with perpetual inventory",
		"items": [
			{
				"item_code": "Basil Leaves",
				"description": "Basil Leaves",
				"qty": 1,
				"basic_rate": 0,
				"uom": "Nos",
				"t_warehouse": "Stores - TCP1",
				"allow_zero_valuation_rate": 1,
				"cost_center": "Main - TCP1",
			 },
			 {
				"item_code": "Basil Leaves",
				"description": "Basil Leaves",
				"qty": 2,
				"basic_rate": 0,
				"uom": "Nos",
				"t_warehouse": "Stores - TCP1",
				"allow_zero_valuation_rate": 1,
				"cost_center": "Main - TCP1",
			 },
			 ],
		"additional_costs": [
			{"expense_account": "Miscellaneous Expenses - TCP1",
			"amount": 100,
			"description": "miscellanous"},
			],
		})
		se.insert()
		se.submit()

		# without basic amounts, additional costs are distributed by qty and added to the stock value
		self.check_gl_entries("Stock Entry", se.name,
			sorted([
				["Stock In Hand - TCP1", 100.0, 0.0],
				["Miscellaneous Expenses - TCP1", 0.0, 100.0],
			]),
		)


def set_test_transit_warehouse(test_case):
	"""Sets the company transit warehouse that Send to Warehouse moves stock into, until the test ends"""
	from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse

	transit_warehouse = create_warehouse("_Test Transit Warehouse")
	previous_transit_warehouse = frappe.db.get_value("Company", "_Test Company", "material_transfer_transit_warehouse")
	frappe.db.set_value("Company", "_Test Company", "material_transfer_transit_warehouse", transit_warehouse)
	test_case.addCleanup(frappe.db.set_value, "Company", "_Test Company", "material_transfer_transit_warehouse",
		previous_transit_warehouse)
	return transit_warehouse


class TestStockEntryForkCode(FrappeTestCase):
	"""Covers fork code in Stock Entry: Stock Entry Types, warehouse rules, Work Order rows and backflushing"""

	def setUp(self):
		frappe.db.savepoint("stock_entry_fork_test")
		# cleanups run last in, first out: the caches are cleared after the rollback
		self.addCleanup(frappe.clear_document_cache, "Company", "_Test Company")
		# also forgets the vouchers to repost, which a company without perpetual inventory leaves in the flags
		self.addCleanup(rollback_to_savepoint, "stock_entry_fork_test")

	def test_batch_qty_at_posting_time(self):
		from frappe.utils import add_days

		from erpnext.stock.doctype.batch.test_batch import make_batch_with_stock
		from erpnext.stock.doctype.stock_entry.stock_entry import get_warehouse_details

		warehouse = "_Test Warehouse - _TC"
		item_code = make_item("_Test Stock Entry Batch Qty Item", {"has_batch_no": 1, "is_stock_item": 1}).name
		batch_no = make_batch_with_stock(item_code, "_TBS Stock Entry Batch Qty", qty=10, days_ago=10)
		make_batch_with_stock(item_code, "_TBS Stock Entry Other Batch", qty=7, days_ago=10)
		make_stock_entry(item_code=item_code, target=warehouse, qty=5, basic_rate=10, batch_no=batch_no,
			posting_date=add_days(nowdate(), -2))

		# What the batch held at the entry's posting time
		issue = make_stock_entry(item_code=item_code, source=warehouse, qty=1, batch_no=batch_no,
			posting_date=add_days(nowdate(), -5), do_not_submit=True)
		self.assertEqual((issue.items[0].actual_qty, issue.items[0].actual_batch_qty), (17, 10))

		args = {"item_code": item_code, "warehouse": warehouse, "posting_date": add_days(nowdate(), -5),
			"posting_time": "23:59:59", "qty": -1, "allow_zero_valuation": 1}
		self.assertEqual(get_warehouse_details({**args, "batch_no": batch_no})["actual_batch_qty"], 10)
		self.assertEqual(get_warehouse_details(args)["actual_batch_qty"], 0)

		issue = make_stock_entry(item_code=item_code, source=warehouse, qty=1, batch_no=batch_no, do_not_submit=True)
		self.assertEqual(issue.items[0].actual_batch_qty, 15)

	def test_stock_entry_type_settings(self):
		from erpnext.stock.doctype.stock_entry.stock_entry import get_expense_account, get_item_expense_accounts
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse

		frappe.get_doc({"doctype": "Warehouse Type", "name": "_Test SE Store"}).insert()
		store = create_warehouse("_Test SE Typed Store", {"warehouse_type": "_Test SE Store"})
		receipt_type = make_stock_entry_type(self, "_Test SE Receipt", purpose="Material Receipt",
			posting_date="2025-01-15", customer_provided="Yes", target_warehouse_type="_Test SE Store",
			expense_account="_Test Account Cost for Goods Sold - _TC")

		se = make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=1, basic_rate=100,
			do_not_save=True)
		se.stock_entry_type = receipt_type.name
		se.customer = "_Test Customer"
		self.assertRaisesRegex(frappe.ValidationError, "Target Warehouse must be of type", se.insert)

		se.items[0].t_warehouse = store
		se.insert()
		self.assertEqual(str(se.posting_date), "2025-01-15")
		self.assertEqual(se.customer_provided, 1)
		self.assertEqual(se.items[0].allow_zero_valuation_rate, 1)

		# the type's expense account comes before the company's stock adjustment account
		self.assertEqual(get_expense_account("_Test Company", stock_entry_type=receipt_type.name),
			"_Test Account Cost for Goods Sold - _TC")
		self.assertEqual(get_item_expense_accounts("_Test Company", json.dumps([{"name": "row1"}]), is_opening="No"),
			{"row1": frappe.get_cached_value("Company", "_Test Company", "stock_adjustment_account")})

		issue_type = make_stock_entry_type(self, "_Test SE Issue", purpose="Material Issue", is_opening="No",
			source_warehouse_type="_Test SE Store")
		se = make_stock_entry(item_code="_Test Item", source="_Test Warehouse - _TC", qty=1, do_not_save=True)
		se.stock_entry_type = issue_type.name
		self.assertRaisesRegex(frappe.ValidationError, "Source Warehouse must be of type", se.insert)

	def test_item_validations(self):
		make_item("_Test SE Non Stock Item", {"is_stock_item": 0})
		for item_code, qty, message in [
			("_Test SE Non Stock Item", 1, "is not a stock Item"),
			("_Test Item", -1, "quantity must be positive number"),
			("_Test Item", 0, "Qty is mandatory"),
		]:
			with self.subTest(item_code=item_code, qty=qty):
				se = make_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=qty, basic_rate=100,
					do_not_save=True)
				self.assertRaisesRegex(frappe.ValidationError, message, se.insert)

		se = make_stock_entry(item_code="_Test Serialized Item With Series", source="_Test Warehouse - _TC",
			target="_Test Warehouse 1 - _TC", qty=1, do_not_save=True)
		self.assertRaisesRegex(frappe.MandatoryError, "Please specify Serial No", se.insert)

	def test_warehouse_validations(self):
		se = make_stock_entry(item_code="_Test Item", source="_Test Warehouse - _TC",
			target="_Test Warehouse 1 - _TC", qty=1, do_not_save=True)

		# a row with one warehouse gets the other one from the header
		se.from_warehouse, se.to_warehouse = "_Test Warehouse - _TC", "_Test Warehouse 1 - _TC"
		se.items[0].t_warehouse = None
		se.set_missing_warehouses()
		self.assertEqual(se.items[0].t_warehouse, "_Test Warehouse 1 - _TC")
		se.items[0].s_warehouse = None
		se.set_missing_warehouses()
		self.assertEqual(se.items[0].s_warehouse, "_Test Warehouse - _TC")

		se.from_warehouse = se.to_warehouse = None
		for s_warehouse, t_warehouse, message in [
			(None, "_Test Warehouse 1 - _TC", "Source Warehouse is mandatory"),
			("_Test Warehouse - _TC", None, "Target Warehouse is mandatory"),
			("_Test Warehouse - _TC", "_Test Warehouse - _TC", "Source and Target Warehouse cannot be same"),
		]:
			with self.subTest(message=message):
				se.items[0].s_warehouse, se.items[0].t_warehouse = s_warehouse, t_warehouse
				self.assertRaisesRegex(frappe.ValidationError, message, se.insert)

		frappe.db.set_value("Company", "_Test Company", "material_transfer_transit_warehouse", None)
		se = make_stock_entry(item_code="_Test Item", purpose="Send to Warehouse", source="_Test Warehouse - _TC",
			qty=1, do_not_save=True)
		self.assertRaisesRegex(frappe.ValidationError, "Please set Transit Warehouse", se.insert)

	def test_warehouse_branch_validations(self):
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
		from erpnext.stock.utils import InvalidWarehouseBranch

		for branch in ("_Test Branch", "_Test Branch 2"):
			if not frappe.db.exists("Branch", branch):
				frappe.get_doc({"doctype": "Branch", "branch": branch}).insert()

		own = create_warehouse("_Test Stock Entry Branch Warehouse", {"branch": "_Test Branch"})
		other = create_warehouse("_Test Stock Entry Other Branch Warehouse", {"branch": "_Test Branch 2"})
		transit = set_test_transit_warehouse(self)
		for warehouse in (own, other):
			make_stock_entry(item_code="_Test Item", target=warehouse, qty=10, basic_rate=100)

		def make_branch_entry(purpose, source, target, to_warehouse=None):
			se = make_stock_entry(item_code="_Test Item", purpose=purpose, source=source, target=target, qty=1,
				basic_rate=100, do_not_save=True)
			se.branch = "_Test Branch"
			se.to_warehouse = to_warehouse
			return se

		# A send or an issue belongs to the branch the stock leaves, anything else to the branch receiving it
		for purpose, source, target, to_warehouse, valid in [
			("Material Transfer", other, own, None, True),
			("Material Transfer", own, other, None, False),
			("Material Receipt", None, other, None, False),
			("Material Issue", own, None, None, True),
			("Material Issue", other, None, None, False),
			("Send to Warehouse", own, transit, other, True),
			("Send to Warehouse", other, transit, own, False),
		]:
			with self.subTest(purpose=purpose, source=source, target=target):
				se = make_branch_entry(purpose, source, target, to_warehouse)
				if valid:
					se.insert()
				else:
					self.assertRaises(InvalidWarehouseBranch, se.insert)

		# the receipt of a send belongs to the branch it's sent to
		send = make_branch_entry("Send to Warehouse", own, transit, other)
		send.submit()
		self.assertEqual(make_stock_in_entry(send.name).branch, "_Test Branch 2")

	def test_purpose_validations(self):
		se = make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=1, basic_rate=100,
			do_not_save=True)
		# called directly: inserting would stop first at the links to documents that don't exist
		se.job_card = "_Test Job Card"
		self.assertRaisesRegex(frappe.ValidationError, "type Stock Entry is not allowed", se.validate_purpose)

		se.job_card = None
		se.items[0].packing_slip = "_Test Packing Slip"
		self.assertRaisesRegex(frappe.ValidationError, "against Packing Slip is not allowed", se.validate_packing_slips)

	def test_item_details_and_cost_centers(self):
		se = make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=1, basic_rate=100,
			do_not_save=True)

		details = se.get_item_details(json.dumps({"item_code": "_Test Item", "qty": 2}))
		self.assertEqual(details.qty, 2)
		self.assertEqual(details.expense_account,
			frappe.get_cached_value("Company", "_Test Company", "stock_adjustment_account"))
		self.assertRaisesRegex(frappe.ValidationError, "Item Code not provided", se.get_item_details, {})

		se.append("items", {"item_code": "_Test Item 2", "t_warehouse": "_Test Warehouse - _TC", "qty": 1})
		for i, d in enumerate(se.items):
			d.name = f"row{i}"
			d.cost_center = None
		se.set_item_cost_centers(row=se.items[1].name)
		self.assertFalse(se.items[0].cost_center)
		self.assertTrue(se.items[1].cost_center)
		se.set_item_cost_centers()
		self.assertTrue(se.items[0].cost_center)

	def test_header_cost_center_on_gl_entries(self):
		from erpnext.accounts.doctype.cost_center.test_cost_center import create_cost_center

		company = "_Test Company with perpetual inventory"
		cost_center = "_Test SE Cost Center - TCP1"
		create_cost_center(cost_center_name="_Test SE Cost Center", company=company,
			parent_cost_center="_Test Company with perpetual inventory - TCP1")
		se = make_stock_entry(item_code="_Test Item", target="Stores - TCP1", company=company, qty=1, basic_rate=100,
			expense_account="Stock Adjustment - TCP1", do_not_save=True)
		se.cost_center = cost_center
		se.insert()
		se.submit()

		gl_cost_centers = frappe.get_all("GL Entry", filters={"voucher_type": "Stock Entry", "voucher_no": se.name},
			pluck="cost_center")
		self.assertEqual(len(gl_cost_centers), 2)
		self.assertEqual({d for d in gl_cost_centers if d}, {cost_center})

	def test_material_request_validations(self):
		from erpnext.stock.doctype.material_request.material_request import make_stock_entry as make_mr_stock_entry
		from erpnext.stock.doctype.material_request.test_material_request import make_material_request

		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=5, basic_rate=100)
		mr = make_material_request(material_request_type="Material Issue", qty=2)

		se = frappe.get_doc(make_mr_stock_entry(mr.name))
		se.items[0].item_code = "_Test Item 2"
		self.assertRaisesRegex(frappe.ValidationError, "Item does not match Material Request", se.insert)

		# called directly: submitting would stop first at the link to a cancelled document
		draft_mr = make_material_request(material_request_type="Material Issue", qty=2, do_not_submit=True)
		se.items[0].item_code = "_Test Item"
		se.items[0].material_request = draft_mr.name
		self.assertRaisesRegex(frappe.InvalidStatusError, "is not submitted", se.update_previous_doc_status)

	def test_before_print(self):
		se = make_stock_entry(item_code="_Test Item", source="_Test Warehouse - _TC",
			target="_Test Warehouse 1 - _TC", qty=1, do_not_save=True)
		se.from_warehouse, se.to_warehouse = "_Test Warehouse - _TC", "_Test Warehouse 1 - _TC"
		se.before_print()
		self.assertEqual((se.from_warehouse_name, se.to_warehouse_name), ("_Test Warehouse", "_Test Warehouse 1"))
		self.assertEqual((se.s_warehouses, se.t_warehouses), (["_Test Warehouse"], ["_Test Warehouse 1"]))
		self.assertEqual(se.fg_items, [])

		se.purpose = "Repack"
		se.append("items", {"item_code": "_Test Item 2", "t_warehouse": "_Test Warehouse - _TC", "qty": 1})
		se.before_print()
		self.assertEqual([d.item_code for d in se.fg_items], ["_Test Item 2"])

	def test_work_order_details_need_stock_entry_permission(self):
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_work_order_details, "_Test Work Order")
		frappe.set_user("Administrator")

	def test_work_order_rows_for_rejected_and_reconciled_qty(self):
		from erpnext.manufacturing.doctype.work_order.test_work_order import (
			FG_ITEM,
			FG_WAREHOUSE,
			RM_ITEM,
			WIP_WAREHOUSE,
			make_bom,
			make_packed_test_work_order,
		)

		make_item(FG_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		make_item(RM_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
		if not frappe.db.get_value("BOM", {"item": FG_ITEM, "is_active": 1, "is_default": 1}):
			make_bom(item=FG_ITEM, raw_materials=[RM_ITEM], rate=10)
		make_stock_entry(item_code=RM_ITEM, target=WIP_WAREHOUSE, qty=10, basic_rate=10)
		wo = make_packed_test_work_order(10, produced_qty=10)
		make_stock_entry(item_code=FG_ITEM, target=FG_WAREHOUSE, qty=10, basic_rate=100)

		# called directly: inserting would stop first at the link to a Work Order that doesn't exist
		se = make_stock_entry(item_code=FG_ITEM, source=FG_WAREHOUSE, qty=1, do_not_save=True)
		se.items[0].work_order = "_Test Missing Work Order"
		self.assertRaisesRegex(frappe.ValidationError, "does not exist", se.validate_work_order)

		se.items[0].work_order = wo.name
		se.items[0].item_code = RM_ITEM
		self.assertRaisesRegex(frappe.ValidationError, "does not match with", se.insert)

		# an issue against the Work Order is reconciled qty, a transfer is rejected qty
		se = make_stock_entry(item_code=FG_ITEM, source=FG_WAREHOUSE, qty=2, do_not_save=True)
		se.items[0].work_order = wo.name
		se.submit()
		se = make_stock_entry(item_code=FG_ITEM, source=FG_WAREHOUSE, target="_Test Warehouse 2 - _TC", qty=3,
			do_not_save=True)
		se.items[0].work_order = wo.name
		se.submit()
		self.assertEqual(frappe.db.get_value("Work Order", wo.name, ["reconciled_qty", "rejected_qty"]), (2, 3))

		se = make_stock_entry(item_code=FG_ITEM, source=FG_WAREHOUSE, qty=9, do_not_save=True)
		se.items[0].work_order = wo.name
		self.assertRaisesRegex(frappe.ValidationError, "cannot be greater than maximum quantity", se.submit)

	@change_settings("Manufacturing Settings", {"backflush_raw_materials_based_on": "Material Transferred for Manufacture"})
	def test_consumption_before_manufacture(self):
		from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry as make_wo_stock_entry

		wo = make_consumption_test_work_order("_Test SE Consumption FG", "_Test SE Consumption RM", rm_qty=1)
		submit_wo_stock_entry(wo, "Material Transfer for Manufacture", 10)
		submit_wo_stock_entry(wo, "Material Consumption for Manufacture", 4)

		# the Manufacture entry takes over what was consumed, and backflushes no more for it
		se = submit_wo_stock_entry(wo, "Manufacture", 4)
		self.assertEqual([(d.item_code, d.qty) for d in se.items], [("_Test SE Consumption FG", 4)])
		self.assertEqual([(d.material_item_code, d.qty, d.cost_percentage) for d in se.consumed_materials],
			[("_Test SE Consumption RM", 4, 100)])

		se = frappe.get_doc(make_wo_stock_entry(wo.name, "Manufacture", 6))
		self.assertEqual(sorted((d.item_code, d.qty) for d in se.items),
			[("_Test SE Consumption FG", 6), ("_Test SE Consumption RM", 6)])
		self.assertEqual(se.consumed_materials, [])

	@change_settings("Manufacturing Settings", {"backflush_raw_materials_based_on": "Material Transferred for Manufacture"})
	def test_manufacture_dated_before_its_consumption(self):
		from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry as make_wo_stock_entry

		wo = make_consumption_test_work_order("_Test SE Consumption FG", "_Test SE Consumption RM", rm_qty=1)
		submit_wo_stock_entry(wo, "Material Transfer for Manufacture", 10)
		consumption = submit_wo_stock_entry(wo, "Material Consumption for Manufacture", 4)

		def make_manufacture_entry(posting_date):
			se = frappe.get_doc(make_wo_stock_entry(wo.name, "Manufacture", 4))
			se.set_posting_time = 1
			se.posting_date = posting_date
			se.posting_time = consumption.posting_time
			return se.insert()

		frappe.db.savepoint("early_manufacture")
		se = make_manufacture_entry(add_days(consumption.posting_date, -1))
		self.assertRaisesRegex(frappe.ValidationError, f"cannot be before .*{consumption.name}", se.submit)
		rollback_to_savepoint("early_manufacture")

		# the same time is allowed
		se = make_manufacture_entry(consumption.posting_date)
		se.submit()
		self.assertEqual(se.docstatus, 1)

	def test_one_consumption_entry_per_job_card(self):
		from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry as make_wo_stock_entry

		wo = make_consumption_test_work_order("_Test SE Consumption FG", "_Test SE Consumption RM", rm_qty=1)
		submit_wo_stock_entry(wo, "Material Transfer for Manufacture", 10)
		job_card = frappe.get_doc({"doctype": "Job Card", "work_order": wo.name, "company": "_Test Company"})
		job_card.name = frappe.generate_hash(length=10)
		job_card.db_insert()

		def make_consumption_entry():
			se = frappe.get_doc(make_wo_stock_entry(wo.name, "Material Consumption for Manufacture", 2))
			se.job_card = job_card.name
			return se

		se = make_consumption_entry()
		se.insert()
		self.assertRaisesRegex(frappe.ValidationError, "already exists for Job Card", make_consumption_entry().insert)

		# A duplicate isn't for the Job Card, so it's the Work Order's
		self.assertIsNone(frappe.copy_doc(se, ignore_no_copy=False).job_card)

		# Once cancelled, the entry can be amended
		se.submit()
		se.cancel()
		amended = frappe.copy_doc(se)
		amended.update({"docstatus": 0, "amended_from": se.name})
		amended.insert()
		self.assertEqual(amended.job_card, job_card.name)

	def test_consumption_qty_follows_bom(self):
		# 2 raw materials per finished good
		wo = make_consumption_test_work_order("_Test SE Consumption FG 2", "_Test SE Consumption RM 2", rm_qty=2)
		submit_wo_stock_entry(wo, "Material Transfer for Manufacture", 10)

		for qty, consumed_qty in [(4, 8), (3, 6)]:
			se = submit_wo_stock_entry(wo, "Material Consumption for Manufacture", qty)
			self.assertEqual([(d.item_code, d.qty) for d in se.items], [("_Test SE Consumption RM 2", consumed_qty)])

		# The Manufacture entry takes the rest
		se = submit_wo_stock_entry(wo, "Manufacture", 10)
		self.assertEqual([(d.item_code, d.qty) for d in se.items if d.s_warehouse], [("_Test SE Consumption RM 2", 6)])

	@change_settings("Manufacturing Settings", {"backflush_raw_materials_based_on": "BOM"})
	def test_alternative_item_from_work_order(self):
		from erpnext.manufacturing.doctype.work_order.test_work_order import make_wo_order_test_record
		from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry as make_wo_stock_entry
		from erpnext.stock.doctype.item_alternative.test_item_alternative import make_items

		make_items()
		wo = make_wo_order_test_record(production_item="Test Finished Goods - A", qty=5,
			source_warehouse="_Test Warehouse - _TC", wip_warehouse="Test Supplier Warehouse - _TC", do_not_submit=True)
		for d in wo.required_items:
			if d.item_code == "Test FG A RW 1":
				d.item_code = "Alternate Item For A RW 1"
				d.original_item = "Test FG A RW 1"
		wo.save()
		wo.submit()

		se = frappe.get_doc(make_wo_stock_entry(wo.name, "Manufacture", 5))
		self.assertEqual(sorted(d.item_code for d in se.items),
			["Alternate Item For A RW 1", "Test FG A RW 2", "Test Finished Goods - A"])

	def test_used_alternative_items_with_a_quote_in_the_name(self):
		from erpnext.stock.doctype.stock_entry.stock_entry import get_used_alternative_items

		self.assertEqual(get_used_alternative_items(work_order="WO-O'Brien"), {})
		self.assertEqual(get_used_alternative_items(purchase_order="PO-O'Brien"), {})


def make_consumption_test_work_order(fg_item, rm_item, rm_qty):
	from erpnext.manufacturing.doctype.work_order.test_work_order import make_bom, make_wo_order_test_record

	make_item(fg_item, {"is_stock_item": 1, "stock_uom": "Nos"})
	make_item(rm_item, {"is_stock_item": 1, "stock_uom": "Nos"})
	bom = make_bom(item=fg_item, raw_materials=[rm_item], rm_qty=rm_qty, rate=10).name
	make_stock_entry(item_code=rm_item, target="_Test Warehouse 2 - _TC", qty=100, basic_rate=10)

	wo = make_wo_order_test_record(production_item=fg_item, bom_no=bom, qty=10, stock_uom="Nos",
		source_warehouse="_Test Warehouse 2 - _TC", do_not_submit=True)
	wo.allow_material_consumption = 1
	wo.submit()
	return wo


def submit_wo_stock_entry(wo, purpose, qty):
	from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry as make_wo_stock_entry

	se = frappe.get_doc(make_wo_stock_entry(wo.name, purpose, qty))
	se.insert()
	se.submit()
	return se


def make_serialized_item(item_code=None, serial_no=None, target_warehouse=None):
	se = frappe.copy_doc(test_records[0])
	se.get("items")[0].item_code = item_code or "_Test Serialized Item With Series"
	se.get("items")[0].serial_no = serial_no
	se.get("items")[0].qty = 2
	se.get("items")[0].stock_qty = 2

	if target_warehouse:
		se.get("items")[0].t_warehouse = target_warehouse

	se.set_stock_entry_type()
	se.insert()
	se.submit()
	return se


def get_qty_after_transaction(**args):
	args = frappe._dict(args)
	last_sle = get_previous_sle({
		"item_code": args.item_code or "_Test Item",
		"warehouse": args.warehouse or "_Test Warehouse - _TC",
		"posting_date": args.posting_date or nowdate(),
		"posting_time": args.posting_time or nowtime(),
	})
	return flt(last_sle.get("qty_after_transaction"))


def get_multiple_items():
	return [
			{
				"conversion_factor": 1.0,
				"cost_center": "Main - TCP1",
				"doctype": "Stock Entry Detail",
				"expense_account": "Stock Adjustment - TCP1",
				"basic_rate": 100,
				"item_code": "_Test Item",
				"qty": 50.0,
				"s_warehouse": "Stores - TCP1",
				"stock_uom": "_Test UOM",
				"stock_qty": 50.0,
				"uom": "_Test UOM",
			},
			{
				"conversion_factor": 1.0,
				"cost_center": "Main - TCP1",
				"doctype": "Stock Entry Detail",
				"expense_account": "Stock Adjustment - TCP1",
				"basic_rate": 5000,
				"item_code": "_Test Item Home Desktop 100",
				"qty": 1,
				"stock_uom": "_Test UOM 1",
				"t_warehouse": "Stores - TCP1",
				"stock_qty": 1,
				"uom": "_Test UOM 1",
			},
		]


test_records = frappe.get_test_records("Stock Entry")
