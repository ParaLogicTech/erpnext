import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, nowdate

from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.packing_slip.test_packing_slip import (
	PACKED_ITEM,
	PACKED_WAREHOUSE,
	PACKING_MATERIAL,
	SOURCE_WAREHOUSE,
	create_packing_slip,
	make_test_packing_items,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation import create_stock_reconciliation
from erpnext.stock.stock_ledger import (
	NegativeStockError,
	get_previous_sle,
	get_stock_ledger_entries,
	get_valuation_rate,
)
from erpnext.stock.utils import get_incoming_rate, get_unpacked_balance_qty
from erpnext.tests.utils import assert_raises_and_rollback, rollback_to_savepoint

WAREHOUSE = "_Test Warehouse - _TC"
WAREHOUSE_2 = "_Test Warehouse 1 - _TC"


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

	def repack(self, rows, posting_date, posting_time):
		stock_entry = frappe.new_doc("Stock Entry")
		stock_entry.purpose = "Repack"
		stock_entry.company = "_Test Company"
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

	def transfer(self, qty, posting_date, posting_time, item_code=None, **kwargs):
		return make_stock_entry(item_code=item_code or self.item_code, source=WAREHOUSE, target=WAREHOUSE_2, qty=qty,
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

	def test_packed_qty_is_kept_per_batch_and_packing_slip(self):
		make_test_packing_items()
		make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=1, basic_rate=10)
		batch1 = self.receive(10, 100, self.day1, "10:00:00", item_code=self.batch_item_code,
			warehouse=SOURCE_WAREHOUSE).items[0].batch_no
		batch2 = self.receive(10, 200, self.day1, "10:00:00", item_code=self.batch_item_code,
			warehouse=SOURCE_WAREHOUSE).items[0].batch_no

		ps = create_packing_slip(items=[
			{"item_code": self.batch_item_code, "qty": 3, "batch_no": batch1},
			{"item_code": self.batch_item_code, "qty": 4, "batch_no": batch2},
		])

		for row, packed_qty in zip(ps.items, (3, 4), strict=True):
			sle = self.get_ledger(ps, warehouse=PACKED_WAREHOUSE, voucher_detail_no=row.name)
			self.assertEqual(flt(sle.packed_qty_after_transaction), packed_qty)
			self.assertEqual(flt(sle.batch_qty_after_transaction), packed_qty)

		self.assertEqual(get_unpacked_balance_qty(self.batch_item_code, PACKED_WAREHOUSE, batch_no=batch1), 0)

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
