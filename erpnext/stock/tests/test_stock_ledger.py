from collections import Counter
from unittest.mock import patch

import frappe
from frappe.model.rename_doc import rename_doc
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, cint, flt, formatdate, now, nowdate

from erpnext.accounts.doctype.accounting_period.test_accounting_period import create_accounting_period
from erpnext.accounts.doctype.gl_entry.gl_entry import AccountsFrozen, ClosedAccountingPeriod
from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import make_debit_note
from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import (
	make_purchase_invoice as create_purchase_invoice,
)
from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return as make_sales_invoice_return
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.doctype.sales_invoice_item.sales_invoice_item import SalesInvoiceItem
from erpnext.controllers import stock_controller
from erpnext.manufacturing.doctype.production_plan.test_production_plan import make_bom
from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
from erpnext.stock.doctype.delivery_note.delivery_note import DeliveryNote, make_sales_invoice, make_sales_return
from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.landed_cost_voucher.test_landed_cost_voucher import submit_landed_cost_voucher
from erpnext.stock.doctype.packing_slip.packing_slip import make_delivery_note as make_delivery_note_from_packing_slip
from erpnext.stock.doctype.packing_slip.packing_slip import make_stock_entry as make_stock_entry_from_packing_slip
from erpnext.stock.doctype.packing_slip.packing_slip import make_unpack_packing_slip
from erpnext.stock.doctype.packing_slip.test_packing_slip import (
	PACKED_ITEM,
	PACKED_WAREHOUSE,
	PACKING_MATERIAL,
	SOURCE_WAREHOUSE,
	create_packing_slip,
	make_test_packing_items,
)
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_invoice, make_purchase_return
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.doctype.stock_ledger_entry_dependency.stock_ledger_entry_dependency import is_dependency_source
from erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation import create_stock_reconciliation
from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
from erpnext.stock.stock_balance import get_last_sle, repost_stock
from erpnext.stock.stock_ledger import (
	BinRepost,
	NegativeStockError,
	StockLedgerRepost,
	get_allow_negative_stock,
	get_previous_sle,
	get_stock_ledger_entries,
	get_valuation_rate,
)
from erpnext.stock.utils import get_incoming_rate, get_unpacked_balance_qty
from erpnext.tests.utils import assert_raises_and_rollback, rollback_to_savepoint

WAREHOUSE = "_Test Warehouse - _TC"
WAREHOUSE_2 = "_Test Warehouse 1 - _TC"
WAREHOUSE_3 = "_Test Warehouse 2 - _TC"

# a company with perpetual inventory, for GL Entries
PERPETUAL_COMPANY = "_Test Company with perpetual inventory"
PERPETUAL_WAREHOUSE = "Stores - TCP1"
PERPETUAL_WAREHOUSE_2 = "Finished Goods - TCP1"
STOCK_ACCOUNT = "Stock In Hand - TCP1"
STOCK_ADJUSTMENT_ACCOUNT = "Stock Adjustment - TCP1"


