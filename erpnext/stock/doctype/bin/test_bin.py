# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import DEFAULT, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

import erpnext.stock.utils
from erpnext.stock.doctype.batch.test_batch import (
	make_batch_delivery_note,
	make_batch_with_stock,
	make_transaction_type,
)
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.packing_slip.test_packing_slip import (
	PACKED_WAREHOUSE,
	PACKING_MATERIAL,
	SOURCE_WAREHOUSE,
	create_packing_slip,
	make_test_packing_items,
)
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.stock_availability import get_stock_availability
from erpnext.stock.stock_balance import repost_stock, update_expired_qty_in_bins
from erpnext.stock.utils import get_bin

EXPIRY_ITEM = "_Test Bin Expired Qty Item"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"


class TestBin(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_bin")
		self.addCleanup(frappe.db.rollback, save_point="before_test_bin")

	def test_company_from_warehouse(self):
		item = make_item("_Test Bin Company Item", {"is_stock_item": 1}).name
		self.assertEqual(get_bin(item, "_Test Warehouse - _TC").company, "_Test Company")
		self.assertEqual(get_bin(item, "_Test Warehouse 2 - _TC1").company, "_Test Company 1")

	def test_bin_inserted_by_concurrent_request(self):
		item = make_item("_Test Bin Concurrent Item", {"is_stock_item": 1}).name
		existing_bin = get_bin(item, "_Test Warehouse - _TC")
		frappe.clear_messages()

		# As if a concurrent request inserted it after the lookup
		with patch.object(erpnext.stock.utils, "get_locked_bin", side_effect=[None, DEFAULT],
				wraps=erpnext.stock.utils.get_locked_bin):
			bin = get_bin(item, "_Test Warehouse - _TC")

		self.assertEqual(bin.name, existing_bin.name)
		self.assertEqual(frappe.db.count("Bin", {"item_code": item, "warehouse": "_Test Warehouse - _TC"}), 1)
		self.assertFalse(frappe.get_message_log())


class TestBinExpiredQty(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(EXPIRY_ITEM, {"is_stock_item": 1, "has_batch_no": 1, "create_new_batch": 0})

	def setUp(self):
		frappe.db.savepoint("before_test_bin_expired_qty")
		self.addCleanup(frappe.db.rollback, save_point="before_test_bin_expired_qty")

	def make_expired_batch(self, batch_id="_Test Bin Expired", **args):
		return make_batch_with_stock(EXPIRY_ITEM, batch_id, expiry_date=add_days(today(), -1), days_ago=5, **args)

	def assert_qty(self, actual_qty, expired_qty, warehouse=WAREHOUSE):
		bin = frappe.db.get_value("Bin", {"item_code": EXPIRY_ITEM, "warehouse": warehouse},
			["actual_qty", "expired_qty", "projected_qty"])
		self.assertEqual(bin, (actual_qty, expired_qty, actual_qty - expired_qty))
		self.assertEqual(get_stock_availability(EXPIRY_ITEM, warehouse).available_qty, actual_qty - expired_qty)

	def test_stock_movements(self):
		make_batch_with_stock(EXPIRY_ITEM, "_Test Bin Usable", qty=10, expiry_date=add_days(today(), 30))
		make_batch_with_stock(EXPIRY_ITEM, "_Test Bin No Expiry", qty=2)
		self.assert_qty(12, 0)

		batch_no = self.make_expired_batch()
		self.assert_qty(17, 5)

		# Usable stock sold
		make_stock_entry(item_code=EXPIRY_ITEM, source=WAREHOUSE, qty=4, batch_no="_Test Bin Usable")
		self.assert_qty(13, 5)

		# Expired stock moved, sold, and the sale cancelled
		make_stock_entry(item_code=EXPIRY_ITEM, source=WAREHOUSE, target=OTHER_WAREHOUSE, qty=1, batch_no=batch_no)
		self.assert_qty(12, 4)
		self.assert_qty(1, 1, warehouse=OTHER_WAREHOUSE)

		make_transaction_type("_Test Bin Expired Sales", allow_expired_stock=1)
		delivery_note = make_batch_delivery_note(EXPIRY_ITEM, 3)
		delivery_note.items[0].batch_no = batch_no
		delivery_note.transaction_type = "_Test Bin Expired Sales"
		delivery_note.insert()
		delivery_note.submit()
		self.assert_qty(9, 1)

		delivery_note.cancel()
		self.assert_qty(12, 4)

	def test_stock_expires_overnight(self):
		make_batch_with_stock(EXPIRY_ITEM, "_Test Bin Expiring", expiry_date=today())

		# Usable through its expiry date
		update_expired_qty_in_bins()
		self.assert_qty(5, 0)

		with self.freeze_time(add_days(today(), 1)):
			update_expired_qty_in_bins()
			self.assert_qty(5, 5)

		# The job also corrects what is no longer expired
		update_expired_qty_in_bins()
		self.assert_qty(5, 0)

	def test_job_continues_after_a_failure(self):
		from erpnext.stock import stock_balance

		self.make_expired_batch()
		self.make_expired_batch("_Test Bin Expired Other", warehouse=OTHER_WAREHOUSE)
		frappe.db.set_value("Bin", {"item_code": EXPIRY_ITEM}, "expired_qty", 0)

		update_bin_expired_qty = stock_balance.update_bin_expired_qty

		def fail_for_first(item_warehouses):
			if item_warehouses == [(EXPIRY_ITEM, WAREHOUSE)]:
				raise frappe.QueryTimeoutError
			update_bin_expired_qty(item_warehouses)

		with (
			patch.object(stock_balance, "update_bin_expired_qty", side_effect=fail_for_first),
			patch.object(frappe.local.db, "rollback"),
		):
			update_expired_qty_in_bins()

		self.assertEqual(get_bin(EXPIRY_ITEM, WAREHOUSE).expired_qty, 0)
		self.assertEqual(get_bin(EXPIRY_ITEM, OTHER_WAREHOUSE).expired_qty, 5)

	def test_expiry_date_changed(self):
		batch = frappe.get_doc("Batch", self.make_expired_batch())
		make_stock_entry(item_code=EXPIRY_ITEM, source=WAREHOUSE, target=OTHER_WAREHOUSE, qty=2, batch_no=batch.name)

		for expiry_date, expired_qtys in (
			(add_days(today(), 1), (0, 0)),
			(add_days(today(), -1), (3, 2)),
			(None, (0, 0)),
		):
			with self.subTest(expiry_date=expiry_date):
				batch.expiry_date = expiry_date
				batch.save()
				self.assert_qty(3, expired_qtys[0])
				self.assert_qty(2, expired_qtys[1], warehouse=OTHER_WAREHOUSE)

	def test_expiry_date_changed_by_a_receipt(self):
		batch_no = self.make_expired_batch()

		receipt = make_purchase_receipt(item_code=EXPIRY_ITEM, warehouse=OTHER_WAREHOUSE, qty=1, do_not_save=True)
		receipt.items[0].update({"batch_no": batch_no, "batch_expiry_date": add_days(today(), 30)})
		receipt.insert()
		receipt.submit()

		self.assert_qty(5, 0)
		self.assert_qty(1, 0, warehouse=OTHER_WAREHOUSE)

	def test_packed_stock_is_left_out(self):
		make_test_packing_items()
		make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=1, basic_rate=10)
		batch = frappe.get_doc("Batch", make_batch_with_stock(EXPIRY_ITEM, "_Test Bin Packed", days_ago=5,
			warehouse=SOURCE_WAREHOUSE))
		create_packing_slip(items=[{"item_code": EXPIRY_ITEM, "qty": 3, "batch_no": batch.name}])

		batch.expiry_date = add_days(today(), -1)
		batch.save()
		self.assertEqual(get_bin(EXPIRY_ITEM, SOURCE_WAREHOUSE).expired_qty, 2)
		self.assertEqual(get_bin(EXPIRY_ITEM, PACKED_WAREHOUSE).expired_qty, 0)

	def test_repost(self):
		self.make_expired_batch()
		for only_bin in (False, True):
			with self.subTest(only_bin=only_bin):
				get_bin(EXPIRY_ITEM, WAREHOUSE).db_set({"expired_qty": 1, "projected_qty": 4})
				repost_stock(EXPIRY_ITEM, WAREHOUSE, only_bin=only_bin)
				self.assert_qty(5, 5)