class TestStockLedger(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("stock_ledger_test")
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)
		self.item_code = make_item("_Test Stock Ledger Item", {
			"is_stock_item": 1,
			"valuation_method": "Moving Average",
		}).name
		self.fifo_item_code = make_item("_Test Stock Ledger FIFO Item", {
			"is_stock_item": 1,
			"valuation_method": "FIFO",
		}).name
		self.serial_item_code = make_item("_Test Stock Ledger Serial Item", {
			"is_stock_item": 1,
			"has_serial_no": 1,
			"valuation_method": "Moving Average",
		}).name
		# batch items without serial nos are valued per batch
		self.batch_item_code = make_item("_Test Stock Ledger Batch Item", {
			"is_stock_item": 1,
			"has_batch_no": 1,
			"create_new_batch": 1,
			"valuation_method": "Moving Average",
		}).name

		# stock can't be posted on a future date
		self.day1 = add_days(nowdate(), -3)
		self.day2 = add_days(nowdate(), -2)

	def tearDown(self):
		rollback_to_savepoint("stock_ledger_test")

	def receive(self, qty, rate, posting_date, posting_time, item_code=None, warehouse=WAREHOUSE, **kwargs):
		return make_stock_entry(item_code=item_code or self.item_code, target=warehouse, qty=qty, basic_rate=rate,
			posting_date=posting_date, posting_time=posting_time, **kwargs)

	def issue(self, qty, posting_date, posting_time, item_code=None, warehouse=WAREHOUSE, **kwargs):
		return make_stock_entry(item_code=item_code or self.item_code, source=warehouse, qty=qty,
			posting_date=posting_date, posting_time=posting_time, **kwargs)

	def repack(self, rows, posting_date, posting_time, company="_Test Company"):
		stock_entry = frappe.new_doc("Stock Entry")
		stock_entry.purpose = "Repack"
		stock_entry.company = company
		stock_entry.set_posting_time = 1
		stock_entry.posting_date = posting_date
		stock_entry.posting_time = posting_time
		for row in rows:
			stock_entry.append("items", {
				"conversion_factor": 1,
				"cost_center": "_Test Cost Center - _TC",
				"expense_account": "Stock Adjustment - _TC",
				**row,
			})

		stock_entry.set_stock_entry_type()
		stock_entry.insert()
		stock_entry.submit()
		return stock_entry

	def transfer(self, qty, posting_date, posting_time, item_code=None, source=WAREHOUSE, target=WAREHOUSE_2, **kwargs):
		return make_stock_entry(item_code=item_code or self.item_code, source=source, target=target, qty=qty,
			posting_date=posting_date, posting_time=posting_time, **kwargs)

	def make_same_timestamp_entries(self):
		return [
			self.receive(10, 100, self.day1, "10:00:00"),
			self.receive(5, 130, self.day1, "10:00:00"),
			self.issue(3, self.day1, "10:00:00"),
		]

	def get_ledger(self, voucher, warehouse=None, voucher_detail_no=None):
		filters = {"voucher_type": voucher.doctype, "voucher_no": voucher.name, "is_cancelled": "No"}
		if warehouse:
			filters["warehouse"] = warehouse
		if voucher_detail_no:
			filters["voucher_detail_no"] = voucher_detail_no

		return frappe.db.get_value("Stock Ledger Entry", filters, [
			"name", "creation", "actual_qty", "qty_after_transaction", "valuation_rate", "stock_value",
			"stock_value_difference", "incoming_rate", "batch_qty_after_transaction", "batch_valuation_rate",
			"batch_stock_value", "packed_qty_after_transaction",
		], as_dict=1)

	def assert_ledger(self, voucher, qty_after_transaction, valuation_rate, stock_value, warehouse=None,
			voucher_detail_no=None):
		sle = self.get_ledger(voucher, warehouse=warehouse, voucher_detail_no=voucher_detail_no)
		self.assertEqual(flt(sle.qty_after_transaction), qty_after_transaction)
		self.assertAlmostEqual(flt(sle.valuation_rate), valuation_rate, places=2)
		self.assertAlmostEqual(flt(sle.stock_value), stock_value, places=2)

	def assert_bin_qty(self, qty, item_code=None, warehouse=WAREHOUSE):
		actual_qty = frappe.db.get_value("Bin", {"item_code": item_code or self.item_code, "warehouse": warehouse},
			"actual_qty")
		self.assertEqual(flt(actual_qty), qty)

	def assert_bin_packed_qty(self, qty, item_code=None, warehouse=WAREHOUSE):
		item_code = item_code or self.item_code
		packed_qty = frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "packed_qty")
		ledger_packed_qty = frappe.db.sql("""
			select sum(actual_qty) from `tabStock Ledger Entry`
			where item_code = %s and warehouse = %s and ifnull(packing_slip, '') != '' and is_cancelled = 'No'
		""", (item_code, warehouse))[0][0]

		self.assertEqual(flt(ledger_packed_qty), qty)
		self.assertEqual(flt(packed_qty), qty)
		self.assertEqual(flt(get_last_sle(item_code, warehouse).total_packed_qty_after_transaction), qty)

	def get_gl_balances(self, voucher):
		gl_entries = frappe.get_all("GL Entry", filters={
			"voucher_type": voucher.doctype,
			"voucher_no": voucher.name,
		}, fields=["account", "debit", "credit"])

		balances = {}
		for gle in gl_entries:
			balances[gle.account] = flt(balances.get(gle.account, 0) + flt(gle.debit) - flt(gle.credit), 2)
		return balances

	def assert_issue_value(self, issue, value):
		# stock credit and stock adjustment debit, in both the ledger and the GL
		self.assertAlmostEqual(flt(self.get_ledger(issue).stock_value_difference), -value, places=2)
		self.assertEqual(self.get_gl_balances(issue), {STOCK_ACCOUNT: -value, STOCK_ADJUSTMENT_ACCOUNT: value})

	def make_perpetual_receipt(self, qty, rate, item_code=None, **kwargs):
		return make_purchase_receipt(company=PERPETUAL_COMPANY, warehouse=PERPETUAL_WAREHOUSE,
			supplier_warehouse="Work In Progress - TCP1", item_code=item_code or self.item_code, qty=qty, rate=rate,
			posting_date=self.day1, posting_time="10:00:00", **kwargs)

	def test_same_timestamp_entries_follow_creation_order(self):
		in1, in2, out = self.make_same_timestamp_entries()

		self.assert_ledger(in1, 10, 100, 1000)
		self.assert_ledger(in2, 15, 110, 1650)
		self.assert_ledger(out, 12, 110, 1320)
		self.assert_bin_qty(12)

	def test_cancel_entry_between_same_timestamp_entries(self):
		# cancelling one of several entries at the same date and time used to skip an entry when reposting
		in1, in2, out = self.make_same_timestamp_entries()

		in2.cancel()

		self.assert_ledger(in1, 10, 100, 1000)
		self.assert_ledger(out, 7, 100, 700)
		self.assert_bin_qty(7)

	def test_cancel_first_of_same_timestamp_entries(self):
		in1, in2, out = self.make_same_timestamp_entries()

		in1.cancel()

		self.assert_ledger(in2, 5, 130, 650)
		self.assert_ledger(out, 2, 130, 260)
		self.assert_bin_qty(2)

	def test_backdated_entry_reposts_later_entries(self):
		in1 = self.receive(10, 100, self.day1, "10:00:00")
		out = self.issue(4, self.day2, "10:00:00")
		self.assert_ledger(out, 6, 100, 600)

		in2 = self.receive(10, 200, self.day1, "11:00:00")

		self.assert_ledger(in1, 10, 100, 1000)
		self.assert_ledger(in2, 20, 150, 3000)
		self.assert_ledger(out, 16, 150, 2400)
		self.assert_bin_qty(16)

		in2.cancel()

		self.assert_ledger(out, 6, 100, 600)
		self.assert_bin_qty(6)

	def test_transfer_rate_follows_backdated_change_at_source(self):
		self.receive(10, 100, self.day1, "10:00:00")
		transfer = self.transfer(4, self.day2, "10:00:00")
		out = self.issue(1, self.day2, "11:00:00", warehouse=WAREHOUSE_2)

		self.assertAlmostEqual(flt(self.get_ledger(transfer, warehouse=WAREHOUSE_2).incoming_rate), 100, places=2)
		self.assert_ledger(out, 3, 100, 300)

		# the transfer's incoming rate depends on its outgoing value, so later entries in the target are reposted too
		backdated = self.receive(10, 200, self.day1, "11:00:00")

		self.assert_ledger(transfer, 16, 150, 2400, warehouse=WAREHOUSE)
		self.assertAlmostEqual(flt(self.get_ledger(transfer, warehouse=WAREHOUSE_2).incoming_rate), 150, places=2)
		self.assert_ledger(out, 3, 150, 450)

		backdated.cancel()

		self.assertAlmostEqual(flt(self.get_ledger(transfer, warehouse=WAREHOUSE_2).incoming_rate), 100, places=2)
		self.assert_ledger(out, 3, 100, 300)
		self.assert_bin_qty(3, warehouse=WAREHOUSE_2)

	def test_rows_for_same_item_and_warehouse_in_one_voucher(self):
		stock_entry = make_stock_entry(item_code=self.item_code, target=WAREHOUSE, qty=5, basic_rate=100,
			posting_date=self.day1, posting_time="10:00:00", do_not_save=True)
		row = stock_entry.append("items", stock_entry.items[0].as_dict(no_default_fields=True))
		row.basic_rate = 200
		stock_entry.insert()
		stock_entry.submit()

		self.assert_ledger(stock_entry, 5, 100, 500, voucher_detail_no=stock_entry.items[0].name)
		self.assert_ledger(stock_entry, 10, 150, 1500, voucher_detail_no=stock_entry.items[1].name)
		self.assert_bin_qty(10)

	def test_issue_all_stock(self):
		self.receive(10, 100, self.day1, "10:00:00")
		out = self.issue(10, self.day1, "10:00:00")

		self.assert_ledger(out, 0, 100, 0)
		self.assert_bin_qty(0)

	def test_issue_more_than_stock(self):
		self.receive(10, 100, self.day1, "10:00:00")

		assert_raises_and_rollback(self, NegativeStockError, self.issue, 11, self.day1, "10:00:00")
		self.assert_bin_qty(10)

	def test_backdated_issue_that_makes_later_stock_negative(self):
		self.receive(10, 100, self.day1, "10:00:00")
		out = self.issue(8, self.day2, "10:00:00")

		# 5 are available on day 1, but the later issue would leave -3
		assert_raises_and_rollback(self, NegativeStockError, self.issue, 5, self.day1, "11:00:00")
		self.assert_ledger(out, 2, 100, 200)
		self.assert_bin_qty(2)

	def test_serial_no_outgoing_value_is_its_incoming_value(self):
		self.receive(1, 100, self.day1, "10:00:00", item_code=self.serial_item_code, serial_no="_TSLE-SR-1")
		self.receive(1, 200, self.day1, "10:00:00", item_code=self.serial_item_code, serial_no="_TSLE-SR-2")

		out = self.issue(1, self.day2, "10:00:00", item_code=self.serial_item_code, serial_no="_TSLE-SR-2")
		sle = self.get_ledger(out)
		self.assertAlmostEqual(flt(sle.stock_value_difference), -200, places=2)
		self.assert_ledger(out, 1, 100, 100)

		# in another warehouse, the value it was transferred in at
		transfer = self.transfer(1, self.day2, "11:00:00", item_code=self.serial_item_code, serial_no="_TSLE-SR-1")
		self.assertAlmostEqual(flt(self.get_ledger(transfer, warehouse=WAREHOUSE_2).incoming_rate), 100, places=2)

		out2 = self.issue(1, self.day2, "12:00:00", item_code=self.serial_item_code, serial_no="_TSLE-SR-1",
			warehouse=WAREHOUSE_2)
		self.assertAlmostEqual(flt(self.get_ledger(out2).stock_value_difference), -100, places=2)

	def test_batch_wise_valuation_at_same_timestamp(self):
		in1 = self.receive(10, 100, self.day1, "10:00:00", item_code=self.batch_item_code)
		in2 = self.receive(10, 200, self.day1, "10:00:00", item_code=self.batch_item_code)
		out = self.issue(5, self.day1, "10:00:00", item_code=self.batch_item_code, batch_no=in1.items[0].batch_no)

		sle = self.get_ledger(out)
		self.assertEqual(flt(sle.batch_qty_after_transaction), 5)
		self.assertAlmostEqual(flt(sle.batch_valuation_rate), 100, places=2)
		self.assertAlmostEqual(flt(sle.batch_stock_value), 500, places=2)
		self.assertAlmostEqual(flt(sle.stock_value_difference), -500, places=2)
		self.assert_ledger(out, 15, 166.67, 2500)

		in2.cancel()

		sle = self.get_ledger(out)
		self.assertEqual(flt(sle.batch_qty_after_transaction), 5)
		self.assertAlmostEqual(flt(sle.batch_stock_value), 500, places=2)
		self.assert_ledger(out, 5, 100, 500)
		self.assert_bin_qty(5, item_code=self.batch_item_code)

	def test_stock_reconciliation_reset_rate_after_backdated_entry(self):
		self.receive(10, 100, self.day1, "10:00:00")
		reconciliation = create_stock_reconciliation(item_code=self.item_code, warehouse=WAREHOUSE, qty=10, rate=150,
			posting_date=self.day2, posting_time="10:00:00")
		out = self.issue(2, self.day2, "11:00:00")

		self.assert_ledger(reconciliation, 10, 150, 1500)
		self.assert_ledger(out, 8, 150, 1200)

		# the reconciliation still sets the qty and rate it was made with
		self.receive(5, 100, self.day1, "11:00:00")

		self.assert_ledger(reconciliation, 10, 150, 1500)
		self.assertEqual(flt(self.get_ledger(reconciliation).actual_qty), -5)
		self.assert_ledger(out, 8, 150, 1200)
		self.assert_bin_qty(8)

	def test_valuation_rate_fallbacks(self):
		self.receive(10, 100, self.day1, "10:00:00")
		in2 = self.receive(10, 200, self.day2, "10:00:00")

		def valuation_rate(warehouse=WAREHOUSE, posting_date=None, voucher_no="_Test Voucher", item_code=None):
			return flt(get_valuation_rate(item_code or self.item_code, warehouse, "Stock Entry", voucher_no,
				company="_Test Company", posting_date=posting_date, posting_time="23:00:00" if posting_date else None))

		# as of the posting date
		self.assertAlmostEqual(valuation_rate(posting_date=self.day1), 100, places=2)
		self.assertAlmostEqual(valuation_rate(posting_date=self.day2), 150, places=2)

		# not the voucher's own entry
		self.assertAlmostEqual(valuation_rate(posting_date=self.day2, voucher_no=in2.name), 100, places=2)

		# no entries in the warehouse: the last entry in any warehouse, or without a date, the average of all bins
		self.assertAlmostEqual(valuation_rate(WAREHOUSE_2, posting_date=self.day1), 100, places=2)
		self.assertAlmostEqual(valuation_rate(WAREHOUSE_2), 150, places=2)

		# no entries at all: the Item's valuation rate
		item_code = make_item("_Test Stock Ledger Item Without Stock", {"is_stock_item": 1, "valuation_rate": 55}).name
		self.assertAlmostEqual(valuation_rate(posting_date=self.day2, item_code=item_code), 55, places=2)

		# unprocessed entries are skipped
		frappe.db.set_value("Stock Ledger Entry", self.get_ledger(in2).name, "is_processed", 0)
		self.assertAlmostEqual(valuation_rate(posting_date=self.day2), 100, places=2)

	def test_packed_qty_is_kept_per_packing_slip(self):
		make_test_packing_items()
		make_stock_entry(item_code=PACKED_ITEM, target=SOURCE_WAREHOUSE, qty=20, basic_rate=100)
		make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=2, basic_rate=10)
		unpacked_qty = get_unpacked_balance_qty(PACKED_ITEM, PACKED_WAREHOUSE)

		ps1 = create_packing_slip(qty=3)
		ps2 = create_packing_slip(qty=4)

		self.assertEqual(flt(self.get_ledger(ps1, warehouse=PACKED_WAREHOUSE).packed_qty_after_transaction), 3)
		self.assertEqual(flt(self.get_ledger(ps2, warehouse=PACKED_WAREHOUSE).packed_qty_after_transaction), 4)
		self.assertEqual(get_unpacked_balance_qty(PACKED_ITEM, PACKED_WAREHOUSE), unpacked_qty)

		ps1.cancel()

		self.assertEqual(flt(self.get_ledger(ps2, warehouse=PACKED_WAREHOUSE).packed_qty_after_transaction), 4)
		self.assertEqual(get_unpacked_balance_qty(PACKED_ITEM, PACKED_WAREHOUSE), unpacked_qty)

	def test_bin_packed_qty_follows_ledger(self):
		make_test_packing_items()
		make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=2, basic_rate=10)
		self.receive(10, 100, self.day1, "10:00:00", warehouse=SOURCE_WAREHOUSE)

		ps1 = create_packing_slip(items=[{"item_code": self.item_code, "qty": 3}])
		ps2 = create_packing_slip(items=[{"item_code": self.item_code, "qty": 4}])
		self.assert_bin_packed_qty(0, warehouse=SOURCE_WAREHOUSE)
		self.assert_bin_packed_qty(7, warehouse=PACKED_WAREHOUSE)

		# Loose stock received before the packing replays the packages' entries
		self.receive(5, 100, self.day2, "10:00:00", warehouse=PACKED_WAREHOUSE)
		self.assert_bin_qty(12, warehouse=PACKED_WAREHOUSE)
		self.assert_bin_packed_qty(7, warehouse=PACKED_WAREHOUSE)

		# Moving a package touches only packed stock, at both warehouses
		ste = make_stock_entry_from_packing_slip(ps2.name, frappe.get_doc({
			"doctype": "Stock Entry",
			"company": "_Test Company",
			"purpose": "Material Transfer",
			"stock_entry_type": "Material Transfer",
			"to_warehouse": SOURCE_WAREHOUSE,
		}))
		ste.insert()
		ste.submit()
		self.assert_bin_packed_qty(4, warehouse=SOURCE_WAREHOUSE)
		self.assert_bin_packed_qty(3, warehouse=PACKED_WAREHOUSE)

		unpack = make_unpack_packing_slip(ps1.name)
		unpack.insert()
		unpack.submit()
		self.assert_bin_packed_qty(0, warehouse=PACKED_WAREHOUSE)

		unpack.cancel()
		ste.cancel()
		self.assert_bin_packed_qty(0, warehouse=SOURCE_WAREHOUSE)
		self.assert_bin_packed_qty(7, warehouse=PACKED_WAREHOUSE)

		frappe.get_doc("Packing Slip", ps1.name).cancel()
		self.assert_bin_packed_qty(4, warehouse=PACKED_WAREHOUSE)

		# Reposts recalculate it
		for only_bin in (True, False):
			frappe.db.set_value("Bin", {"item_code": self.item_code, "warehouse": PACKED_WAREHOUSE}, "packed_qty", 99)
			repost_stock(self.item_code, PACKED_WAREHOUSE, only_bin=only_bin)
			self.assert_bin_packed_qty(4, warehouse=PACKED_WAREHOUSE)

	def test_row_without_qty_before_another_for_same_item_and_warehouse(self):
		make_test_packing_items()
		self.receive(10, 100, self.day1, "10:00:00", warehouse=SOURCE_WAREHOUSE)
		self.receive(5, 10, self.day1, "10:00:00", item_code=self.fifo_item_code, warehouse=SOURCE_WAREHOUSE)

		packing_slip = create_packing_slip(items=[{"item_code": self.item_code, "qty": 3}], do_not_save=True)
		packing_slip.set("packaging_items", [])
		for qty in (0, 2):
			packing_slip.append("packaging_items", {
				"item_code": self.fifo_item_code,
				"source_warehouse": SOURCE_WAREHOUSE,
				"qty": qty,
			})
		packing_slip.insert()
		packing_slip.submit()

		# the first row makes no entry
		self.assert_ledger(packing_slip, 3, 10, 30, voucher_detail_no=packing_slip.packaging_items[1].name)
		self.assert_bin_qty(3, item_code=self.fifo_item_code, warehouse=SOURCE_WAREHOUSE)

		packing_slip.cancel()
		self.assert_bin_qty(5, item_code=self.fifo_item_code, warehouse=SOURCE_WAREHOUSE)

	def test_repost_recalculates_bin(self):
		self.receive(10, 100, self.day1, "10:00:00")

		for only_bin in (True, False):
			frappe.db.set_value("Bin", {"item_code": self.item_code, "warehouse": WAREHOUSE}, {
				"valuation_rate": 1,
				"stock_value": 1,
				"reserved_qty_for_production": 5,
				"reserved_qty_for_sub_contract": 5,
				"projected_qty": 0,
			})
			repost_stock(self.item_code, WAREHOUSE, only_bin=only_bin)

			bin_qty = frappe.db.get_value("Bin", {"item_code": self.item_code, "warehouse": WAREHOUSE}, [
				"valuation_rate", "stock_value", "reserved_qty_for_production", "reserved_qty_for_sub_contract",
				"projected_qty",
			])
			self.assertEqual([flt(d) for d in bin_qty], [100, 1000, 0, 0, 10])

	def make_item_to_merge(self):
		return make_item("_Test Stock Ledger Item to Merge", {
			"is_stock_item": 1,
			"valuation_method": "Moving Average",
		}).name

	def disable_perpetual_inventory(self, company):
		frappe.db.set_value("Company", company, "enable_perpetual_inventory", 0)
		frappe.local.enable_perpetual_inventory = {}
		self.addCleanup(setattr, frappe.local, "enable_perpetual_inventory", {})

	def test_merging_items_updates_gl_entries(self):
		item_to_merge = self.make_item_to_merge()
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.receive(10, 200, self.day1, "11:00:00", item_code=item_to_merge, warehouse=PERPETUAL_WAREHOUSE)
		out = self.issue(4, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		merged_out = self.issue(4, self.day2, "11:00:00", item_code=item_to_merge, warehouse=PERPETUAL_WAREHOUSE)

		# the same in a company without perpetual inventory, where accounts can be missing
		self.disable_perpetual_inventory("_Test Company")
		self.receive(10, 100, self.day1, "10:00:00")
		self.receive(10, 200, self.day1, "11:00:00", item_code=item_to_merge)
		out_without_gl = self.issue(4, self.day2, "10:00:00")
		out_without_gl.items[0].db_set("expense_account", None)

		self.assert_issue_value(out, 400)
		self.assert_issue_value(merged_out, 800)

		rename_doc("Item", item_to_merge, self.item_code, merge=True)

		self.assert_issue_value(out, 600)
		self.assert_issue_value(merged_out, 600)
		self.assertAlmostEqual(flt(self.get_ledger(out_without_gl).stock_value_difference), -600, places=2)
		self.assertEqual(self.get_gl_balances(out_without_gl), {})

	def test_merging_warehouses_updates_gl_entries(self):
		account = {"account": STOCK_ACCOUNT}
		warehouse = create_warehouse("_Test Stock Ledger Warehouse", account, company=PERPETUAL_COMPANY)
		warehouse_to_merge = create_warehouse("_Test Stock Ledger Warehouse to Merge", account, company=PERPETUAL_COMPANY)
		self.receive(10, 100, self.day1, "10:00:00", warehouse=warehouse)
		self.receive(10, 200, self.day1, "11:00:00", warehouse=warehouse_to_merge)
		out = self.issue(4, self.day2, "10:00:00", warehouse=warehouse)
		self.assert_issue_value(out, 400)

		rename_doc("Warehouse", warehouse_to_merge, warehouse, merge=True)
		self.assert_issue_value(out, 600)

	def test_merging_items_follows_accounts_freezing_date(self):
		item_to_merge = self.make_item_to_merge()
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.receive(10, 200, self.day1, "11:00:00", item_code=item_to_merge, warehouse=PERPETUAL_WAREHOUSE)
		out = self.issue(4, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)

		# no role may change frozen entries
		frappe.db.set_single_value("Accounts Settings", {
			"acc_frozen_upto": self.day2,
			"frozen_accounts_modifier": None,
		})
		assert_raises_and_rollback(self, AccountsFrozen, rename_doc, "Item", item_to_merge, self.item_code,
			merge=True)
		self.assert_issue_value(out, 400)

	def receive_free(self, qty, posting_date, posting_time, item_code):
		invoice = create_purchase_invoice(company=PERPETUAL_COMPANY, item=item_code, qty=qty, update_stock=1,
			warehouse=PERPETUAL_WAREHOUSE, supplier_warehouse="Work In Progress - TCP1", cost_center="Main - TCP1",
			expense_account="Cost of Goods Sold - TCP1", posting_date=posting_date, posting_time=posting_time,
			do_not_save=True)
		invoice.set_posting_time = 1
		invoice.items[0].update({"rate": 0, "allow_zero_valuation_rate": 1})
		invoice.insert()
		invoice.submit()
		self.assertEqual(self.get_gl_balances(invoice), {})
		return invoice

	def test_free_purchase_invoice_updates_later_gl_entries(self):
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		out = self.issue(4, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.assert_issue_value(out, 400)

		self.receive_free(10, self.day1, "11:00:00", self.item_code)
		self.assert_issue_value(out, 200)

	def test_free_sales_invoice_updates_later_gl_entries(self):
		self.receive_free(5, self.day1, "09:00:00", self.fifo_item_code)
		self.receive(10, 100, self.day1, "10:00:00", item_code=self.fifo_item_code, warehouse=PERPETUAL_WAREHOUSE)
		out = self.issue(10, self.day2, "10:00:00", item_code=self.fifo_item_code, warehouse=PERPETUAL_WAREHOUSE)
		self.assert_issue_value(out, 500)

		# sells the stock received free
		invoice = create_sales_invoice(company=PERPETUAL_COMPANY, item=self.fifo_item_code, qty=5, rate=0, update_stock=1,
			warehouse=PERPETUAL_WAREHOUSE, debit_to="Debtors - TCP1", income_account="Sales - TCP1",
			expense_account="Cost of Goods Sold - TCP1", cost_center="Main - TCP1", posting_date=self.day1,
			posting_time="12:00:00")
		self.assertEqual(self.get_gl_balances(invoice), {})
		self.assert_issue_value(out, 1000)

	def rollback_failed_document(self):
		# a full rollback would also undo the test's own records, and a savepoint doesn't run the callbacks
		frappe.db.rollback(save_point="failed_document")
		frappe.db.after_rollback.run()

	def test_failed_submit_leaves_no_gl_entries_for_the_draft(self):
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.receive(1, 100, self.day1, "10:00:00", item_code=self.fifo_item_code, warehouse=PERPETUAL_WAREHOUSE)

		# enough stock for the first row, not for the second
		invoice = create_sales_invoice(company=PERPETUAL_COMPANY, item=self.item_code, qty=2, update_stock=1,
			warehouse=PERPETUAL_WAREHOUSE, debit_to="Debtors - TCP1", income_account="Sales - TCP1",
			expense_account="Cost of Goods Sold - TCP1", cost_center="Main - TCP1", do_not_save=True)
		invoice.append("items", {**invoice.items[0].as_dict(), "idx": None, "item_code": self.fifo_item_code, "qty": 5})
		invoice.insert()

		frappe.db.savepoint("failed_document")
		self.assertRaises(NegativeStockError, frappe.get_doc("Sales Invoice", invoice.name).submit)
		self.rollback_failed_document()

		self.issue(1, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.assertEqual(self.get_gl_balances(invoice), {})

	def test_refused_merge_does_not_affect_the_next(self):
		item_to_merge = self.make_item_to_merge()
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.receive(10, 200, self.day1, "11:00:00", item_code=item_to_merge, warehouse=PERPETUAL_WAREHOUSE)
		self.issue(4, self.day1, "12:00:00", warehouse=PERPETUAL_WAREHOUSE)

		frappe.db.set_single_value("Accounts Settings", {
			"acc_frozen_upto": self.day1,
			"frozen_accounts_modifier": None,
		})
		frappe.db.savepoint("failed_document")
		self.assertRaises(AccountsFrozen, rename_doc, "Item", item_to_merge, self.item_code, merge=True)
		self.assertTrue(frappe.flags.stock_ledger_vouchers_reposted)

		self.rollback_failed_document()
		self.assertFalse(frappe.flags.stock_ledger_vouchers_reposted)

	def test_repack_rates_follow_backdated_change_in_raw_material(self):
		fg1, fg2, fg3, scrap = (make_item(item_code, {"is_stock_item": 1, "valuation_method": "Moving Average"}).name
			for item_code in ("_Test Stock Ledger FG 1", "_Test Stock Ledger FG 2", "_Test Stock Ledger FG 3",
				"_Test Stock Ledger Scrap"))

		self.receive(10, 100, self.day1, "10:00:00")

		# 1000 of raw material less 50 of scrap, split between the finished goods by qty
		repack1 = self.repack([
			{"item_code": self.item_code, "s_warehouse": WAREHOUSE, "qty": 10},
			{"item_code": fg1, "t_warehouse": WAREHOUSE, "qty": 2},
			{"item_code": fg2, "t_warehouse": WAREHOUSE, "qty": 8},
			{"item_code": scrap, "t_warehouse": WAREHOUSE, "qty": 1, "basic_rate": 50, "is_scrap_item": 1},
		], self.day2, "10:00:00")

		# a second step from one of the finished goods
		repack2 = self.repack([
			{"item_code": fg1, "s_warehouse": WAREHOUSE, "qty": 2},
			{"item_code": fg3, "t_warehouse": WAREHOUSE, "qty": 1},
		], self.day2, "11:00:00")

		def assert_values(fg1_rate, fg2_rate, fg3_rate):
			self.assertAlmostEqual(flt(self.get_ledger(repack1, voucher_detail_no=repack1.items[1].name).incoming_rate),
				fg1_rate, places=2)
			self.assertAlmostEqual(flt(self.get_ledger(repack1, voucher_detail_no=repack1.items[2].name).incoming_rate),
				fg2_rate, places=2)
			self.assertAlmostEqual(flt(self.get_ledger(repack1, voucher_detail_no=repack1.items[3].name).incoming_rate),
				50, places=2)
			self.assertAlmostEqual(flt(self.get_ledger(repack2, voucher_detail_no=repack2.items[1].name).incoming_rate),
				fg3_rate, places=2)

		assert_values(95, 95, 190)

		backdated = self.receive(10, 200, self.day1, "11:00:00")

		# 1500 of raw material at 150 less 50 of scrap
		assert_values(145, 145, 290)
		self.assert_ledger(repack2, 1, 290, 290, voucher_detail_no=repack2.items[1].name)

		backdated.cancel()

		assert_values(95, 95, 190)
		self.assert_ledger(repack2, 1, 190, 190, voucher_detail_no=repack2.items[1].name)

	def test_packing_slip_values_follow_backdated_changes(self):
		make_test_packing_items()
		item_codes = [self.item_code, self.fifo_item_code]
		self.receive(10, 100, self.day1, "10:00:00", warehouse=SOURCE_WAREHOUSE)
		self.receive(5, 10, self.day1, "10:00:00", item_code=self.fifo_item_code, warehouse=SOURCE_WAREHOUSE)

		packing_slip = create_packing_slip(items=[{"item_code": self.item_code, "qty": 4}], do_not_save=True)
		packing_slip.set("packaging_items", [{
			"item_code": self.fifo_item_code,
			"source_warehouse": SOURCE_WAREHOUSE,
			"qty": 1,
		}])
		self.submit_at(packing_slip, self.day2, "10:00:00")
		unpack = make_unpack_packing_slip(packing_slip.name)
		unpack.items[0].source_warehouse = SOURCE_WAREHOUSE
		self.submit_at(unpack, self.day2, "11:00:00")
		packed_row, unpacked_row = packing_slip.items[0].name, unpack.items[0].name

		def assert_values(contents_value, material_value):
			packed_value = contents_value + material_value
			self.assert_row_values(packing_slip, packed_row, {
				SOURCE_WAREHOUSE: -contents_value,
				PACKED_WAREHOUSE: packed_value,
			})
			self.assert_row_values(unpack, unpacked_row, {
				PACKED_WAREHOUSE: -packed_value,
				SOURCE_WAREHOUSE: contents_value,
			})
			self.assert_ledger_adds_up(item_codes)

		assert_values(400, 10)
		original_values = self.get_ledger_values(item_codes)

		backdated = self.receive(10, 200, self.day1, "11:00:00", warehouse=SOURCE_WAREHOUSE)
		assert_values(600, 10)

		backdated_material = self.receive(5, 30, self.day1, "09:00:00", item_code=self.fifo_item_code,
			warehouse=SOURCE_WAREHOUSE)
		assert_values(600, 30)

		backdated_material.cancel()
		backdated.cancel()
		assert_values(400, 10)
		self.assertEqual(self.get_ledger_values(item_codes), original_values)

	def test_qty_rejected_while_packing_in_place_follows_backdated_changes(self):
		make_test_packing_items()
		self.receive(10, 100, self.day1, "10:00:00", warehouse=SOURCE_WAREHOUSE)
		self.receive(5, 10, self.day1, "10:00:00", item_code=PACKING_MATERIAL, warehouse=SOURCE_WAREHOUSE)

		# the row takes 4 out of the warehouse and puts 3 back into it
		packing_slip = self.submit_at(create_packing_slip(items=[{
			"item_code": self.item_code,
			"qty": 3,
			"rejected_qty": 1,
			"rejected_warehouse": WAREHOUSE_3,
		}], target_warehouse=SOURCE_WAREHOUSE, do_not_save=True), self.day2, "10:00:00")

		def assert_rejected_value(value):
			self.assert_row_values(packing_slip, packing_slip.items[0].name, {WAREHOUSE_3: value})
			self.assert_ledger_adds_up([self.item_code, PACKING_MATERIAL])

		assert_rejected_value(100)

		backdated = self.receive(10, 200, self.day1, "11:00:00", warehouse=SOURCE_WAREHOUSE)
		assert_rejected_value(150)

		backdated.cancel()
		assert_rejected_value(100)

	def test_packed_qty_is_kept_per_batch_and_packing_slip(self):
		make_test_packing_items()
		make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=1, basic_rate=10)
		batch1 = self.receive(10, 100, self.day1, "10:00:00", item_code=self.batch_item_code,
			warehouse=SOURCE_WAREHOUSE).items[0].batch_no
		batch2 = self.receive(10, 200, self.day1, "10:00:00", item_code=self.batch_item_code,
			warehouse=SOURCE_WAREHOUSE).items[0].batch_no
		# Loose stock in other batches where the package goes
		for qty in (5, 6):
			self.receive(qty, 100, self.day1, "10:00:00", item_code=self.batch_item_code, warehouse=PACKED_WAREHOUSE)

		ps = create_packing_slip(items=[
			{"item_code": self.batch_item_code, "qty": 3, "batch_no": batch1},
			{"item_code": self.batch_item_code, "qty": 4, "batch_no": batch2},
		])

		for row, packed_qty in zip(ps.items, (3, 4), strict=True):
			sle = self.get_ledger(ps, warehouse=PACKED_WAREHOUSE, voucher_detail_no=row.name)
			self.assertEqual(flt(sle.packed_qty_after_transaction), packed_qty)
			self.assertEqual(flt(sle.batch_qty_after_transaction), packed_qty)

		self.assertEqual(get_unpacked_balance_qty(self.batch_item_code, PACKED_WAREHOUSE, batch_no=batch1), 0)
		self.assert_bin_packed_qty(7, item_code=self.batch_item_code, warehouse=PACKED_WAREHOUSE)

		ps.cancel()
		self.assert_bin_packed_qty(0, item_code=self.batch_item_code, warehouse=PACKED_WAREHOUSE)

	def test_previous_sle_at_same_timestamp(self):
		_in1, in2, out = self.make_same_timestamp_entries()
		args = {
			"item_code": self.item_code,
			"warehouse": WAREHOUSE,
			"posting_date": self.day1,
			"posting_time": "10:00:00",
		}

		# without creation, the last entry at that time
		self.assertEqual(get_previous_sle(dict(args)).name, self.get_ledger(out).name)

		# with creation, the entry at or before that creation time
		in2_sle = self.get_ledger(in2)
		self.assertEqual(get_previous_sle({**args, "creation": in2_sle.creation}).name, in2_sle.name)

		# before the posting time, nothing
		self.assertFalse(get_previous_sle({**args, "posting_time": "09:59:59"}))

		# later, the last entry
		self.assertEqual(get_previous_sle({**args, "posting_date": self.day2}).name, self.get_ledger(out).name)

	def test_previous_sle_skips_unprocessed_entries(self):
		_in1, in2, out = self.make_same_timestamp_entries()
		frappe.db.set_value("Stock Ledger Entry", self.get_ledger(out).name, "is_processed", 0)

		previous_sle = get_previous_sle({
			"item_code": self.item_code,
			"warehouse": WAREHOUSE,
			"posting_date": self.day2,
			"posting_time": "10:00:00",
		})
		self.assertEqual(previous_sle.name, self.get_ledger(in2).name)

	def test_previous_sle_without_warehouse(self):
		self.receive(10, 100, self.day1, "10:00:00")
		in2 = self.receive(5, 100, self.day1, "11:00:00", warehouse=WAREHOUSE_2)

		previous_sle = get_previous_sle({
			"item_code": self.item_code,
			"posting_date": self.day2,
			"posting_time": "10:00:00",
		})
		self.assertEqual(previous_sle.name, self.get_ledger(in2).name)

	def test_previous_sle_ignores_sql_conditions_in_args(self):
		self.receive(10, 100, self.day1, "10:00:00")
		args = {
			"item_code": self.item_code,
			"warehouse": WAREHOUSE,
			"posting_date": self.day2,
			"posting_time": "10:00:00",
		}

		# whitelisted methods (e.g. get_incoming_rate) pass client args through, so they must not reach the query as SQL
		self.assertTrue(get_previous_sle({**args, "conditions": "1=0"}))

		args.pop("warehouse")
		self.assertTrue(get_previous_sle({**args, "warehouse_condition": "1=0"}))

		# nor when the dict is passed to get_stock_ledger_entries directly
		self.assertTrue(get_stock_ledger_entries({**args, "conditions": "1=0"}, "<=", "desc", "limit 1"))

	def insert_ledger_entries(self, item_code, posting_date, count=1, **kwargs):
		rows = [frappe._dict({
			"name": frappe.generate_hash(length=10),
			"creation": now(),
			"modified": now(),
			"item_code": item_code,
			"warehouse": WAREHOUSE,
			"posting_date": posting_date,
			"posting_time": f"{10 + i // 60}:{i % 60:02}:00",
			"voucher_type": "Stock Entry",
			"voucher_no": "_Test Voucher",
			"is_cancelled": "No",
			"is_processed": 1,
			**kwargs,
		}) for i in range(count)]
		frappe.db.bulk_insert("Stock Ledger Entry", list(rows[0]), [list(row.values()) for row in rows])
		return rows

	def test_ledger_lookups_do_not_read_all_entries_of_an_item(self):
		self.insert_ledger_entries("_Test Large Item", self.day1, count=400, batch_no="_Test Large Batch")
		entry = self.insert_ledger_entries("_Test Large Item", self.day2, batch_no="_Test Large Batch")[0]
		# the item's newest entries are of another batch
		day3 = add_days(self.day2, 1)
		self.insert_ledger_entries("_Test Large Item", day3, count=400, batch_no="_Test Other Batch")

		def count_rows_read():
			return sum(cint(value) for name, value in frappe.db.sql("show session status like 'Handler_%'")
				if name.startswith("Handler_read_") or name == "Handler_icp_attempts")

		def assert_only_reads_entry(posting_date, operator, order, limit, **kwargs):
			args = {**entry, "posting_date": posting_date, "posting_time": "10:00:00", "name": None, "creation": None}
			rows_read = count_rows_read()
			sles = get_stock_ledger_entries(args, operator, order, limit, for_update=True, **kwargs)
			rows_read = count_rows_read() - rows_read

			self.assertEqual([d.name for d in sles], [entry.name])
			self.assertLess(rows_read, 100)

		assert_only_reads_entry(self.day2, "<=", "desc", "limit 1")
		assert_only_reads_entry(self.day2, ">=", "asc", "limit 1")
		assert_only_reads_entry(self.day2, ">=", "asc", None, batch_sle=True)
		assert_only_reads_entry(day3, "<=", "desc", "limit 1", batch_sle=True)

	def test_locking_previous_sle_does_not_block_other_items(self):
		# many entries, or MariaDB picks the right index by itself
		entries = self.insert_ledger_entries("_Test Locked Item 3", self.day1, count=400, batch_no="_Test Batch",
			packing_slip="_Test Packing Slip")
		# keeps the gap next to the locked entries away from the first item
		self.insert_ledger_entries("_Test Locked Item 2", self.day2)

		def assert_other_item_not_blocked(**filters):
			args = {**entries[-1], "posting_time": "23:00:00", "name": None, "creation": None}
			with self.primary_connection():
				sles = get_stock_ledger_entries(args, "<=", "desc", "limit 1", for_update=True, **filters)
				self.assertEqual([d.name for d in sles], [entries[-1].name])

			with self.secondary_connection():
				frappe.db.sql("set innodb_lock_wait_timeout = 1")
				# raises QueryTimeoutError when blocked
				self.insert_ledger_entries("_Test Locked Item 1", self.day2)
				frappe.db.rollback()

		# secondary_connection() doesn't switch back the first time
		with self.primary_connection():
			assert_other_item_not_blocked()
			assert_other_item_not_blocked(batch_sle=True)
			assert_other_item_not_blocked(packing_slip_sle=True)
			assert_other_item_not_blocked(batch_sle=True, packing_slip_sle=True)

	def test_entries_linked_to_recalculated_ones_wait(self):
		"""e.g. a return submitted into another warehouse, which would otherwise keep the old cost"""
		receipt = self.receive(10, 100, self.day1, "10:00:00")

		# secondary_connection() doesn't switch back the first time
		with self.primary_connection():
			repost_stock(self.item_code, WAREHOUSE)

			with self.secondary_connection():
				frappe.db.sql("set innodb_lock_wait_timeout = 1")
				dependency = {
					"name": frappe.generate_hash(length=10),
					"parent": "_Test Other Entry",
					"dependent_voucher_type": receipt.doctype,
					"dependent_voucher_no": receipt.name,
					"dependent_voucher_detail_no": receipt.items[0].name,
				}
				with self.assertRaises(frappe.QueryTimeoutError):
					frappe.db.bulk_insert("Stock Ledger Entry Dependency", list(dependency), [list(dependency.values())])
				frappe.db.rollback()

	def test_invoices_of_recalculated_deliveries_wait(self):
		"""They'd otherwise clear the unbilled stock at the delivery's old cost"""
		with self.primary_connection():
			stock_controller.get_unbilled_stock_vouchers([("Delivery Note", "_Test Recalculated Delivery")])

			with self.secondary_connection():
				frappe.db.sql("set innodb_lock_wait_timeout = 1")
				item = {
					"name": frappe.generate_hash(length=10),
					"parent": "_Test Other Invoice",
					"delivery_note": "_Test Recalculated Delivery",
				}
				with self.assertRaises(frappe.QueryTimeoutError):
					frappe.db.bulk_insert("Sales Invoice Item", list(item), [list(item.values())])
				frappe.db.rollback()

	def test_invoices_of_deliveries_without_unbilled_stock_do_not_wait(self):
		self.receive(10, 100, self.day1, "10:00:00")
		with self.primary_connection():
			delivery_note = create_delivery_note(item_code=self.item_code, warehouse=WAREHOUSE, qty=1,
				posting_date=self.day2, posting_time="10:00:00")
			self.assertFalse(delivery_note.items[0].unbilled_stock_account)
			stock_controller.get_unbilled_stock_vouchers([("Delivery Note", delivery_note.name)])

			with self.secondary_connection():
				frappe.db.sql("set innodb_lock_wait_timeout = 1")
				item = {
					"name": frappe.generate_hash(length=10),
					"parent": "_Test Other Invoice",
					"delivery_note": delivery_note.name,
				}
				frappe.db.bulk_insert("Sales Invoice Item", list(item), [list(item.values())])
				frappe.db.rollback()

	def test_incoming_rate_moving_average_as_of_posting_time(self):
		self.receive(10, 100, self.day1, "10:00:00")
		self.receive(10, 200, self.day2, "10:00:00")

		def incoming_rate(posting_date, posting_time):
			return get_incoming_rate({
				"item_code": self.item_code,
				"warehouse": WAREHOUSE,
				"posting_date": posting_date,
				"posting_time": posting_time,
				"qty": -1,
				"voucher_type": "Stock Entry",
				"voucher_no": "_Test Voucher",
			})

		self.assertAlmostEqual(flt(incoming_rate(self.day1, "11:00:00")), 100, places=2)
		self.assertAlmostEqual(flt(incoming_rate(self.day2, "11:00:00")), 150, places=2)

	def test_incoming_rate_fifo_as_of_posting_time(self):
		self.receive(10, 100, self.day1, "10:00:00", item_code=self.fifo_item_code)
		self.receive(10, 200, self.day2, "10:00:00", item_code=self.fifo_item_code)

		def incoming_rate(posting_date, qty):
			return get_incoming_rate({
				"item_code": self.fifo_item_code,
				"warehouse": WAREHOUSE,
				"posting_date": posting_date,
				"posting_time": "11:00:00",
				"qty": qty,
				"voucher_type": "Stock Entry",
				"voucher_no": "_Test Voucher",
			})

		self.assertAlmostEqual(flt(incoming_rate(self.day1, -5)), 100, places=2)
		# the oldest 10 at 100, then 5 of the next at 200
		self.assertAlmostEqual(flt(incoming_rate(self.day2, -15)), 133.33, places=2)

	def test_gl_entries_follow_backdated_change(self):
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		out = self.issue(4, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.assert_issue_value(out, 400)

		backdated = self.receive(10, 200, self.day1, "11:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.assert_issue_value(out, 600)

		backdated.cancel()
		self.assert_issue_value(out, 400)

	def test_gl_entries_reposted_only_for_vouchers_whose_value_changed(self):
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		out = self.issue(4, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		later_receipt = self.receive(5, 150, self.day2, "11:00:00", warehouse=PERPETUAL_WAREHOUSE)

		# the issue's value changes, the later receipt's doesn't, so only the issue's GL is compared and reposted
		with patch.object(stock_controller, "update_gl_entries_for_stock_voucher",
				wraps=stock_controller.update_gl_entries_for_stock_voucher) as update_gl_entries:
			self.receive(10, 200, self.day1, "11:00:00", warehouse=PERPETUAL_WAREHOUSE)

		reposted_vouchers = [voucher for call in update_gl_entries.call_args_list for voucher in call.args[0]]
		self.assertIn(("Stock Entry", out.name), reposted_vouchers)
		self.assertNotIn(("Stock Entry", later_receipt.name), reposted_vouchers)

		self.assert_issue_value(out, 600)

	def test_cancel_transfer_without_gl_entries_updates_later_gl_entries(self):
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE_2)
		self.receive(10, 200, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		transfer = make_stock_entry(item_code=self.item_code, source=PERPETUAL_WAREHOUSE, target=PERPETUAL_WAREHOUSE_2,
			qty=10, posting_date=self.day2, posting_time="10:00:00")
		out = self.issue(4, self.day2, "11:00:00", warehouse=PERPETUAL_WAREHOUSE_2)

		# both warehouses use the same stock account
		self.assertEqual(self.get_gl_balances(transfer), {})
		self.assert_issue_value(out, 600)

		transfer.cancel()
		self.assert_issue_value(out, 400)

	def test_cancel_repack_without_gl_entries_updates_later_gl_entries(self):
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.receive(10, 200, self.day1, "10:00:00", item_code=self.fifo_item_code, warehouse=PERPETUAL_WAREHOUSE)

		accounts = {"cost_center": "Main - TCP1", "expense_account": STOCK_ADJUSTMENT_ACCOUNT}
		repack = self.repack([
			{"item_code": self.fifo_item_code, "s_warehouse": PERPETUAL_WAREHOUSE, "qty": 10, **accounts},
			{"item_code": self.item_code, "t_warehouse": PERPETUAL_WAREHOUSE, "qty": 10, **accounts},
		], self.day2, "10:00:00", company=PERPETUAL_COMPANY)
		out = self.issue(4, self.day2, "11:00:00", warehouse=PERPETUAL_WAREHOUSE)

		self.assertEqual(self.get_gl_balances(repack), {})
		self.assert_issue_value(out, 600)

		repack.cancel()
		self.assert_issue_value(out, 400)

	def test_cancel_free_sales_invoice_updates_later_gl_entries(self):
		self.receive(5, 100, self.day1, "10:00:00", item_code=self.fifo_item_code, warehouse=PERPETUAL_WAREHOUSE)
		self.receive(5, 200, self.day1, "11:00:00", item_code=self.fifo_item_code, warehouse=PERPETUAL_WAREHOUSE)
		invoice = create_sales_invoice(company=PERPETUAL_COMPANY, item=self.fifo_item_code, qty=5, rate=0, update_stock=1,
			warehouse=PERPETUAL_WAREHOUSE, debit_to="Debtors - TCP1", income_account="Sales - TCP1",
			expense_account="Cost of Goods Sold - TCP1", cost_center="Main - TCP1", posting_date=self.day2,
			posting_time="10:00:00")
		out = self.issue(5, self.day2, "11:00:00", item_code=self.fifo_item_code, warehouse=PERPETUAL_WAREHOUSE)
		self.assertEqual(self.get_gl_balances(invoice), {STOCK_ACCOUNT: -500, "Cost of Goods Sold - TCP1": 500})
		self.assert_issue_value(out, 1000)

		# without its stock value, a free invoice has no GL Entries to compare
		invoice.cancel()
		self.assert_issue_value(out, 500)

	def test_moving_average_with_negative_stock(self):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)

		self.receive(10, 100, self.day1, "10:00:00")
		out1 = self.issue(15, self.day2, "10:00:00")
		out2 = self.issue(2, self.day2, "11:00:00")
		in2 = self.receive(10, 200, self.day2, "12:00:00")

		# going negative and further negative keeps the last rate
		self.assert_ledger(out1, -5, 100, -500)
		self.assert_ledger(out2, -7, 100, -700)
		# a receipt that brings stock back above zero takes its own rate, so the negative qty is revalued
		self.assert_ledger(in2, 3, 200, 600)
		self.assertAlmostEqual(flt(self.get_ledger(in2).stock_value_difference), 1300, places=2)

		# a backdated receipt that removes the negative
		self.receive(10, 300, self.day1, "11:00:00")

		self.assert_ledger(out1, 5, 200, 1000)
		self.assert_ledger(out2, 3, 200, 600)
		self.assert_ledger(in2, 13, 200, 2600)
		self.assert_bin_qty(13)

	def test_negative_stock_restricted_to_role(self):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)
		frappe.db.set_single_value("Stock Settings", "restrict_negative_stock_to_role", "Stock Manager")
		self.addCleanup(frappe.set_user, "Administrator")

		self.assertTrue(get_allow_negative_stock())

		self.receive(10, 100, self.day1, "10:00:00")
		out = self.issue(11, self.day1, "11:00:00", do_not_submit=True)

		# the role is checked for the user who submits; skip the user's document permissions, which are beside the point
		frappe.set_user("test@example.com")
		self.assertNotIn("Stock Manager", frappe.get_roles())
		self.assertFalse(get_allow_negative_stock())

		out.flags.ignore_permissions = True
		assert_raises_and_rollback(self, NegativeStockError, out.submit)

		frappe.set_user("Administrator")
		self.assert_bin_qty(10)

		out = frappe.get_doc("Stock Entry", out.name)
		out.submit()
		self.assert_ledger(out, -1, 100, -100)

	def test_landed_cost_voucher_reposts_later_entries(self):
		receipt = self.make_perpetual_receipt(10, 100)
		out = self.issue(4, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.assert_issue_value(out, 400)

		lcv = submit_landed_cost_voucher("Purchase Receipt", receipt.name, charges=50)

		self.assert_ledger(receipt, 10, 105, 1050)
		self.assert_issue_value(out, 420)

		lcv.cancel()

		self.assert_ledger(receipt, 10, 100, 1000)
		self.assert_issue_value(out, 400)

	def test_purchase_invoice_revaluation_reposts_later_entries(self):
		frappe.db.set_single_value("Buying Settings", "maintain_same_rate", 0)

		receipt = self.make_perpetual_receipt(10, 100)
		out = self.issue(4, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.assert_issue_value(out, 400)

		invoice = make_purchase_invoice(receipt.name)
		invoice.items[0].rate = 120
		invoice.insert()
		self.assertEqual(invoice.revalue_purchase_receipt, 1)
		invoice.submit()

		self.assert_ledger(receipt, 10, 120, 1200)
		self.assert_issue_value(out, 480)

		invoice.cancel()

		self.assert_ledger(receipt, 10, 100, 1000)
		self.assert_issue_value(out, 400)

	def test_cancel_transfer_in_dependency_chain_with_additional_cost(self):
		self.receive(10, 300, self.day1, "09:00:00", warehouse=WAREHOUSE_2)
		self.receive(10, 100, self.day1, "10:00:00")

		transfer = self.transfer(4, self.day2, "10:00:00", do_not_save=True)
		transfer.append("additional_costs", {
			"description": "Freight",
			"expense_account": "Expenses Included In Valuation - _TC",
			"amount": 40,
		})
		transfer.insert()
		transfer.submit()

		out = self.issue(2, self.day2, "11:00:00", warehouse=WAREHOUSE_2)

		# 400 out of the source plus 40 of additional cost
		self.assertAlmostEqual(flt(self.get_ledger(transfer, warehouse=WAREHOUSE_2).incoming_rate), 110, places=2)
		self.assert_ledger(out, 12, 3440 / 14, 3440 * 12 / 14)

		backdated = self.receive(10, 200, self.day1, "11:00:00")

		# 600 out of the source plus 40
		self.assertAlmostEqual(flt(self.get_ledger(transfer, warehouse=WAREHOUSE_2).incoming_rate), 160, places=2)
		self.assert_ledger(out, 12, 260, 3120)

		backdated.cancel()
		transfer.cancel()

		self.assert_ledger(out, 8, 300, 2400)
		self.assert_bin_qty(8, warehouse=WAREHOUSE_2)
		self.assert_bin_qty(10)

	def make_return(self, return_doc, qty, posting_date, posting_time):
		return_doc.items[0].qty = qty
		if return_doc.items[0].meta.has_field("received_qty"):
			return_doc.items[0].received_qty = qty
		return self.submit_at(return_doc, posting_date, posting_time)

	def submit_at(self, doc, posting_date, posting_time):
		doc.set_posting_time = 1
		doc.posting_date = posting_date
		doc.posting_time = posting_time
		doc.insert()
		doc.submit()
		return doc

	def get_stock_queue(self, voucher):
		return frappe.parse_json(frappe.db.get_value("Stock Ledger Entry", self.get_ledger(voucher).name, "stock_queue"))

	def test_fifo_queue_rebuilt_after_backdated_entry(self):
		item_code = self.fifo_item_code
		self.receive(10, 100, self.day1, "10:00:00", item_code=item_code)
		self.receive(10, 200, self.day2, "09:00:00", item_code=item_code)
		out = self.issue(15, self.day2, "10:00:00", item_code=item_code)

		# 10 at 100, then 5 at 200
		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -2000, places=2)
		self.assertEqual(self.get_stock_queue(out), [[5, 200]])

		backdated = self.receive(10, 50, self.day1, "11:00:00", item_code=item_code)

		# the backdated receipt joins the queue before the day 2 receipt: 10 at 100, then 5 at 50
		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -1250, places=2)
		self.assertEqual(self.get_stock_queue(out), [[5, 50], [10, 200]])
		self.assert_ledger(out, 15, 150, 2250)

		backdated.cancel()

		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -2000, places=2)
		self.assertEqual(self.get_stock_queue(out), [[5, 200]])
		self.assert_bin_qty(5, item_code=item_code)

	def test_fifo_with_negative_stock(self):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)
		item_code = self.fifo_item_code

		self.receive(5, 100, self.day1, "10:00:00", item_code=item_code)
		out = self.issue(8, self.day2, "10:00:00", item_code=item_code)
		in2 = self.receive(10, 200, self.day2, "11:00:00", item_code=item_code)

		# the shortfall is kept as a negative batch at the last rate, and the next receipt fills it at its own rate
		self.assertEqual(self.get_stock_queue(out), [[-3, 100]])
		self.assert_ledger(out, -3, 100, -300)
		self.assertEqual(self.get_stock_queue(in2), [[7, 200]])
		self.assert_ledger(in2, 7, 200, 1400)

		# a backdated receipt that covers the shortfall
		self.receive(10, 50, self.day1, "11:00:00", item_code=item_code)

		self.assertEqual(self.get_stock_queue(out), [[7, 50]])
		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -650, places=2)
		self.assertEqual(self.get_stock_queue(in2), [[7, 50], [10, 200]])
		self.assert_ledger(in2, 17, 2350 / 17, 2350)

	def test_sales_return_rate_follows_delivery_note(self):
		self.receive(10, 100, self.day1, "10:00:00")
		delivery_note = create_delivery_note(item_code=self.item_code, qty=4, rate=150, posting_date=self.day2,
			posting_time="10:00:00")
		sales_return = self.make_return(make_sales_return(delivery_note.name), -2, self.day2, "11:00:00")

		self.assertAlmostEqual(flt(self.get_ledger(sales_return).incoming_rate), 100, places=2)
		self.assert_ledger(sales_return, 8, 100, 800)

		backdated = self.receive(10, 200, self.day1, "11:00:00")

		# returned at the rate it was delivered at
		self.assertAlmostEqual(flt(self.get_ledger(sales_return).incoming_rate), 150, places=2)
		self.assert_ledger(sales_return, 18, 150, 2700)

		backdated.cancel()

		self.assertAlmostEqual(flt(self.get_ledger(sales_return).incoming_rate), 100, places=2)
		self.assert_ledger(sales_return, 8, 100, 800)

	def test_purchase_return_rate_follows_landed_cost(self):
		receipt = self.make_perpetual_receipt(10, 100)
		purchase_return = self.make_return(make_purchase_return(receipt.name), -2, self.day2, "10:00:00")
		self.assertAlmostEqual(flt(self.get_ledger(purchase_return).stock_value_difference), -200, places=2)

		lcv = submit_landed_cost_voucher("Purchase Receipt", receipt.name, charges=50)

		# returned at the receipt's new rate
		self.assertAlmostEqual(flt(self.get_ledger(purchase_return).stock_value_difference), -210, places=2)
		self.assert_ledger(purchase_return, 8, 105, 840)

		lcv.cancel()

		self.assertAlmostEqual(flt(self.get_ledger(purchase_return).stock_value_difference), -200, places=2)

	def check_return_worth_more_than_remaining_stock(self, item_code, receipts, remaining_rate, batch_no=None):
		"""Two are left in stock, and the one received at 1000 is returned"""
		def receive(qty, rate, posting_time):
			receipt = self.make_perpetual_receipt(qty, rate, item_code=item_code, do_not_save=True)
			receipt.items[0].batch_no = batch_no
			return self.submit_at(receipt, self.day1, posting_time)

		def issue(qty, posting_time):
			return self.issue(qty, self.day2, posting_time, item_code=item_code, warehouse=PERPETUAL_WAREHOUSE,
				batch_no=batch_no)

		def assert_returned_at_remaining_rate():
			sle = self.get_ledger(purchase_return)
			self.assertAlmostEqual(flt(sle.stock_value_difference), -remaining_rate, places=2)
			self.assertEqual(flt(sle.batch_qty_after_transaction), 1)
			self.assertAlmostEqual(flt(sle.batch_stock_value), remaining_rate, places=2)
			self.assert_issue_value(out, remaining_rate)

			# the supplier is still debited what the receipt cost
			self.assertEqual(self.get_gl_balances(purchase_return), {
				STOCK_ACCOUNT: -remaining_rate,
				"Stock Received But Not Billed - TCP1": 1000,
				STOCK_ADJUSTMENT_ACCOUNT: remaining_rate - 1000,
			})

		received = {rate: receive(qty, rate, posting_time) for qty, rate, posting_time in receipts}
		issue(9, "10:00:00")
		purchase_return = self.make_return(make_purchase_return(received[1000].name), -1, self.day2, "11:00:00")
		out = issue(1, "12:00:00")
		assert_returned_at_remaining_rate()

		# with enough value left, it's returned at the receipt's rate
		backdated = receive(10, 900, "10:30:00")
		self.assertAlmostEqual(flt(self.get_ledger(purchase_return).stock_value_difference), -1000, places=2)

		backdated.cancel()
		assert_returned_at_remaining_rate()

	def test_purchase_return_worth_more_than_remaining_stock(self):
		self.check_return_worth_more_than_remaining_stock(self.item_code,
			[(10, 10, "10:00:00"), (1, 1000, "11:00:00")], 100)

	def test_purchase_return_worth_more_than_remaining_fifo_stock(self):
		self.check_return_worth_more_than_remaining_stock(self.fifo_item_code,
			[(1, 1000, "10:00:00"), (10, 10, "11:00:00")], 10)

	def test_purchase_return_worth_more_than_remaining_batch_stock(self):
		# another batch's value doesn't count
		self.receive(5, 5000, self.day1, "08:00:00", item_code=self.batch_item_code, warehouse=PERPETUAL_WAREHOUSE)
		self.check_return_worth_more_than_remaining_stock(self.batch_item_code,
			[(10, 10, "10:00:00"), (1, 1000, "11:00:00")], 100, batch_no=self.make_batch("_TSLE-RETURN-BATCH"))

	def receive_free_stock(self, qty, item_code):
		receipt = self.make_perpetual_receipt(qty, 0, item_code=item_code, do_not_save=True)
		receipt.items[0].allow_zero_valuation_rate = 1
		return self.submit_at(receipt, self.day1, "11:00:00")

	def test_purchase_return_when_remaining_stock_is_worth_nothing(self):
		receipt = self.make_perpetual_receipt(1, 1000, item_code=self.fifo_item_code)
		self.receive_free_stock(10, self.fifo_item_code)
		self.issue(9, self.day2, "10:00:00", item_code=self.fifo_item_code, warehouse=PERPETUAL_WAREHOUSE)
		purchase_return = self.make_return(make_purchase_return(receipt.name), -1, self.day2, "11:00:00")

		self.assert_ledger(purchase_return, 1, 0, 0)
		self.assertEqual(self.get_gl_balances(purchase_return), {
			"Stock Received But Not Billed - TCP1": 1000,
			STOCK_ADJUSTMENT_ACCOUNT: -1000,
		})

	def test_return_of_only_rejected_qty_worth_nothing_has_no_gl_entries(self):
		receipt = self.make_perpetual_receipt(6, 100, received_qty=10, rejected_warehouse=PERPETUAL_WAREHOUSE_2)
		purchase_return = make_purchase_return(receipt.name)
		purchase_return.items[0].update({"qty": 0, "received_qty": -4})
		self.submit_at(purchase_return, self.day2, "10:00:00")

		self.assertEqual(self.get_ledger(purchase_return).actual_qty, -4)
		self.assertFalse(self.get_gl_balances(purchase_return))

	def test_debit_note_worth_more_than_remaining_stock(self):
		def receive(qty, rate, posting_time):
			return self.submit_at(create_purchase_invoice(update_stock=1, company=PERPETUAL_COMPANY,
				warehouse=PERPETUAL_WAREHOUSE, supplier_warehouse="Work In Progress - TCP1", cost_center="Main - TCP1",
				expense_account="_Test Account Cost for Goods Sold - TCP1", item_code=self.item_code, qty=qty, rate=rate,
				do_not_save=True), self.day1, posting_time)

		receive(10, 10, "10:00:00")
		purchase_invoice = receive(1, 1000, "11:00:00")
		self.issue(9, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		debit_note = self.make_return(make_debit_note(purchase_invoice.name), -1, self.day2, "11:00:00")

		self.assert_ledger(debit_note, 1, 100, 100)
		self.assertEqual(self.get_gl_balances(debit_note), {
			STOCK_ACCOUNT: -100,
			"Creditors - TCP1": 1000,
			STOCK_ADJUSTMENT_ACCOUNT: -900,
		})

	def test_purchase_return_when_stock_value_was_already_negative(self):
		for item_code in (self.item_code, self.fifo_item_code):
			# as returns could leave it before
			opening = self.make_perpetual_receipt(1, 10, item_code=item_code)
			frappe.db.set_value("Stock Ledger Entry", self.get_ledger(opening).name, {
				"stock_value": -800,
				"valuation_rate": -800,
				"stock_value_difference": -800,
				"stock_queue": "[[1, -800]]",
			})
			receipt = self.submit_at(self.make_perpetual_receipt(2, 100, item_code=item_code, do_not_save=True),
				self.day2, "10:00:00")
			self.assertAlmostEqual(flt(self.get_ledger(receipt).stock_value), -600, places=2)

			purchase_return = self.make_return(make_purchase_return(receipt.name), -1, self.day2, "11:00:00")

			self.assertAlmostEqual(flt(self.get_ledger(purchase_return).stock_value_difference), -100, places=2)

	def test_partial_purchase_returns_with_rounded_values(self):
		for item_code in (self.item_code, self.fifo_item_code):
			self.receive_free_stock(10, item_code)
			receipt = self.submit_at(self.make_perpetual_receipt(3, 200 / 3, item_code=item_code, do_not_save=True),
				self.day1, "12:00:00")

			# a cent more than was received
			for hour in (10, 11, 12):
				purchase_return = self.make_return(make_purchase_return(receipt.name), -1, self.day2, f"{hour}:00:00")
				self.assertAlmostEqual(flt(self.get_ledger(purchase_return).stock_value_difference), -66.67, places=1)

	def set_unbilled_stock_account(self):
		account = frappe.get_doc({
			"doctype": "Account",
			"account_name": "_Test Stock Ledger Delivered But Not Billed",
			"parent_account": "Current Assets - _TC",
			"company": "_Test Company",
		}).insert().name
		frappe.db.set_value("Company", "_Test Company", "stock_delivered_but_not_billed", account)
		frappe.clear_document_cache("Company", "_Test Company")
		self.addCleanup(frappe.clear_document_cache, "Company", "_Test Company")
		return account

	def test_unbilled_stock_of_sales_invoice_follows_delivery_note(self):
		account = self.set_unbilled_stock_account()

		self.receive(10, 100, self.day1, "10:00:00")
		delivery_note = create_delivery_note(item_code=self.item_code, qty=4, rate=150, posting_date=self.day2,
			posting_time="10:00:00")
		self.assertEqual(delivery_note.items[0].unbilled_stock_account, account)

		sales_invoice = make_sales_invoice(delivery_note.name)
		sales_invoice.items[0].qty = 1
		sales_invoice.insert()
		sales_invoice.submit()

		def assert_billed_cost(value):
			gl_balances = self.get_gl_balances(sales_invoice)
			self.assertEqual(gl_balances[account], -value)
			self.assertEqual(gl_balances[sales_invoice.items[0].expense_account], value)

		assert_billed_cost(100)

		# the invoice's GL is reposted along with the Delivery Note's
		backdated = self.receive(10, 200, self.day1, "11:00:00")
		assert_billed_cost(150)

		backdated.cancel()
		assert_billed_cost(100)

	def test_only_changed_unbilled_stock_values_are_saved(self):
		account = self.set_unbilled_stock_account()
		other_item_code = make_item("_Test Stock Ledger Other Unbilled Item", {"is_stock_item": 1}).name
		for item_code in (self.item_code, other_item_code):
			self.receive(10, 100, self.day1, "10:00:00", item_code=item_code)

		delivery_note = create_delivery_note(item_code=self.item_code, qty=4, rate=150, posting_date=self.day2,
			posting_time="10:00:00", do_not_save=True)
		delivery_note.append("items", {**delivery_note.items[0].as_dict(), "idx": None, "item_code": other_item_code})
		delivery_note.insert()
		delivery_note.submit()
		sales_invoice = make_sales_invoice(delivery_note.name)
		sales_invoice.insert()
		sales_invoice.submit()

		def assert_unbilled_stock_values(*values):
			sales_invoice.reload()
			self.assertEqual([d.unbilled_stock_value for d in sales_invoice.items], list(values))
			self.assertEqual(self.get_gl_balances(sales_invoice)[account], -sum(values))

		assert_unbilled_stock_values(400, 400)

		saved_rows = []
		db_set = SalesInvoiceItem.db_set

		def record(row, *args, **kwargs):
			saved_rows.append(row.name)
			return db_set(row, *args, **kwargs)

		with patch.object(SalesInvoiceItem, "db_set", record):
			self.receive(10, 200, self.day1, "11:00:00")

		self.assertEqual(saved_rows, [sales_invoice.items[0].name])
		assert_unbilled_stock_values(600, 400)

	def close_accounting_period(self, date, document_type="Sales Invoice", company="_Test Company"):
		period = create_accounting_period(period_name="_Test Closed Period", start_date=date, end_date=date,
			company=company)
		period.closed_documents[0].document_type = document_type
		period.insert()
		frappe.local.cache.pop("get_closed_accounting_period", None)
		self.addCleanup(frappe.local.cache.pop, "get_closed_accounting_period", None)
		return period.name

	def freeze_accounts(self, date, allowed_role=None):
		frappe.db.set_single_value("Accounts Settings", {
			"acc_frozen_upto": date,
			"frozen_accounts_modifier": allowed_role,
		})

	def make_delivery_with_invoices(self, invoice_dates):
		"""Delivered on day 2 at 10:00, with an invoice for 1 on each date"""
		self.set_unbilled_stock_account()
		self.receive(10, 100, self.day1, "10:00:00")
		delivery_note = create_delivery_note(item_code=self.item_code, qty=4, rate=150, posting_date=self.day2,
			posting_time="10:00:00")

		sales_invoices = []
		for posting_date in invoice_dates:
			sales_invoice = make_sales_invoice(delivery_note.name)
			sales_invoice.items[0].qty = 1
			sales_invoices.append(self.submit_at(sales_invoice, posting_date, "12:00:00"))

		return delivery_note, sales_invoices

	def assert_refused_with_vouchers(self, exception, vouchers, other_vouchers):
		"""The cost of the delivery on day 2 can't change because of the vouchers"""
		with self.assertRaises(exception) as error:
			self.receive(10, 200, self.day2, "09:00:00")

		message = str(error.exception)
		for doc in vouchers:
			self.assertIn(doc.name, message)
		for doc in other_vouchers:
			self.assertNotIn(doc.name, message)
		return message

	def test_vouchers_in_closed_accounting_period_are_listed(self):
		delivery_note, (invoice1, invoice2, open_invoice) = self.make_delivery_with_invoices(
			[self.day1, self.day1, self.day2])

		period = self.close_accounting_period(self.day1)
		message = self.assert_refused_with_vouchers(ClosedAccountingPeriod, [invoice1, invoice2],
			[open_invoice, delivery_note])
		self.assertIn(period, message)

	def test_vouchers_before_accounts_freezing_date_are_listed(self):
		delivery_note, (invoice1, invoice2, open_invoice) = self.make_delivery_with_invoices(
			[self.day1, self.day1, self.day2])

		self.freeze_accounts(self.day1)
		assert_raises_and_rollback(self, AccountsFrozen, self.receive, 1, 100, self.day1, "13:00:00")

		message = self.assert_refused_with_vouchers(AccountsFrozen, [invoice1, invoice2],
			[open_invoice, delivery_note])
		self.assertIn(formatdate(self.day1), message)

	def test_vouchers_in_closed_period_and_before_freezing_date_are_listed_together(self):
		frozen_date = add_days(self.day1, -1)
		delivery_note, (frozen_invoice, closed_invoice) = self.make_delivery_with_invoices([frozen_date, self.day1])

		self.freeze_accounts(frozen_date)
		period = self.close_accounting_period(self.day1)
		message = self.assert_refused_with_vouchers(ClosedAccountingPeriod, [frozen_invoice, closed_invoice],
			[delivery_note])
		self.assertIn(formatdate(frozen_date), message)
		self.assertIn(period, message)

	def test_error_in_a_later_voucher_does_not_replace_the_list(self):
		_delivery_note, (closed_invoice, open_invoice) = self.make_delivery_with_invoices([self.day1, self.day2])

		self.close_accounting_period(self.day1)
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", None)
		frappe.db.set_value("Account", open_invoice.items[0].expense_account, "freeze_account", "Yes")
		self.addCleanup(frappe.db.value_cache.clear)

		self.assert_refused_with_vouchers(ClosedAccountingPeriod, [closed_invoice], [open_invoice])

	def test_stock_vouchers_in_closed_accounting_period_are_listed(self):
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		issue1 = self.issue(1, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		issue2 = self.issue(1, self.day2, "11:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.close_accounting_period(self.day2, "Stock Entry", PERPETUAL_COMPANY)

		with self.assertRaises(ClosedAccountingPeriod) as error:
			self.receive(10, 200, self.day1, "11:00:00", warehouse=PERPETUAL_WAREHOUSE)

		self.assertIn(issue1.name, str(error.exception))
		self.assertIn(issue2.name, str(error.exception))

	def test_gl_entries_in_closed_accounting_period_are_not_deleted(self):
		self.receive(10, 100, self.day1, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		reconciliation = create_stock_reconciliation(item_code=self.item_code, warehouse=PERPETUAL_WAREHOUSE, qty=10,
			rate=150, company=PERPETUAL_COMPANY, posting_date=self.day2, posting_time="10:00:00",
			expense_account="Stock Adjustment - TCP1", cost_center="Main - TCP1")
		self.assertEqual(self.get_gl_balances(reconciliation)["Stock Adjustment - TCP1"], -500)
		self.close_accounting_period(self.day2, "Stock Reconciliation", PERPETUAL_COMPANY)

		# the stock is worth 1500 before the reconciliation too, so it has nothing left to post
		with self.assertRaises(ClosedAccountingPeriod) as error:
			self.receive(5, 100, self.day1, "11:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.assertIn(reconciliation.name, str(error.exception))

	def test_role_allowed_to_edit_frozen_entries_changes_cost_of_frozen_invoice(self):
		_delivery_note, (sales_invoice,) = self.make_delivery_with_invoices([self.day1])
		expense_account = sales_invoice.items[0].expense_account
		self.assertEqual(self.get_gl_balances(sales_invoice)[expense_account], 100)

		self.freeze_accounts(self.day1, allowed_role="Accounts Manager")
		self.receive(10, 200, self.day2, "09:00:00")
		self.assertEqual(self.get_gl_balances(sales_invoice)[expense_account], 150)

	def test_backdated_entry_at_the_same_cost_ignores_closed_and_frozen_invoices(self):
		delivery_note, _sales_invoices = self.make_delivery_with_invoices([self.day1])

		self.freeze_accounts(self.day1)
		self.close_accounting_period(self.day1)
		self.receive(10, 100, self.day2, "09:00:00")
		self.assert_ledger(delivery_note, 16, 100, 1600)

	def test_cancel_receipt_that_later_entries_depend_on(self):
		in1 = self.receive(10, 100, self.day1, "10:00:00")
		out = self.issue(8, self.day2, "10:00:00")

		assert_raises_and_rollback(self, NegativeStockError, in1.cancel)
		self.assert_ledger(out, 2, 100, 200)
		self.assert_bin_qty(2)

	def test_batch_wise_valuation_after_backdated_entry_in_another_batch(self):
		item_code = self.batch_item_code
		batch1 = self.receive(10, 100, self.day1, "10:00:00", item_code=item_code).items[0].batch_no
		out = self.issue(5, self.day2, "10:00:00", item_code=item_code, batch_no=batch1)

		self.receive(10, 200, self.day1, "11:00:00", item_code=item_code)

		# the other batch changes the total, not the value issued from this batch
		sle = self.get_ledger(out)
		self.assertAlmostEqual(flt(sle.stock_value_difference), -500, places=2)
		self.assertEqual(flt(sle.batch_qty_after_transaction), 5)
		self.assertAlmostEqual(flt(sle.batch_stock_value), 500, places=2)
		self.assert_ledger(out, 15, 2500 / 15, 2500)

	def test_stock_reconciliation_without_rate_after_backdated_entry(self):
		self.receive(10, 100, self.day1, "10:00:00")
		reconciliation = create_stock_reconciliation(item_code=self.item_code, warehouse=WAREHOUSE, qty=8,
			posting_date=self.day2, posting_time="10:00:00")
		out = self.issue(2, self.day2, "11:00:00")

		self.assertEqual(flt(self.get_ledger(reconciliation).actual_qty), -2)
		self.assert_ledger(reconciliation, 8, 100, 800)
		self.assert_ledger(out, 6, 100, 600)

		# the reconciliation still sets the qty, and keeps the rate it is reposted with
		self.receive(10, 200, self.day1, "11:00:00")

		self.assertEqual(flt(self.get_ledger(reconciliation).actual_qty), -12)
		self.assert_ledger(reconciliation, 8, 150, 1200)
		self.assert_ledger(out, 6, 150, 900)
		self.assert_bin_qty(6)

	def test_serial_no_issue_value_follows_landed_cost(self):
		receipt = self.make_perpetual_receipt(2, 100, item_code=self.serial_item_code,
			serial_no="_TSLE-LCV-SR-1\n_TSLE-LCV-SR-2")
		out = self.issue(1, self.day2, "10:00:00", item_code=self.serial_item_code, serial_no="_TSLE-LCV-SR-1",
			warehouse=PERPETUAL_WAREHOUSE)
		self.assert_issue_value(out, 100)

		lcv = submit_landed_cost_voucher("Purchase Receipt", receipt.name, charges=50)

		# a serial no goes out at the value it came in at, which the landed cost raised to 125
		self.assert_issue_value(out, 125)
		self.assert_ledger(out, 1, 125, 125)

		lcv.cancel()

		self.assert_issue_value(out, 100)

	def test_serial_no_transfer_chain_follows_landed_cost(self):
		target_warehouse = "Finished Goods - TCP1"
		receipt = self.make_perpetual_receipt(2, 100, item_code=self.serial_item_code,
			serial_no="_TSLE-CHAIN-SR-1\n_TSLE-CHAIN-SR-2")
		transfer = make_stock_entry(item_code=self.serial_item_code, source=PERPETUAL_WAREHOUSE, target=target_warehouse,
			qty=1, serial_no="_TSLE-CHAIN-SR-1", posting_date=self.day2, posting_time="10:00:00")
		out = self.issue(1, self.day2, "11:00:00", item_code=self.serial_item_code, serial_no="_TSLE-CHAIN-SR-1",
			warehouse=target_warehouse)

		self.assertAlmostEqual(flt(self.get_ledger(transfer, warehouse=target_warehouse).incoming_rate), 100, places=2)
		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -100, places=2)

		lcv = submit_landed_cost_voucher("Purchase Receipt", receipt.name, charges=50)

		# the transfer takes the serial no's new value, and the issue in the target warehouse follows
		self.assertAlmostEqual(flt(self.get_ledger(transfer, warehouse=target_warehouse).incoming_rate), 125, places=2)
		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -125, places=2)

		lcv.cancel()

		self.assertAlmostEqual(flt(self.get_ledger(transfer, warehouse=target_warehouse).incoming_rate), 100, places=2)
		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -100, places=2)

	def test_serial_no_issue_value_after_backdated_receipt_of_another_serial_no(self):
		self.receive(1, 100, self.day1, "10:00:00", item_code=self.serial_item_code, serial_no="_TSLE-BD-SR-1")
		out = self.issue(1, self.day2, "10:00:00", item_code=self.serial_item_code, serial_no="_TSLE-BD-SR-1")
		self.assert_ledger(out, 0, 100, 0)

		backdated = self.receive(1, 300, self.day1, "11:00:00", item_code=self.serial_item_code,
			serial_no="_TSLE-BD-SR-2")

		# the issued serial no keeps its own value; what's left is the other one
		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -100, places=2)
		self.assert_ledger(out, 1, 300, 300)

		backdated.cancel()

		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -100, places=2)
		self.assert_ledger(out, 0, 100, 0)

	def test_sales_invoice_return_rate_follows_invoice(self):
		self.receive(10, 100, self.day1, "10:00:00")
		sales_invoice = self.submit_at(create_sales_invoice(item_code=self.item_code, qty=4, rate=150, update_stock=1,
			do_not_save=True), self.day2, "10:00:00")
		sales_return = self.make_return(make_sales_invoice_return(sales_invoice.name), -2, self.day2, "11:00:00")

		self.assertAlmostEqual(flt(self.get_ledger(sales_return).incoming_rate), 100, places=2)

		backdated = self.receive(10, 200, self.day1, "11:00:00")

		self.assertAlmostEqual(flt(self.get_ledger(sales_return).incoming_rate), 150, places=2)
		self.assert_ledger(sales_return, 18, 150, 2700)

		backdated.cancel()

		self.assertAlmostEqual(flt(self.get_ledger(sales_return).incoming_rate), 100, places=2)
		self.assert_ledger(sales_return, 8, 100, 800)

	def test_purchase_invoice_return_rate_follows_landed_cost(self):
		purchase_invoice = self.submit_at(create_purchase_invoice(update_stock=1, company=PERPETUAL_COMPANY,
			warehouse=PERPETUAL_WAREHOUSE, supplier_warehouse="Work In Progress - TCP1", cost_center="Main - TCP1",
			expense_account="_Test Account Cost for Goods Sold - TCP1", item_code=self.item_code, qty=10, rate=100,
			do_not_save=True), self.day1, "10:00:00")
		debit_note = self.make_return(make_debit_note(purchase_invoice.name), -2, self.day2, "10:00:00")
		self.assertAlmostEqual(flt(self.get_ledger(debit_note).stock_value_difference), -200, places=2)

		lcv = submit_landed_cost_voucher("Purchase Invoice", purchase_invoice.name, charges=50)

		# returned at the invoice's new rate
		self.assertAlmostEqual(flt(self.get_ledger(debit_note).stock_value_difference), -210, places=2)
		self.assert_ledger(debit_note, 8, 105, 840)

		lcv.cancel()

		self.assertAlmostEqual(flt(self.get_ledger(debit_note).stock_value_difference), -200, places=2)

	def check_bundle_return(self, make_delivery, make_return_doc):
		"""Components of a bundle come back at the cost each was delivered at, also when it changes later"""
		bundle_item = make_item("_Test Stock Ledger Bundle", {"is_stock_item": 0}).name
		make_product_bundle(bundle_item, [self.item_code, self.fifo_item_code], qty=2)
		for item_code, rate in ((self.item_code, 100), (self.fifo_item_code, 10)):
			self.receive(10, rate, self.day1, "10:00:00", item_code=item_code)

		delivery = self.submit_at(make_delivery(bundle_item), self.day2, "10:00:00")
		for item_code in (self.item_code, self.fifo_item_code):
			self.receive(10, 500, self.day2, "10:30:00", item_code=item_code)
		sales_return = self.make_return(make_return_doc(delivery.name), -1, self.day2, "11:00:00")

		def assert_rates(*rates):
			for item_code, rate in zip((self.item_code, self.fifo_item_code), rates, strict=True):
				sle = frappe.db.get_value("Stock Ledger Entry", {"voucher_no": sales_return.name, "item_code": item_code},
					["actual_qty", "incoming_rate", "stock_value_difference"], as_dict=1)
				self.assertEqual(sle.actual_qty, 2)
				self.assertAlmostEqual(sle.incoming_rate, rate, places=2)
				self.assertAlmostEqual(sle.stock_value_difference, 2 * rate, places=2)
			self.assert_ledger_adds_up([self.item_code, self.fifo_item_code])

		assert_rates(100, 10)

		backdated = self.receive(10, 200, self.day1, "11:00:00")
		assert_rates(150, 10)

		backdated_fifo = self.receive(10, 40, self.day1, "09:00:00", item_code=self.fifo_item_code)
		assert_rates(150, 40)

		backdated.cancel()
		backdated_fifo.cancel()
		assert_rates(100, 10)

	def test_bundle_return_rate_follows_delivery_note(self):
		self.check_bundle_return(
			lambda item_code: create_delivery_note(item_code=item_code, qty=2, do_not_save=True), make_sales_return)

	def test_bundle_return_rate_follows_sales_invoice(self):
		self.check_bundle_return(
			lambda item_code: create_sales_invoice(item_code=item_code, qty=2, update_stock=1, do_not_save=True),
			make_sales_invoice_return)

	def test_bundle_credit_note_rate_follows_delivery_note(self):
		def make_credit_note(delivery_note):
			sales_invoice = self.submit_at(make_sales_invoice(delivery_note), self.day2, "10:45:00")
			credit_note = make_sales_invoice_return(sales_invoice.name)
			credit_note.update_stock = 1
			return credit_note

		self.check_bundle_return(
			lambda item_code: create_delivery_note(item_code=item_code, qty=2, do_not_save=True), make_credit_note)

	def test_bundle_component_delivered_from_two_warehouses_returns_at_average_rate(self):
		self.receive(3, 100, self.day1, "10:00:00")
		self.receive(1, 200, self.day1, "10:00:00", warehouse=WAREHOUSE_2)
		bundle_item = make_item("_Test Stock Ledger Split Bundle", {"is_stock_item": 0}).name
		make_product_bundle(bundle_item, [self.item_code], qty=2)

		delivery_note = create_delivery_note(item_code=bundle_item, qty=2, do_not_submit=True)
		row = delivery_note.bundled_items[0]
		row.qty = 3
		delivery_note.append("bundled_items", row.as_dict(no_default_fields=True)).update({"qty": 1, "warehouse": WAREHOUSE_2})
		delivery_note.set_posting_time = 1
		delivery_note.posting_date = self.day2
		delivery_note.posting_time = "10:00:00"
		delivery_note.save()
		delivery_note.submit()
		self.assertAlmostEqual(flt(self.get_ledger(delivery_note, warehouse=WAREHOUSE).stock_value_difference), -300)
		self.assertAlmostEqual(flt(self.get_ledger(delivery_note, warehouse=WAREHOUSE_2).stock_value_difference), -200)

		sales_return = self.submit_at(make_sales_return(delivery_note.name), self.day2, "11:00:00")

		def assert_returned_rate(rate):
			sles = frappe.get_all("Stock Ledger Entry", filters={"voucher_no": sales_return.name},
				fields=["actual_qty", "incoming_rate"])
			self.assertEqual(sum(d.actual_qty for d in sles), 4)
			for d in sles:
				self.assertAlmostEqual(d.incoming_rate, rate, places=2)
			self.assert_ledger_adds_up([self.item_code])

		assert_returned_rate(125)

		# only one of the warehouses is revalued, 200 -> 300
		backdated = self.receive(1, 400, self.day1, "11:00:00", warehouse=WAREHOUSE_2)
		assert_returned_rate(150)

		backdated.cancel()
		assert_returned_rate(125)

	def test_bundle_component_delivered_from_two_batches_returns_at_each_batch_rate(self):
		batches = [self.make_batch(f"_TEST-BUNDLE-{i}") for i in (1, 2)]
		for batch_no, rate in zip(batches, (100, 200), strict=True):
			self.receive(5, rate, self.day1, "10:00:00", item_code=self.batch_item_code, batch_no=batch_no)

		bundle_item = make_item("_Test Stock Ledger Batch Bundle", {"is_stock_item": 0}).name
		make_product_bundle(bundle_item, [self.batch_item_code], qty=2)
		delivery_note = create_delivery_note(item_code=bundle_item, qty=2, do_not_submit=True)
		row = delivery_note.bundled_items[0]
		row.update({"qty": 3, "batch_no": batches[0]})
		delivery_note.append("bundled_items", row.as_dict(no_default_fields=True)).update({"qty": 1, "batch_no": batches[1]})
		delivery_note.update({"set_posting_time": 1, "posting_date": self.day2, "posting_time": "10:00:00"})
		delivery_note.save()
		delivery_note.submit()

		sales_return = self.submit_at(make_sales_return(delivery_note.name), self.day2, "11:00:00")

		def assert_returned_rates(*rates):
			sles = frappe.get_all("Stock Ledger Entry", filters={"voucher_no": sales_return.name},
				fields=["batch_no", "actual_qty", "incoming_rate", "batch_valuation_rate"], order_by="batch_no")
			self.assertEqual([(d.batch_no, d.actual_qty) for d in sles], [(batches[0], 3), (batches[1], 1)])
			for d, rate in zip(sles, rates, strict=True):
				self.assertAlmostEqual(d.incoming_rate, rate, places=2)
				self.assertAlmostEqual(d.batch_valuation_rate, rate, places=2)
			self.assert_ledger_adds_up([self.batch_item_code])

		assert_returned_rates(100, 200)

		# only the second batch is revalued, 200 -> 300
		backdated = self.receive(5, 400, self.day1, "11:00:00", item_code=self.batch_item_code, batch_no=batches[1])
		assert_returned_rates(100, 300)

		backdated.cancel()
		assert_returned_rates(100, 200)

	def check_purchase_return_with_rejected_qty(self, receipt, return_doc):
		accepted = {"warehouse": PERPETUAL_WAREHOUSE}
		rejected = {"warehouse": PERPETUAL_WAREHOUSE_2}
		self.assertEqual([self.get_ledger(receipt, **d).actual_qty for d in (accepted, rejected)], [6, 4])

		row = return_doc.items[0]
		self.assertEqual((row.qty, row.rejected_qty, row.received_qty), (-6, -4, -10))
		row.update({"qty": -2, "rejected_qty": -1, "received_qty": -3})
		self.submit_at(return_doc, self.day2, "10:00:00")

		def assert_returned_values(value):
			accepted_sle, rejected_sle = [self.get_ledger(return_doc, **d) for d in (accepted, rejected)]
			self.assertEqual((accepted_sle.actual_qty, rejected_sle.actual_qty), (-2, -1))
			self.assertAlmostEqual(flt(accepted_sle.stock_value_difference), value, places=2)
			self.assertEqual(flt(rejected_sle.stock_value_difference), 0)
			self.assert_ledger_adds_up([self.item_code])

		assert_returned_values(-200)

		# the accepted qty's rate goes from 100 to 110
		lcv = submit_landed_cost_voucher(receipt.doctype, receipt.name, charges=60)
		assert_returned_values(-220)

		lcv.cancel()
		assert_returned_values(-200)

	def test_purchase_return_of_receipt_with_rejected_qty(self):
		receipt = self.make_perpetual_receipt(6, 100, received_qty=10, rejected_warehouse=PERPETUAL_WAREHOUSE_2)
		self.check_purchase_return_with_rejected_qty(receipt, make_purchase_return(receipt.name))

	def test_debit_note_of_invoice_with_rejected_qty(self):
		purchase_invoice = create_purchase_invoice(update_stock=1, company=PERPETUAL_COMPANY,
			warehouse=PERPETUAL_WAREHOUSE, supplier_warehouse="Work In Progress - TCP1", cost_center="Main - TCP1",
			expense_account="_Test Account Cost for Goods Sold - TCP1", item_code=self.item_code, qty=6, rate=100,
			received_qty=10, rejected_qty=4, rejected_warehouse=PERPETUAL_WAREHOUSE_2, do_not_save=True)
		self.submit_at(purchase_invoice, self.day1, "10:00:00")
		self.check_purchase_return_with_rejected_qty(purchase_invoice, make_debit_note(purchase_invoice.name))

	def test_debit_note_revalues_receipt_and_reposts_later_entries(self):
		receipt = self.make_perpetual_receipt(10, 100)
		out = self.issue(4, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)

		invoice = make_purchase_invoice(receipt.name)
		invoice.insert()
		self.assertEqual(invoice.revalue_purchase_receipt, 0)
		invoice.submit()
		self.assert_issue_value(out, 400)

		# a debit note without stock lowers what the receipt was billed at: 1000 less 100
		debit_note = make_debit_note(invoice.name)
		debit_note.items[0].qty = -1
		debit_note.insert()
		self.assertEqual(debit_note.revalue_purchase_receipt, 1)
		debit_note.submit()

		self.assert_ledger(receipt, 10, 90, 900)
		self.assert_issue_value(out, 360)

		debit_note.cancel()

		self.assert_ledger(receipt, 10, 100, 1000)
		self.assert_issue_value(out, 400)

	def test_debit_note_revalues_invoice_that_updates_stock_and_reposts_later_entries(self):
		invoice = create_purchase_invoice(update_stock=1, company=PERPETUAL_COMPANY, warehouse=PERPETUAL_WAREHOUSE,
			supplier_warehouse="Work In Progress - TCP1", cost_center="Main - TCP1",
			expense_account="_Test Account Cost for Goods Sold - TCP1", item_code=self.item_code, qty=10, rate=100,
			do_not_save=True)
		self.submit_at(invoice, self.day1, "10:00:00")
		out = self.issue(4, self.day2, "10:00:00", warehouse=PERPETUAL_WAREHOUSE)
		self.assert_issue_value(out, 400)

		# the stock isn't returned, only 20 of each 100
		debit_note = make_debit_note(invoice.name)
		debit_note.update_stock = 0
		debit_note.items[0].rate = 20
		debit_note.insert()
		self.assertEqual(debit_note.revalue_purchase_receipt, 1)
		debit_note.submit()

		self.assert_ledger(invoice, 10, 80, 800)
		self.assert_issue_value(out, 320)
		self.assertEqual(self.get_gl_balances(invoice), {
			STOCK_ACCOUNT: 800,
			"Stock Received But Not Billed - TCP1": 200,
			invoice.credit_to: -1000,
		})
		self.assertEqual(self.get_gl_balances(debit_note), {
			"Stock Received But Not Billed - TCP1": -200,
			invoice.credit_to: 200,
		})

		debit_note.cancel()

		self.assert_ledger(invoice, 10, 100, 1000)
		self.assert_issue_value(out, 400)
		self.assertEqual(self.get_gl_balances(invoice), {STOCK_ACCOUNT: 1000, invoice.credit_to: -1000})

	def test_subcontracted_receipt_follows_supplied_raw_material(self):
		frappe.db.set_single_value("Buying Settings", "backflush_raw_materials_of_subcontract_based_on", "BOM")
		fg_item = make_item("_Test Stock Ledger Subcontracted Item", {
			"is_stock_item": 1,
			"is_sub_contracted_item": 1,
			"valuation_method": "Moving Average",
		}).name
		if not frappe.db.get_value("BOM", {"item": fg_item, "is_default": 1, "docstatus": 1}):
			make_bom(item=fg_item, raw_materials=[self.item_code], rm_qty=2, currency="INR")

		# raw material at the supplier
		self.receive(10, 100, self.day1, "10:00:00", warehouse=WAREHOUSE_2)
		receipt = make_purchase_receipt(item_code=fg_item, qty=4, rate=50, is_subcontracted=1,
			supplier_warehouse=WAREHOUSE_2, posting_date=self.day2, posting_time="10:00:00")
		self.assertEqual(flt(receipt.supplied_items[0].consumed_qty), 8)

		def assert_values(raw_material_rate):
			# the service charge of 200 plus the raw material consumed
			raw_material_value = 8 * raw_material_rate
			self.assertAlmostEqual(flt(self.get_ledger(receipt, warehouse=WAREHOUSE_2).stock_value_difference),
				-raw_material_value, places=2)
			self.assertAlmostEqual(flt(self.get_ledger(receipt, warehouse=WAREHOUSE).incoming_rate),
				(200 + raw_material_value) / 4, places=2)

		assert_values(100)

		backdated = self.receive(10, 200, self.day1, "11:00:00", warehouse=WAREHOUSE_2)
		assert_values(150)

		backdated.cancel()
		assert_values(100)

	def test_serial_no_stock_reconciliation_without_rate_after_backdated_entry(self):
		item_code = self.serial_item_code
		self.receive(1, 100, self.day1, "10:00:00", item_code=item_code, serial_no="_TSLE-RECO-SR-1")
		reconciliation = create_stock_reconciliation(item_code=item_code, warehouse=WAREHOUSE, qty=2,
			serial_no="_TSLE-RECO-SR-1\n_TSLE-RECO-SR-2", posting_date=self.day2, posting_time="10:00:00")
		out = self.issue(1, self.day2, "11:00:00", item_code=item_code, serial_no="_TSLE-RECO-SR-2")

		# a serial no added by the reconciliation comes in at the rate at that time
		self.assertAlmostEqual(flt(self.get_ledger(reconciliation).incoming_rate), 100, places=2)
		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -100, places=2)

		backdated = self.receive(1, 400, self.day1, "11:00:00", item_code=item_code, serial_no="_TSLE-RECO-SR-3")

		self.assertAlmostEqual(flt(self.get_ledger(reconciliation).incoming_rate), 250, places=2)
		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -250, places=2)

		backdated.cancel()

		self.assertAlmostEqual(flt(self.get_ledger(reconciliation).incoming_rate), 100, places=2)
		self.assertAlmostEqual(flt(self.get_ledger(out).stock_value_difference), -100, places=2)

	def test_batch_stock_reconciliation_after_backdated_entry(self):
		item_code = self.batch_item_code
		batch_no = self.receive(10, 100, self.day1, "10:00:00", item_code=item_code).items[0].batch_no
		reconciliation = create_stock_reconciliation(item_code=item_code, warehouse=WAREHOUSE, qty=8, batch_no=batch_no,
			posting_date=self.day2, posting_time="10:00:00")
		out = self.issue(2, self.day2, "11:00:00", item_code=item_code, batch_no=batch_no)

		def assert_values(reconciliation_qty, rate):
			sle = self.get_ledger(reconciliation)
			self.assertEqual(flt(sle.actual_qty), reconciliation_qty)
			self.assertEqual(flt(sle.batch_qty_after_transaction), 8)
			self.assertAlmostEqual(flt(sle.batch_valuation_rate), rate, places=2)

			sle = self.get_ledger(out)
			self.assertEqual(flt(sle.batch_qty_after_transaction), 6)
			self.assertAlmostEqual(flt(sle.batch_stock_value), 6 * rate, places=2)

		assert_values(-2, 100)

		# more of the same batch before the reconciliation: it still sets the batch qty, at the batch's new rate
		backdated = self.receive(10, 200, self.day1, "11:00:00", item_code=item_code, batch_no=batch_no)
		assert_values(-12, 150)

		backdated.cancel()
		assert_values(-2, 100)

	def test_batch_stock_reconciliation_with_rate_after_backdated_entry(self):
		item_code = self.batch_item_code
		batch_no = self.receive(10, 100, self.day1, "10:00:00", item_code=item_code).items[0].batch_no
		reconciliation = create_stock_reconciliation(item_code=item_code, warehouse=WAREHOUSE,
			batch_details={batch_no: (8, 120)}, posting_date=self.day2, posting_time="10:00:00")
		out = self.issue(2, self.day2, "11:00:00", item_code=item_code, batch_no=batch_no)

		def assert_values(reconciliation_qty):
			sle = self.get_ledger(reconciliation)
			self.assertEqual(flt(sle.actual_qty), reconciliation_qty)
			self.assertAlmostEqual(flt(sle.batch_stock_value), 960, places=2)

			# the issue after it is unchanged: the reconciliation resets the batch to its qty and rate
			sle = self.get_ledger(out)
			self.assertAlmostEqual(flt(sle.stock_value_difference), -240, places=2)
			self.assertAlmostEqual(flt(sle.batch_stock_value), 720, places=2)

		assert_values(-2)

		backdated = self.receive(10, 200, self.day1, "11:00:00", item_code=item_code, batch_no=batch_no)
		assert_values(-12)

		backdated.cancel()
		assert_values(-2)

	def get_ledger_values(self, item_codes):
		"""Everything the ledger calculates for the items, to compare before and after"""
		sles, bins = self.get_ledger_entries_and_bins(item_codes)
		for sle in sles:
			# landed costs make a receipt's entries again
			del sle["name"]

		return sles, bins

	def get_ledger_entries_and_bins(self, item_codes):
		sles = frappe.get_all("Stock Ledger Entry", filters={
			"item_code": ["in", item_codes],
			"is_cancelled": "No",
		}, fields=[
			"name", "item_code", "warehouse", "voucher_type", "voucher_no", "voucher_detail_no", "batch_no", "actual_qty",
			"incoming_rate", "outgoing_rate", "additional_cost", "qty_after_transaction", "valuation_rate", "stock_value",
			"stock_value_difference", "stock_queue", "batch_qty_after_transaction", "batch_valuation_rate",
			"batch_stock_value", "packed_qty_after_transaction", "total_packed_qty_after_transaction",
		], order_by="posting_date, posting_time, creation")

		bins = frappe.get_all("Bin", filters={"item_code": ["in", item_codes]}, fields=[
			"item_code", "warehouse", "actual_qty", "packed_qty", "valuation_rate", "stock_value",
		], order_by="item_code, warehouse")

		return sles, bins

	def assert_ledger_adds_up(self, item_codes):
		"""Balances follow from each entry's own qty and value, Bins from the last entry, and entries that take their
		value from others from those entries' current values"""
		sles, bins = self.get_ledger_entries_and_bins(item_codes)

		balances = {}
		sles_by_row = {}
		for sle in sles:
			balance = balances.setdefault((sle.item_code, sle.warehouse), frappe._dict(qty=0, value=0))
			balance.qty = flt(balance.qty + sle.actual_qty, 6)
			balance.value = flt(balance.value + sle.stock_value_difference, 6)
			self.assertAlmostEqual(sle.qty_after_transaction, balance.qty, places=6)
			self.assertAlmostEqual(sle.stock_value, balance.value, places=4)
			sles_by_row.setdefault((sle.voucher_type, sle.voucher_no, sle.voucher_detail_no), []).append(sle)

		for d in bins:
			balance = balances.get((d.item_code, d.warehouse)) or frappe._dict(qty=0, value=0)
			self.assertAlmostEqual(d.actual_qty, balance.qty, places=6)
			self.assertAlmostEqual(d.stock_value, balance.value, places=4)

		dependencies = frappe.get_all("Stock Ledger Entry Dependency", filters={
			"parent": ["in", [d.name for d in sles]],
		}, fields=[
			"parent", "dependent_voucher_type", "dependent_voucher_no", "dependent_voucher_detail_no", "dependency_type",
			"dependency_percentage", "dependency_qty_filter", "dependent_item_code", "dependent_warehouse",
			"dependent_batch_no",
		])

		expected_values = {}
		for d in dependencies:
			sle = next(sle for sle in sles if sle.name == d.parent)
			row = (d.dependent_voucher_type, d.dependent_voucher_no, d.dependent_voucher_detail_no)
			sources = [source for source in sles_by_row[row]
				if source.name != sle.name and is_dependency_source(d, source)]
			self.assertTrue(sources)

			value = -sum(source.stock_value_difference for source in sources)
			if d.dependency_type == "Rate":
				value = -value / sum(source.actual_qty for source in sources) * sle.actual_qty

			expected_values.setdefault(sle.name, flt(sle.additional_cost))
			expected_values[sle.name] += value * d.dependency_percentage / 100

		for sle in sles:
			if sle.name in expected_values:
				rate = sle.incoming_rate if sle.actual_qty > 0 else sle.outgoing_rate
				self.assertAlmostEqual(rate * sle.actual_qty, expected_values[sle.name], delta=0.01)

	def assert_moved_values(self, vouchers, values):
		"""Value each transfer takes out of its source and adds to its target, or each issue takes out"""
		for i, (voucher, value) in enumerate(zip(vouchers, values, strict=True)):
			row = voucher.items[0]
			sle = self.get_ledger(voucher, warehouse=row.s_warehouse)
			self.assertAlmostEqual(flt(sle.stock_value_difference), -value, places=2, msg=f"out of source, voucher {i + 1}")
			if row.t_warehouse:
				sle = self.get_ledger(voucher, warehouse=row.t_warehouse)
				self.assertAlmostEqual(flt(sle.stock_value_difference), value, places=2, msg=f"into target, voucher {i + 1}")

	def assert_row_values(self, voucher, voucher_detail_no, values):
		"""Value a row adds to, or takes out of, each warehouse"""
		for warehouse, value in values.items():
			sle = self.get_ledger(voucher, warehouse=warehouse, voucher_detail_no=voucher_detail_no)
			self.assertAlmostEqual(flt(sle.stock_value_difference), value, places=2, msg=f"{voucher.name}, {warehouse}")

	def make_batch(self, batch_id):
		batch = frappe.get_doc({"doctype": "Batch", "batch_id": batch_id, "item": self.batch_item_code})
		return batch.insert().name

	def make_movements(self, movements, **kwargs):
		"""Transfers, or issues when there's no target, an hour apart"""
		return [
			make_stock_entry(source=source, target=target, qty=qty, posting_date=self.day2, posting_time=f"{10 + i}:00:00",
				**kwargs)
			for i, (source, target, qty) in enumerate(movements)
		]

	def check_transfers_back_and_forth(self, item_code, backdated_rate, values, values_after_backdated,
			values_without_transfer_back, **kwargs):
		self.receive(10, 100, self.day1, "10:00:00", item_code=item_code, **kwargs)
		self.receive(5, 200, self.day1, "10:00:00", item_code=item_code, warehouse=WAREHOUSE_2, **kwargs)
		movements = self.make_movements([
			(WAREHOUSE, WAREHOUSE_2, 5),
			(WAREHOUSE_2, WAREHOUSE, 5),
			(WAREHOUSE, WAREHOUSE_2, 5),
			(WAREHOUSE_2, None, 2),
		], item_code=item_code, **kwargs)

		self.assert_moved_values(movements, values)
		self.assert_ledger_adds_up([item_code])
		original_values = self.get_ledger_values([item_code])

		# the change goes to the other warehouse, back, and there again
		backdated = self.receive(10, backdated_rate, self.day1, "09:00:00", item_code=item_code, **kwargs)
		self.assert_moved_values(movements, values_after_backdated)
		self.assert_ledger_adds_up([item_code])

		backdated.cancel()
		self.assertEqual(self.get_ledger_values([item_code]), original_values)

		# without the transfer back, the later ones go on with what's left in each warehouse
		movements.pop(1).cancel()
		self.assert_moved_values(movements, values_without_transfer_back)
		self.assert_ledger_adds_up([item_code])

	def test_transfers_back_and_forth_moving_average(self):
		self.check_transfers_back_and_forth(self.item_code, 200, [500, 750, 625, 275], [750, 875, 781.25, 331.25],
			[500, 500, 266.67])

	def test_transfers_back_and_forth_fifo(self):
		self.check_transfers_back_and_forth(self.fifo_item_code, 50, [500, 1000, 500, 200], [250, 1000, 250, 100],
			[500, 500, 400])

	def test_transfers_back_and_forth_batch(self):
		batch_no = self.make_batch("_TSLE-BATCH-1")

		# valued per batch, so another batch in the same warehouses makes no difference
		other_batch_no = self.make_batch("_TSLE-BATCH-2")
		for warehouse in (WAREHOUSE, WAREHOUSE_2):
			self.receive(1, 1000, self.day1, "08:00:00", item_code=self.batch_item_code, warehouse=warehouse,
				batch_no=other_batch_no)

		self.check_transfers_back_and_forth(self.batch_item_code, 200, [500, 750, 625, 275],
			[750, 875, 781.25, 331.25], [500, 500, 266.67], batch_no=batch_no)

	def check_hub_transfers(self, item_code, backdated_rate, values, values_after_backdated, **kwargs):
		"""One warehouse exchanging stock with two others, twice"""
		self.receive(20, 100, self.day1, "10:00:00", item_code=item_code, **kwargs)
		self.receive(5, 200, self.day1, "10:00:00", item_code=item_code, warehouse=WAREHOUSE_2, **kwargs)
		self.receive(5, 300, self.day1, "10:00:00", item_code=item_code, warehouse=WAREHOUSE_3, **kwargs)
		movements = self.make_movements([
			(WAREHOUSE, WAREHOUSE_2, 5),
			(WAREHOUSE, WAREHOUSE_3, 5),
			(WAREHOUSE_2, WAREHOUSE, 5),
			(WAREHOUSE_3, WAREHOUSE, 5),
			(WAREHOUSE, WAREHOUSE_2, 5),
			(WAREHOUSE, WAREHOUSE_3, 5),
			(WAREHOUSE_2, WAREHOUSE, 5),
			(WAREHOUSE_3, WAREHOUSE, 5),
			(WAREHOUSE, None, 4),
		], item_code=item_code, **kwargs)

		self.assert_moved_values(movements, values)
		self.assert_ledger_adds_up([item_code])
		original_values = self.get_ledger_values([item_code])

		backdated = self.receive(20, backdated_rate, self.day1, "09:00:00", item_code=item_code, **kwargs)
		self.assert_moved_values(movements, values_after_backdated)
		self.assert_ledger_adds_up([item_code])

		backdated.cancel()
		self.assertEqual(self.get_ledger_values([item_code]), original_values)

	def test_hub_transfers_moving_average(self):
		self.check_hub_transfers(self.item_code, 200, [500, 500, 750, 1000, 687.5, 687.5, 718.75, 843.75, 587.5],
			[750, 750, 875, 1125, 812.5, 812.5, 843.75, 968.75, 668.75])

	def test_hub_transfers_fifo(self):
		self.check_hub_transfers(self.fifo_item_code, 50, [500, 500, 1000, 1500, 500, 500, 500, 500, 800],
			[250, 250, 1000, 1500, 250, 250, 250, 250, 400])

	def test_hub_transfers_batch(self):
		self.check_hub_transfers(self.batch_item_code, 200,
			[500, 500, 750, 1000, 687.5, 687.5, 718.75, 843.75, 587.5],
			[750, 750, 875, 1125, 812.5, 812.5, 843.75, 968.75, 668.75], batch_no=self.make_batch("_TSLE-BATCH-1"))

	def test_serial_no_hub_transfers_follow_landed_cost(self):
		finished_goods, work_in_progress = "Finished Goods - TCP1", "Work In Progress - TCP1"
		receipt = self.make_perpetual_receipt(2, 100, item_code=self.serial_item_code,
			serial_no="_TSLE-HUB-SR-1\n_TSLE-HUB-SR-2")
		# keeps its own value while the others move through the same warehouses
		other = self.receive(1, 500, self.day1, "11:00:00", item_code=self.serial_item_code,
			warehouse=PERPETUAL_WAREHOUSE, serial_no="_TSLE-HUB-SR-3")

		movements = self.make_movements([
			(PERPETUAL_WAREHOUSE, finished_goods, 1),
			(finished_goods, PERPETUAL_WAREHOUSE, 1),
			(PERPETUAL_WAREHOUSE, work_in_progress, 1),
			(work_in_progress, PERPETUAL_WAREHOUSE, 1),
			(PERPETUAL_WAREHOUSE, finished_goods, 1),
			(finished_goods, None, 1),
		], item_code=self.serial_item_code, serial_no="_TSLE-HUB-SR-1")

		self.assert_moved_values(movements, [100] * 6)
		self.assert_ledger_adds_up([self.serial_item_code])
		original_values = self.get_ledger_values([self.serial_item_code])

		lcv = submit_landed_cost_voucher("Purchase Receipt", receipt.name, charges=50)

		self.assert_moved_values(movements, [125] * 6)
		self.assertAlmostEqual(flt(self.get_ledger(other).stock_value_difference), 500, places=2)
		self.assertAlmostEqual(flt(get_last_sle(self.serial_item_code, PERPETUAL_WAREHOUSE).stock_value), 625, places=2)
		self.assert_ledger_adds_up([self.serial_item_code])
		self.assert_issue_value(movements[-1], 125)

		lcv.cancel()
		self.assertEqual(self.get_ledger_values([self.serial_item_code]), original_values)

	def test_voucher_whose_rows_swap_stock_between_two_warehouses(self):
		self.receive(10, 100, self.day1, "10:00:00")
		self.receive(10, 200, self.day1, "10:00:00", warehouse=WAREHOUSE_2)

		swap = self.transfer(5, self.day2, "10:00:00", do_not_save=True)
		row = swap.append("items", swap.items[0].as_dict(no_default_fields=True))
		row.update({"s_warehouse": WAREHOUSE_2, "t_warehouse": WAREHOUSE, "qty": 3})
		swap.insert()
		swap.submit()

		issues = [
			self.issue(4, self.day2, "11:00:00"),
			self.issue(6, self.day2, "11:00:00", warehouse=WAREHOUSE_2),
		]

		def assert_values(row1_value, row2_value, issue_values):
			for row, value in zip(swap.items, (row1_value, row2_value), strict=True):
				for warehouse, sign in ((row.s_warehouse, -1), (row.t_warehouse, 1)):
					sle = self.get_ledger(swap, warehouse=warehouse, voucher_detail_no=row.name)
					self.assertAlmostEqual(flt(sle.stock_value_difference), sign * value, places=2)

			self.assert_moved_values(issues, issue_values)
			self.assert_ledger_adds_up([self.item_code])

		# both rows go out at each warehouse's rate before the swap
		assert_values(500, 600, [550, 950])
		original_values = self.get_ledger_values([self.item_code])

		backdated = self.receive(10, 200, self.day1, "11:00:00")
		assert_values(750, 600, [633.33, 1075])
		backdated.cancel()
		self.assertEqual(self.get_ledger_values([self.item_code]), original_values)

		backdated = self.receive(10, 100, self.day1, "11:00:00", warehouse=WAREHOUSE_2)
		assert_values(500, 450, [475, 831.82])
		backdated.cancel()
		self.assertEqual(self.get_ledger_values([self.item_code]), original_values)

		swap.cancel()
		self.assert_moved_values(issues, [400, 1200])
		self.assert_ledger_adds_up([self.item_code])

	def test_products_sharing_raw_materials_follow_backdated_changes(self):
		material1 = self.item_code
		material2, fg1, fg2, fg3 = (make_item(item_code, {"is_stock_item": 1, "valuation_method": "Moving Average"}).name
			for item_code in ("_Test Stock Ledger RM 2", "_Test Stock Ledger FG 1", "_Test Stock Ledger FG 2",
				"_Test Stock Ledger FG 3"))
		item_codes = [material1, material2, fg1, fg2, fg3]

		self.receive(10, 100, self.day1, "10:00:00", item_code=material1)
		self.receive(10, 10, self.day1, "10:00:00", item_code=material2)

		repack1 = self.repack([
			{"item_code": material1, "s_warehouse": WAREHOUSE, "qty": 4},
			{"item_code": material2, "s_warehouse": WAREHOUSE, "qty": 4},
			{"item_code": fg1, "t_warehouse": WAREHOUSE, "qty": 2},
		], self.day2, "10:00:00")
		repack2 = self.repack([
			{"item_code": material1, "s_warehouse": WAREHOUSE, "qty": 4},
			{"item_code": material2, "s_warehouse": WAREHOUSE, "qty": 6},
			{"item_code": fg2, "t_warehouse": WAREHOUSE, "qty": 4},
		], self.day2, "11:00:00")
		# made of both products, so both materials reach it twice
		repack3 = self.repack([
			{"item_code": fg1, "s_warehouse": WAREHOUSE, "qty": 1},
			{"item_code": fg2, "s_warehouse": WAREHOUSE, "qty": 2},
			{"item_code": fg3, "t_warehouse": WAREHOUSE, "qty": 1},
		], self.day2, "12:00:00")

		def assert_rates(fg1_rate, fg2_rate, fg3_rate):
			for repack, rate in ((repack1, fg1_rate), (repack2, fg2_rate), (repack3, fg3_rate)):
				sle = self.get_ledger(repack, voucher_detail_no=repack.items[2].name)
				self.assertAlmostEqual(flt(sle.incoming_rate), rate, places=2)

			self.assert_ledger_adds_up(item_codes)

		assert_rates(220, 115, 450)
		original_values = self.get_ledger_values(item_codes)

		# one material at 150
		backdated = self.receive(10, 200, self.day1, "11:00:00", item_code=material1)
		assert_rates(320, 165, 650)
		backdated.cancel()
		self.assertEqual(self.get_ledger_values(item_codes), original_values)

		# both in one voucher, the other at 20
		backdated = self.receive(10, 200, self.day1, "11:00:00", item_code=material1, do_not_save=True)
		row = backdated.append("items", backdated.items[0].as_dict(no_default_fields=True))
		row.update({"item_code": material2, "basic_rate": 30})
		backdated.insert()
		backdated.submit()
		assert_rates(340, 180, 700)
		backdated.cancel()
		self.assertEqual(self.get_ledger_values(item_codes), original_values)

	def check_stock_reconciliation_between_transfers(self, rate, values, values_after_backdated):
		self.receive(10, 100, self.day1, "10:00:00")
		transfer = self.transfer(5, self.day2, "10:00:00")
		reconciliation = create_stock_reconciliation(item_code=self.item_code, warehouse=WAREHOUSE_2, qty=8, rate=rate,
			posting_date=self.day2, posting_time="11:00:00")
		transfer_back = self.transfer(4, self.day2, "12:00:00", source=WAREHOUSE_2, target=WAREHOUSE)
		out = self.issue(3, self.day2, "13:00:00")

		def assert_values(transfer_value, reconciliation_value, transfer_back_value, issue_value):
			self.assert_moved_values([transfer, transfer_back, out], [transfer_value, transfer_back_value, issue_value])
			sle = self.get_ledger(reconciliation)
			self.assertEqual(flt(sle.actual_qty), 3)
			self.assertEqual(flt(sle.qty_after_transaction), 8)
			self.assertAlmostEqual(flt(sle.stock_value_difference), reconciliation_value, places=2)
			self.assert_ledger_adds_up([self.item_code])

		assert_values(*values)
		original_values = self.get_ledger_values([self.item_code])

		backdated = self.receive(10, 200, self.day1, "11:00:00")
		assert_values(*values_after_backdated)

		backdated.cancel()
		self.assertEqual(self.get_ledger_values([self.item_code]), original_values)

	def test_stock_reconciliation_with_rate_between_transfers(self):
		# what comes back has the rate the reconciliation sets, whatever went in
		self.check_stock_reconciliation_between_transfers(150, [500, 700, 600, 366.67], [750, 450, 600, 450])

	def test_stock_reconciliation_without_rate_between_transfers(self):
		self.check_stock_reconciliation_between_transfers(None, [500, 300, 400, 300], [750, 450, 600, 450])

	def get_negative_stock_message(self, method, *args, **kwargs):
		messages = []

		def call():
			try:
				method(*args, **kwargs)
			except NegativeStockError as e:
				messages.append(str(e))
				raise

		assert_raises_and_rollback(self, NegativeStockError, call)
		return frappe.utils.strip_html(messages[0])

	def make_two_item_receipt(self):
		receipt = self.receive(10, 100, self.day1, "10:00:00", do_not_save=True)
		row = receipt.append("items", receipt.items[0].as_dict(no_default_fields=True))
		row.item_code = self.fifo_item_code
		receipt.insert()
		receipt.submit()
		return receipt

	def test_negative_stock_message_with_shortages_of_two_items(self):
		self.make_two_item_receipt()

		def issue_both(first_item_code, first_qty, second_item_code, second_qty):
			issue = self.issue(first_qty, self.day2, "10:00:00", item_code=first_item_code, do_not_save=True)
			row = issue.append("items", issue.items[0].as_dict(no_default_fields=True))
			row.update({"item_code": second_item_code, "qty": second_qty})
			issue.insert()
			issue.submit()

		# the first row that's short, not the largest shortage
		message = self.get_negative_stock_message(issue_both, self.item_code, 12, self.fifo_item_code, 17)
		self.assertRegex(message, rf"^2(\.0+)? \S+ of .*{self.item_code}.* needed in .*{WAREHOUSE} to complete")

		message = self.get_negative_stock_message(issue_both, self.fifo_item_code, 17, self.item_code, 12)
		self.assertRegex(message, rf"^7(\.0+)? \S+ of .*{self.fifo_item_code}.* needed in .*{WAREHOUSE} to complete")

		message = self.get_negative_stock_message(issue_both, self.item_code, 10, self.fifo_item_code, 17)
		self.assertRegex(message, rf"^7(\.0+)? \S+ of .*{self.fifo_item_code}.* needed in .*{WAREHOUSE} to complete")

	def test_negative_stock_message_on_cancel_with_shortages_of_two_items(self):
		receipt = self.make_two_item_receipt()
		self.issue(4, self.day2, "10:00:00")
		issue = self.issue(6, self.day2, "09:00:00", item_code=self.fifo_item_code)

		# rows are cancelled in reverse, so it's the last one's
		message = self.get_negative_stock_message(receipt.cancel)
		self.assertRegex(message, rf"^6(\.0+)? \S+ of .*{self.fifo_item_code}.* needed in .*{issue.name}")

	def test_negative_stock_message_with_shortages_in_two_later_entries(self):
		self.receive(10, 100, self.day1, "10:00:00")
		first_short = self.issue(4, self.day2, "10:00:00")
		self.issue(5, self.day2, "11:00:00")

		# the largest shortage, at the first entry that's short
		message = self.get_negative_stock_message(self.issue, 8, self.day1, "11:00:00")
		self.assertRegex(message, rf"^7(\.0+)? \S+ of .*{self.item_code}.* needed in .*{first_short.name}")

	def test_repost_stock_corrects_warehouses_that_depend_on_it(self):
		self.receive(10, 100, self.day1, "10:00:00")
		self.receive(5, 200, self.day1, "10:00:00", warehouse=WAREHOUSE_2)
		self.make_movements([
			(WAREHOUSE, WAREHOUSE_2, 5),
			(WAREHOUSE_2, WAREHOUSE_3, 5),
			(WAREHOUSE_2, WAREHOUSE, 2),
			(WAREHOUSE, None, 1),
		], item_code=self.item_code)

		self.assert_ledger_adds_up([self.item_code])
		original_values = self.get_ledger_values([self.item_code])

		wrong_values = {"valuation_rate": 1, "stock_value": 1}
		frappe.db.set_value("Bin", {"item_code": self.item_code}, wrong_values)
		sles = frappe.get_all("Stock Ledger Entry", filters={
			"item_code": self.item_code,
			"voucher_type": "Stock Entry",
			"is_transfer": 1,
		}, pluck="name")
		self.assertEqual(len(sles), 6)
		for name in sles:
			frappe.db.set_value("Stock Ledger Entry", name, {**wrong_values, "stock_value_difference": 1})
		self.assertNotEqual(self.get_ledger_values([self.item_code]), original_values)

		repost_stock(self.item_code, WAREHOUSE)

		self.assertEqual(self.get_ledger_values([self.item_code]), original_values)

	def test_production_and_delivery_chain_with_gl_entries(self):
		make_test_packing_items()
		fg_item = make_item("_Test Stock Ledger FG 1", {"is_stock_item": 1, "valuation_method": "Moving Average"}).name
		item_codes = [self.item_code, fg_item, PACKING_MATERIAL]
		finished_goods, work_in_progress = "Finished Goods - TCP1", "Work In Progress - TCP1"
		perpetual_row = {"cost_center": "Main - TCP1", "expense_account": STOCK_ADJUSTMENT_ACCOUNT}

		receipt = self.make_perpetual_receipt(10, 100)
		self.receive(1, 30, self.day1, "11:00:00", item_code=PACKING_MATERIAL, warehouse=finished_goods)

		transfer = self.transfer(6, self.day2, "09:00:00", source=PERPETUAL_WAREHOUSE, target=work_in_progress)
		repack = self.repack([
			{"item_code": self.item_code, "s_warehouse": work_in_progress, "qty": 6, **perpetual_row},
			{"item_code": fg_item, "t_warehouse": finished_goods, "qty": 3, **perpetual_row},
		], self.day2, "10:00:00", company=PERPETUAL_COMPANY)

		packing_slip = create_packing_slip(items=[{
			"item_code": fg_item,
			"qty": 3,
			"source_warehouse": finished_goods,
		}], company=PERPETUAL_COMPANY, target_warehouse=PERPETUAL_WAREHOUSE, do_not_save=True)
		for d in packing_slip.packaging_items:
			d.source_warehouse = finished_goods
		self.submit_at(packing_slip, self.day2, "11:00:00")

		delivery_note = make_delivery_note_from_packing_slip(packing_slip.name)
		delivery_note.customer = "_Test Customer"
		self.submit_at(delivery_note, self.day2, "12:00:00")
		sales_return = self.make_return(make_sales_return(delivery_note.name), -1, self.day2, "13:00:00")

		vouchers = [receipt, transfer, repack, packing_slip, delivery_note, sales_return]
		cost_account = delivery_note.items[0].expense_account

		def assert_values(raw_material_value, fg_rate, delivered_value, returned_value):
			self.assert_moved_values([transfer], [raw_material_value])
			self.assertAlmostEqual(flt(self.get_ledger(repack, warehouse=finished_goods).incoming_rate), fg_rate, places=2)
			self.assertAlmostEqual(flt(self.get_ledger(delivery_note).stock_value_difference), -delivered_value, places=2)
			self.assertAlmostEqual(flt(self.get_ledger(sales_return).stock_value_difference), returned_value, places=2)

			self.assertEqual(self.get_gl_balances(delivery_note), {
				STOCK_ACCOUNT: -delivered_value,
				cost_account: delivered_value,
			})
			self.assertEqual(self.get_gl_balances(sales_return), {
				STOCK_ACCOUNT: returned_value,
				cost_account: -returned_value,
			})

			for voucher in vouchers:
				ledger_value = sum(frappe.get_all("Stock Ledger Entry", filters={"voucher_no": voucher.name},
					pluck="stock_value_difference"))
				self.assertAlmostEqual(self.get_gl_balances(voucher).get(STOCK_ACCOUNT, 0), ledger_value, places=2)

			self.assert_ledger_adds_up(item_codes)

		# 3 made of 600 of raw material, packed with 30 of packaging, and 1 of them returned
		assert_values(600, 200, 630, 210)
		original_values = self.get_ledger_values(item_codes)

		lcv = submit_landed_cost_voucher("Purchase Receipt", receipt.name, charges=500)
		assert_values(900, 300, 930, 310)

		lcv.cancel()
		assert_values(600, 200, 630, 210)
		self.assertEqual(self.get_ledger_values(item_codes), original_values)

	def count_recalculations(self, method, *args, **kwargs):
		"""How many times each entry is recalculated"""
		recalculated = Counter()
		process_sle = BinRepost.process_sle

		def process_and_count(bin_repost, sle):
			recalculated[sle.name] += 1
			process_sle(bin_repost, sle)

		with patch.object(BinRepost, "process_sle", process_and_count):
			method(*args, **kwargs)

		return recalculated

	def test_entries_recalculated_once_with_hub_transfers(self):
		for warehouse in (WAREHOUSE, WAREHOUSE_2, WAREHOUSE_3):
			self.receive(20, 100, self.day1, "10:00:00", warehouse=warehouse)

		route = [(WAREHOUSE, WAREHOUSE_2, 1), (WAREHOUSE, WAREHOUSE_3, 1), (WAREHOUSE_2, WAREHOUSE, 1),
			(WAREHOUSE_3, WAREHOUSE, 1)]
		self.make_movements(route * 3, item_code=self.item_code)

		recalculated = self.count_recalculations(self.receive, 10, 200, self.day1, "11:00:00")

		# the new receipt and both sides of 12 transfers
		self.assertEqual(len(recalculated), 25)
		self.assertEqual(set(recalculated.values()), {1})

	def test_entries_recalculated_once_with_shared_raw_materials(self):
		materials, products = ([make_item(f"_Test Stock Ledger {prefix} {i}", {
			"is_stock_item": 1,
			"valuation_method": "Moving Average",
		}).name for i in range(1, 4)] for prefix in ("RM", "FG"))

		def make_receipt(rate, posting_time):
			receipt = self.receive(10, rate, self.day1, posting_time, item_code=materials[0], do_not_save=True)
			for item_code in materials[1:]:
				row = receipt.append("items", receipt.items[0].as_dict(no_default_fields=True))
				row.item_code = item_code
			receipt.insert()
			receipt.submit()

		make_receipt(100, "10:00:00")
		for i, product in enumerate(products):
			self.repack([
				*({"item_code": item_code, "s_warehouse": WAREHOUSE, "qty": 1} for item_code in materials),
				{"item_code": product, "t_warehouse": WAREHOUSE, "qty": 1},
			], self.day2, f"{10 + i}:00:00")

		recalculated = self.count_recalculations(make_receipt, 200, "11:00:00")

		# 3 rows of the new receipt, and 4 entries of each of the 3 repacks
		self.assertEqual(len(recalculated), 15)
		self.assertEqual(set(recalculated.values()), {1})

	def test_voucher_with_several_items_and_warehouses(self):
		material1 = self.item_code
		material2, product = (make_item(item_code, {"is_stock_item": 1, "valuation_method": "Moving Average"}).name
			for item_code in ("_Test Stock Ledger RM 2", "_Test Stock Ledger FG 1"))
		item_codes = [material1, material2, product]

		def make_receipt(rates, posting_time):
			receipt = self.receive(10, rates[0], self.day1, posting_time, item_code=material1, do_not_save=True)
			# the last row is for the same item and warehouse as the first
			for item_code, warehouse, rate in zip(
				(material1, material2, material2, material1),
				(WAREHOUSE_2, WAREHOUSE, WAREHOUSE_3, WAREHOUSE),
				rates[1:],
				strict=True,
			):
				row = receipt.append("items", receipt.items[0].as_dict(no_default_fields=True))
				row.update({"item_code": item_code, "t_warehouse": warehouse, "basic_rate": rate})
			receipt.insert()
			receipt.submit()
			return receipt

		make_receipt([100, 400, 10, 20, 300], "10:00:00")

		material_transfer = self.transfer(10, self.day2, "10:00:00", item_code=material1)
		repack = self.repack([
			{"item_code": material1, "s_warehouse": WAREHOUSE_2, "qty": 4},
			{"item_code": material2, "s_warehouse": WAREHOUSE, "qty": 5},
			{"item_code": material2, "s_warehouse": WAREHOUSE_3, "qty": 5},
			{"item_code": product, "t_warehouse": WAREHOUSE, "qty": 5},
		], self.day2, "11:00:00")
		product_transfer = self.transfer(4, self.day2, "12:00:00", item_code=product, target=WAREHOUSE_3)
		issue = self.issue(2, self.day2, "13:00:00", item_code=product, warehouse=WAREHOUSE_3)

		def assert_values(product_value, moved_values):
			self.assert_ledger(repack, 5, product_value / 5, product_value, voucher_detail_no=repack.items[-1].name)
			self.assert_moved_values([material_transfer, product_transfer, issue], moved_values)
			self.assert_ledger_adds_up(item_codes)

		# made of 4 at 300, 5 at 10 and 5 at 20
		assert_values(1350, [2000, 1080, 540])
		original_values = self.get_ledger_values(item_codes)

		receipts = []
		recalculated = self.count_recalculations(
			lambda: receipts.append(make_receipt([500, 700, 30, 40, 700], "11:00:00")),
		)

		# 4 at 500, 5 at 20 and 5 at 30
		assert_values(2250, [4000, 1800, 900])
		# 5 rows of the new receipt, 4 of the repack, both sides of 2 transfers, and the issue
		self.assertEqual(len(recalculated), 14)
		self.assertEqual(set(recalculated.values()), {1})

		recalculated = self.count_recalculations(receipts[0].cancel)
		self.assertEqual(self.get_ledger_values(item_codes), original_values)
		self.assertEqual(len(recalculated), 9)
		self.assertEqual(set(recalculated.values()), {1})

	def test_negative_stock_message_names_first_row_when_another_is_short_earlier(self):
		self.make_two_item_receipt()
		self.issue(4, self.day2, "10:00:00", item_code=self.fifo_item_code)
		later_issue = self.issue(4, self.day2, "12:00:00")

		issue = self.issue(8, self.day1, "11:00:00", do_not_save=True)
		row = issue.append("items", issue.items[0].as_dict(no_default_fields=True))
		row.item_code = self.fifo_item_code

		def submit():
			issue.insert()
			issue.submit()

		message = self.get_negative_stock_message(submit)
		self.assertRegex(message, rf"^2(\.0+)? \S+ of .*{self.item_code}.* needed in .*{later_issue.name}")

	def set_ledger_time(self, voucher, warehouse, posting_time):
		frappe.db.set_value("Stock Ledger Entry", self.get_ledger(voucher, warehouse=warehouse).name, "posting_time",
			posting_time)

	def test_entry_dated_before_the_entry_it_depends_on(self):
		self.receive(10, 100, self.day1, "10:00:00")
		self.receive(5, 200, self.day1, "10:00:00", warehouse=WAREHOUSE_2)
		out = self.issue(5, self.day2, "10:00:00", warehouse=WAREHOUSE_2)
		transfer = self.transfer(5, self.day2, "12:00:00")

		# old data can have the incoming side before the outgoing one
		self.set_ledger_time(transfer, WAREHOUSE_2, "09:00:00")
		repost_stock(self.item_code, WAREHOUSE_2)
		self.assert_moved_values([transfer, out], [500, 750])

		self.receive(10, 200, self.day1, "11:00:00")

		self.assert_moved_values([transfer, out], [750, 875])
		self.assert_ledger_adds_up([self.item_code])

	def test_many_entries_dated_before_the_entries_they_depend_on(self):
		self.receive(20, 100, self.day1, "10:00:00")
		transfers = [self.transfer(2, self.day2, f"{12 + i}:00:00") for i in range(4)]
		out = self.issue(4, self.day2, "17:00:00", warehouse=WAREHOUSE_2)
		for i, transfer in enumerate(transfers):
			self.set_ledger_time(transfer, WAREHOUSE_2, f"{6 + i}:00:00")

		# the limit is for entries that depend on each other, not for how many are dated wrong
		with patch.object(StockLedgerRepost, "max_restarts", 1):
			self.receive(20, 300, self.day1, "11:00:00")

		self.assert_moved_values([*transfers, out], [400, 400, 400, 400, 800])
		self.assert_ledger_adds_up([self.item_code])

	def test_entry_dated_before_the_recalculated_ones(self):
		self.receive(10, 100, self.day1, "10:00:00")
		self.receive(10, 100, self.day1, "12:00:00")
		transfer = self.transfer(5, self.day2, "12:00:00")
		frappe.db.set_value("Stock Ledger Entry", self.get_ledger(transfer, warehouse=WAREHOUSE_2).name,
			"posting_date", self.day1)
		self.set_ledger_time(transfer, WAREHOUSE_2, "09:00:00")

		# recalculates the source from here, later than the target's entry
		self.receive(20, 300, self.day1, "13:00:00")

		self.assert_moved_values([transfer], [1000])
		self.assert_ledger_adds_up([self.item_code])

	def test_entry_dated_before_the_ones_recalculated_again(self):
		self.receive(50, 100, self.day1, "10:00:00")
		self.receive(50, 100, self.day1, "10:00:00", warehouse=WAREHOUSE_2)
		transfers = [self.transfer(10, self.day2, f"{12 + i}:00:00") for i in range(2)]
		next_transfer = self.transfer(10, self.day2, "18:00:00", source=WAREHOUSE_2, target=WAREHOUSE_3)

		self.set_ledger_time(transfers[0], WAREHOUSE_2, "04:00:00")
		self.set_ledger_time(transfers[1], WAREHOUSE_2, "05:00:00")
		self.set_ledger_time(next_transfer, WAREHOUSE_2, "10:00:00")
		self.set_ledger_time(next_transfer, WAREHOUSE_3, "03:00:00")
		repost_stock(self.item_code, WAREHOUSE_2)

		# each transfer restarts the second warehouse, the last time after the next transfer's incoming side
		self.receive(50, 300, self.day1, "11:00:00")

		self.assert_moved_values([*transfers, next_transfer], [2000, 2000, 1285.71])
		self.assert_ledger_adds_up([self.item_code])

	def test_product_dated_before_several_materials(self):
		warehouses = (WAREHOUSE, WAREHOUSE_2, WAREHOUSE_3)

		def make_receipt(rate, posting_time):
			receipt = self.receive(10, rate, self.day1, posting_time, do_not_save=True)
			for warehouse in warehouses[1:]:
				row = receipt.append("items", receipt.items[0].as_dict(no_default_fields=True))
				row.t_warehouse = warehouse
			receipt.insert()
			receipt.submit()

		make_receipt(100, "10:00:00")
		repack = self.repack([
			*({"item_code": self.item_code, "s_warehouse": warehouse, "qty": 1} for warehouse in warehouses),
			{"item_code": self.fifo_item_code, "t_warehouse": WAREHOUSE, "qty": 1},
		], self.day2, "10:00:00")
		product_sle = self.get_ledger(repack, voucher_detail_no=repack.items[-1].name).name
		frappe.db.set_value("Stock Ledger Entry", product_sle, "posting_time", "09:00:00")

		with patch.object(StockLedgerRepost, "max_restarts", 1):
			make_receipt(200, "11:00:00")

		self.assert_ledger(repack, 1, 450, 450, voucher_detail_no=repack.items[-1].name)
		self.assert_ledger_adds_up([self.item_code, self.fifo_item_code])

	def test_negative_stock_in_bin_that_depends_on_another(self):
		self.receive(10, 100, self.day1, "10:00:00")
		self.transfer(5, self.day2, "10:00:00")
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)
		self.issue(8, self.day2, "11:00:00", warehouse=WAREHOUSE_2)
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)

		def repost(**allow_negative_stock):
			stock_ledger_repost = StockLedgerRepost()
			for warehouse, allowed in allow_negative_stock.items():
				stock_ledger_repost.add_bin({
					"item_code": self.item_code,
					"warehouse": {"source": WAREHOUSE, "target": WAREHOUSE_2}[warehouse],
				}, allowed)
			stock_ledger_repost.run()

		# the target is short: allowed when it is for the source, and for the target itself if that's reposted too
		repost(source=True)
		repost(source=True, target=True)
		assert_raises_and_rollback(self, NegativeStockError, repost, source=False)
		assert_raises_and_rollback(self, NegativeStockError, repost, source=False, target=True)
		assert_raises_and_rollback(self, NegativeStockError, repost, source=True, target=False)

	def test_sales_return_dated_before_its_delivery(self):
		self.receive(10, 100, self.day1, "10:00:00")
		delivery_note = create_delivery_note(item_code=self.item_code, qty=4, rate=150, posting_date=self.day2,
			posting_time="10:00:00")
		sales_return = self.make_return(make_sales_return(delivery_note.name), -2, self.day2, "11:00:00")
		self.set_ledger_time(sales_return, WAREHOUSE, "09:00:00")

		recalculated = self.count_recalculations(self.receive, 10, 200, self.day1, "11:00:00")

		# in the same warehouse each depends on the other, so the return keeps the delivery's value from before
		self.assertEqual(set(recalculated.values()), {1})
		self.assertAlmostEqual(flt(self.get_ledger(sales_return).incoming_rate), 100, places=2)
		self.assert_ledger(sales_return, 22, 3200 / 22, 3200)
		self.assert_bin_qty(18)

	def test_entries_that_depend_on_each_other_in_a_cycle(self):
		self.receive(10, 100, self.day1, "10:00:00")
		self.receive(10, 200, self.day1, "10:00:00", warehouse=WAREHOUSE_2)
		self.transfer(5, self.day2, "10:00:00", source=WAREHOUSE_2, target=WAREHOUSE)
		transfer = self.transfer(5, self.day2, "12:00:00")
		self.set_ledger_time(transfer, WAREHOUSE_2, "09:00:00")

		with patch.object(StockLedgerRepost, "max_restarts", 5):
			with self.assertRaisesRegex(frappe.ValidationError, "depend on each other"):
				repost_stock(self.item_code, WAREHOUSE)


class TestConcurrentVouchers(FrappeTestCase):
	"""Vouchers that another user submits after a backdated one's transaction has started. They have to be committed, so
	they're deleted afterwards"""

	def setUp(self):
		self.item_code = make_item(f"_Test Concurrent {frappe.generate_hash(length=8)}", {
			"is_stock_item": 1,
			"valuation_method": "Moving Average",
		}).name
		self.vouchers = []
		self.addCleanup(self.delete_vouchers)
		self.day1 = add_days(nowdate(), -3)
		self.day2 = add_days(nowdate(), -2)
		self.receive("10:00:00", 100)

	def delete_vouchers(self):
		frappe.db.rollback()
		for doctype, name in reversed(self.vouchers):
			doc = frappe.get_doc(doctype, name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc(doctype, name, force=True)
		frappe.db.delete("Bin", {"item_code": self.item_code})
		frappe.delete_doc("Item", self.item_code, force=True)
		frappe.db.commit()

	def add(self, doc):
		self.vouchers.append((doc.doctype, doc.name))
		return doc

	def receive(self, posting_time, rate):
		return self.add(make_stock_entry(item_code=self.item_code, target=PERPETUAL_WAREHOUSE, qty=10, basic_rate=rate,
			posting_date=self.day1, posting_time=posting_time))

	def make_draft(self, **kwargs):
		return self.add(make_stock_entry(item_code=self.item_code, source=PERPETUAL_WAREHOUSE, qty=5,
			posting_date=self.day2, posting_time="10:00:00", do_not_submit=True, **kwargs))

	def backdate_while_submitting(self, *drafts):
		"""Two more receipts, in a transaction that started before the drafts were submitted. The rate goes from 100 to 200"""
		frappe.db.commit()
		if frappe.db.sql("show variables like 'innodb_snapshot_isolation'"):
			frappe.db.sql("set session innodb_snapshot_isolation = 0")
			self.addCleanup(frappe.db.sql, "set session innodb_snapshot_isolation = default")
		frappe.db.sql("select name from `tabStock Ledger Entry` limit 1")

		# secondary_connection() doesn't switch back the first time
		with self.primary_connection(), self.secondary_connection():
			for draft in drafts:
				frappe.get_doc(draft.doctype, draft.name).submit()
			frappe.db.commit()

		# the second one recalculates the same entries again
		self.receive("11:00:00", 200)
		self.receive("12:00:00", 300)
		frappe.db.commit()

	def get_stock_values(self, voucher):
		return dict(frappe.get_all("Stock Ledger Entry", filters={"voucher_no": voucher.name},
			fields=["warehouse", "stock_value_difference"], as_list=True))

	def get_balance(self, voucher, account):
		return sum(flt(d.debit) - flt(d.credit) for d in frappe.get_all("GL Entry", filters={
			"voucher_no": voucher.name,
			"account": account,
		}, fields=["debit", "credit"]))

	def test_transfer_gets_new_cost_in_both_warehouses(self):
		transfer = self.make_draft(target=PERPETUAL_WAREHOUSE_2)
		self.backdate_while_submitting(transfer)
		self.assertEqual(self.get_stock_values(transfer), {PERPETUAL_WAREHOUSE: -1000, PERPETUAL_WAREHOUSE_2: 1000})

	def test_issue_gets_gl_entries_at_new_cost(self):
		issue = self.make_draft()
		self.backdate_while_submitting(issue)
		self.assertEqual(self.get_stock_values(issue), {PERPETUAL_WAREHOUSE: -1000})
		self.assertEqual(self.get_balance(issue, STOCK_ACCOUNT), -1000)

	def test_invoice_clears_unbilled_stock_at_new_cost(self):
		def set_unbilled_stock_account(delivery_note):
			for d in delivery_note.items:
				d.unbilled_stock_account = "Cash - TCP1"

		with patch.object(DeliveryNote, "set_unbilled_stock_account", set_unbilled_stock_account):
			delivery_note = self.add(create_delivery_note(item_code=self.item_code, qty=5, rate=500,
				company=PERPETUAL_COMPANY, warehouse=PERPETUAL_WAREHOUSE, expense_account="Cost of Goods Sold - TCP1",
				cost_center="Main - TCP1", posting_date=self.day2, posting_time="10:00:00"))
			invoice = self.add(make_sales_invoice(delivery_note.name).insert())
			self.backdate_while_submitting(invoice)

		self.assertEqual(self.get_balance(delivery_note, "Cash - TCP1"), 1000)
		self.assertEqual(self.get_balance(invoice, "Cash - TCP1"), -1000)
