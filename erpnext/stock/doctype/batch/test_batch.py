# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe.exceptions import ValidationError
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, flt, today

from erpnext.stock.doctype.batch.batch import get_available_batches, get_batch_qty
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import set_perpetual_inventory
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry


class TestBatch(FrappeTestCase):

	def setUp(self):
		set_perpetual_inventory(0)

	def test_item_has_batch_enabled(self):
		self.assertRaises(ValidationError, frappe.get_doc({
			"doctype": "Batch",
			"name": "_test Batch",
			"item": "_Test Item",
		}).save)

	@classmethod
	def make_batch_item(cls, item_name):
		from erpnext.stock.doctype.item.test_item import make_item
		if not frappe.db.exists(item_name):
			return make_item(item_name, dict(has_batch_no=1, create_new_batch=1, is_stock_item=1))

	def test_purchase_receipt(self, batch_qty=100):
		"""Test automated batch creation from Purchase Receipt"""
		self.make_batch_item("ITEM-BATCH-1")

		receipt = frappe.get_doc(dict(
			doctype="Purchase Receipt",
			supplier="_Test Supplier",
			items=[
				dict(
					item_code="ITEM-BATCH-1",
					qty=batch_qty,
					rate=10,
					warehouse="Stores - WP",
				),
			],
		)).insert()
		receipt.submit()

		self.assertTrue(receipt.items[0].batch_no)
		self.assertEqual(get_batch_qty(receipt.items[0].batch_no,
			receipt.items[0].warehouse), batch_qty)

		return receipt

	def test_stock_entry_incoming(self):
		"""Test batch creation via Stock Entry (Work Order)"""

		self.make_batch_item("ITEM-BATCH-1")

		stock_entry = frappe.get_doc(dict(
			doctype="Stock Entry",
			purpose="Material Receipt",
			company="_Test Company",
			items=[
				dict(
					item_code="ITEM-BATCH-1",
					qty=90,
					t_warehouse="_Test Warehouse - _TC",
					cost_center="Main - _TC",
					rate=10,
				),
			],
		))

		stock_entry.set_stock_entry_type()
		stock_entry.insert()
		stock_entry.submit()

		self.assertTrue(stock_entry.items[0].batch_no)
		self.assertEqual(get_batch_qty(stock_entry.items[0].batch_no, stock_entry.items[0].t_warehouse), 90)

	def test_delivery_note(self):
		"""Test automatic batch selection for outgoing items"""
		batch_qty = 15
		receipt = self.test_purchase_receipt(batch_qty)
		item_code = "ITEM-BATCH-1"

		delivery_note = frappe.get_doc(dict(
			doctype="Delivery Note",
			customer="_Test Customer",
			company=receipt.company,
			items=[
				dict(
					item_code=item_code,
					qty=batch_qty,
					rate=10,
					warehouse=receipt.items[0].warehouse,
				),
			],
		))
		first_batch = get_available_batches(item_code, [receipt.items[0].warehouse])[0].batch_no
		delivery_note.auto_select_batches()  # done by the Auto Select Batches button
		delivery_note.insert()
		delivery_note.submit()

		# shipped from FEFO batch
		self.assertEqual(delivery_note.items[0].batch_no, first_batch)

	def test_auto_select_batches_shares_batch_qty_between_rows(self):
		"""Rows that aren't merged (paid and free) must not select more than the batch has between them"""
		item_code = "_Test Batch Split Item"
		self.make_batch_item(item_code)
		receipt = frappe.get_doc({
			"doctype": "Purchase Receipt",
			"supplier": "_Test Supplier",
			"items": [{"item_code": item_code, "qty": 15, "rate": 10, "warehouse": "Stores - WP"}],
		}).insert()
		receipt.submit()
		batch_no = receipt.items[0].batch_no

		delivery_note = frappe.get_doc({
			"doctype": "Delivery Note",
			"customer": "_Test Customer",
			"company": receipt.company,
			"items": [
				{"item_code": item_code, "qty": 10, "rate": 10, "warehouse": "Stores - WP"},
				{"item_code": item_code, "qty": 10, "rate": 0, "is_free_item": 1, "warehouse": "Stores - WP"},
			],
		})
		delivery_note.auto_select_batches()

		self.assertEqual(sum(d.qty for d in delivery_note.items if d.batch_no == batch_no), 15)

	def test_auto_select_issues_usable_batches_by_expiry_then_receipt(self):
		item_code = "_Test Batch Selection Item"
		self.make_batch_item(item_code)
		make_batch_with_stock(item_code, "_TBS Expired", expiry_date=add_days(today(), -1), days_ago=5)
		make_batch_with_stock(item_code, "_TBS Disabled", disabled=1, days_ago=5)
		make_batch_with_stock(item_code, "_TBS Oldest", days_ago=4)
		make_batch_with_stock(item_code, "_TBS Expiring", expiry_date=add_days(today(), 30), days_ago=1)
		make_batch_with_stock(item_code, "_TBS Expires Today", expiry_date=today(), days_ago=1)

		delivery_note = make_batch_delivery_note(item_code, 12)
		delivery_note.auto_select_batches()
		self.assertEqual([(d.batch_no, d.qty) for d in delivery_note.items], [
			("_TBS Expires Today", 5),
			("_TBS Expiring", 5),
			("_TBS Oldest", 2),
		])

	def test_auto_select_gives_whole_units_from_each_batch(self):
		item_code = "_Test Batch Whole Unit Item"
		make_item(item_code, {
			"is_stock_item": 1,
			"has_batch_no": 1,
			"stock_uom": "_Test UOM 1",
			"uom_conversion_graph": [{"from_qty": 1, "from_uom": "_Test UOM", "to_uom": "_Test UOM 1", "to_qty": 10}],
		})
		make_batch_with_stock(item_code, "_TBS Whole A", qty=15, days_ago=2)
		make_batch_with_stock(item_code, "_TBS Whole B", qty=15, days_ago=1)

		# _Test UOM must be a whole number: a unit doesn't come from two batches
		delivery_note = make_batch_delivery_note(item_code, 3, uom="_Test UOM", conversion_factor=10)
		delivery_note.auto_select_batches()
		self.assertEqual([(d.batch_no, d.qty) for d in delivery_note.items],
			[("_TBS Whole A", 1), ("_TBS Whole B", 1), (None, 1)])

	def test_auto_select_prefers_the_order_line_batches(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
		from erpnext.selling.doctype.sales_order.test_sales_order import make_back_to_back_batch

		item_code = "_Test Batch Order Line Item"
		so, own_batch = make_back_to_back_batch(item_code, ordered_qty=10, received_qty=6)
		make_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=10, basic_rate=10,
			posting_date=add_days(today(), -3))
		older_batch = get_available_batches(item_code, ["_Test Warehouse - _TC"])[0].batch_no

		delivery_note = make_delivery_note(so.name)
		delivery_note.auto_select_batches()
		self.assertEqual([(d.batch_no, d.qty) for d in delivery_note.items], [(own_batch, 6), (older_batch, 4)])

	def test_disabled_batch_is_not_delivered(self):
		item_code = "_Test Batch Disabled Item"
		self.make_batch_item(item_code)
		make_batch_with_stock(item_code, "_TBS Disabled Delivery", disabled=1)

		delivery_note = make_batch_delivery_note(item_code, 1)
		delivery_note.items[0].batch_no = "_TBS Disabled Delivery"
		self.assertRaisesRegex(ValidationError, "Row #1: .* is disabled", delivery_note.insert)

	def test_expired_batch_is_not_delivered(self):
		item_code = "_Test Batch Expired Delivery Item"
		self.make_batch_item(item_code)
		make_batch_with_stock(item_code, "_TBS Expired Delivery", expiry_date=add_days(today(), -1))
		make_batch_with_stock(item_code, "_TBS Expiring Delivery", expiry_date=today())

		delivery_note = make_batch_delivery_note(item_code, 1)
		delivery_note.items[0].batch_no = "_TBS Expired Delivery"
		self.assertRaisesRegex(ValidationError, "Row #1: .* has expired", delivery_note.insert)

		# usable on its expiry date
		delivery_note.items[0].batch_no = "_TBS Expiring Delivery"
		delivery_note.insert()

	def test_expired_batch_is_delivered_with_an_allowed_type(self):
		from erpnext.controllers.queries import get_batch_no

		item_code = "_Test Batch Expired Delivery Item"
		self.make_batch_item(item_code)
		batch_no = make_batch_with_stock(item_code, "_TBS Expired Allowed", expiry_date=add_days(today(), -1))
		make_transaction_type("_Test Sales")
		make_transaction_type("_Test Expired Sales", allow_expired_stock=1)

		def get_batches(transaction_type):
			return [d[0] for d in get_batch_no("Batch", "", "name", 0, 20, {
				"item_code": item_code, "posting_date": today(), "transaction_type": transaction_type,
			})]

		self.assertEqual(get_batches("_Test Sales"), [])
		self.assertEqual(get_batches("_Test Expired Sales"), [batch_no])

		delivery_note = make_batch_delivery_note(item_code, 1)
		delivery_note.items[0].batch_no = batch_no
		delivery_note.transaction_type = "_Test Sales"
		self.assertRaisesRegex(ValidationError, "Row #1: .* has expired", delivery_note.insert)

		delivery_note.transaction_type = "_Test Expired Sales"
		delivery_note.insert()
		delivery_note.submit()
		self.assertEqual(get_batch_qty(batch_no, "_Test Warehouse - _TC"), 4)

		frappe.db.set_value("Batch", batch_no, "disabled", 1)
		frappe.db.value_cache.clear()
		self.assertRaisesRegex(ValidationError, "Row #1: .* is disabled", frappe.copy_doc(delivery_note).insert)

	def test_batch_list_on_a_past_date(self):
		from erpnext.controllers.queries import get_batch_no

		item_code = "_Test Batch Past Date Item"
		self.make_batch_item(item_code)
		warehouse = "_Test Warehouse - _TC"
		batch_no = make_batch_with_stock(item_code, "_TBS Past Date", days_ago=5)
		used_up = make_batch_with_stock(item_code, "_TBS Past Date Used Up", days_ago=5)
		received_later = make_batch_with_stock(item_code, "_TBS Past Date Received Later")
		make_stock_entry(item_code=item_code, source=warehouse, qty=2, batch_no=batch_no)
		make_stock_entry(item_code=item_code, source=warehouse, qty=5, batch_no=used_up)

		def get_batches(**filters):
			filters.update({"item_code": item_code, "warehouse": warehouse})
			return {d[0]: flt(d[1].split()[0]) for d in get_batch_no("Batch", "", "name", 0, 20, filters)}

		self.assertEqual(get_batches(), {batch_no: 3, received_later: 5})
		# batches without stock are last
		self.assertEqual(list(get_batches(show_all=1)), [batch_no, received_later, used_up])
		self.assertEqual(get_batches(qty_as_on_date=add_days(today(), -2), qty_as_on_time="10:00:00"), {batch_no: 5})

	def test_stock_entry_outgoing(self):
		"""Test automatic batch selection for outgoing stock entry"""

		batch_qty = 16
		receipt = self.test_purchase_receipt(batch_qty)
		item_code = "ITEM-BATCH-1"

		stock_entry = frappe.get_doc(dict(
			doctype="Stock Entry",
			purpose="Material Issue",
			company=receipt.company,
			items=[
				dict(
					item_code=item_code,
					qty=batch_qty,
					s_warehouse=receipt.items[0].warehouse,
				),
			],
		))

		stock_entry.set_stock_entry_type()
		stock_entry.insert()
		first_batch = get_available_batches(item_code, [receipt.items[0].warehouse])[0].batch_no
		stock_entry.auto_select_batches()  # done by the Auto Select Batches button
		stock_entry.save()
		stock_entry.submit()

		# assert same batch is selected
		self.assertEqual(stock_entry.items[0].batch_no, first_batch)

	def test_batch_split(self):
		"""Test batch splitting"""
		receipt = self.test_purchase_receipt()
		from erpnext.stock.doctype.batch.batch import split_batch

		new_batch = split_batch(receipt.items[0].batch_no, "ITEM-BATCH-1", receipt.items[0].warehouse, 22)

		self.assertEqual(get_batch_qty(receipt.items[0].batch_no, receipt.items[0].warehouse), 78)
		self.assertEqual(get_batch_qty(new_batch, receipt.items[0].warehouse), 22)

	def test_get_batch_qty(self):
		"""Test getting batch quantities by batch_numbers, item_code or warehouse"""
		self.make_batch_item("ITEM-BATCH-2")
		self.make_new_batch_and_entry("ITEM-BATCH-2", "batch a", "_Test Warehouse - _TC")
		self.make_new_batch_and_entry("ITEM-BATCH-2", "batch b", "_Test Warehouse - _TC")

		self.assertEqual(get_batch_qty(item_code="ITEM-BATCH-2", warehouse="_Test Warehouse - _TC"),
			[{"batch_no": "batch a", "qty": 90.0}, {"batch_no": "batch b", "qty": 90.0}])

		self.assertEqual(get_batch_qty("batch a", "_Test Warehouse - _TC"), 90)

	def test_get_batch_qty_on_posting_date_and_time(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		item_code, batch_no, warehouse = "ITEM-BATCH-ON-DATE", "batch on date", "_Test Warehouse - _TC"
		self.make_batch_item(item_code)
		frappe.get_doc({"doctype": "Batch", "item": item_code, "batch_id": batch_no}).insert()
		make_stock_entry(item_code=item_code, target=warehouse, qty=90, basic_rate=10, batch_no=batch_no,
			posting_date="2026-11-10", posting_time="10:00:00")
		make_stock_entry(item_code=item_code, source=warehouse, qty=30, batch_no=batch_no,
			posting_date="2026-11-12", posting_time="10:00:00")

		def get_qty(posting_date, posting_time, **kwargs):
			return get_batch_qty(posting_date=posting_date, posting_time=posting_time, **kwargs)

		# batch and warehouse
		self.assertEqual(get_qty("2026-11-10", "09:59:59", batch_no=batch_no, warehouse=warehouse), 0)
		self.assertEqual(get_qty("2026-11-10", "10:00:00", batch_no=batch_no, warehouse=warehouse), 90)
		self.assertEqual(get_qty("2026-11-12", "10:00:00", batch_no=batch_no, warehouse=warehouse), 60)

		# batch only, by warehouse
		self.assertEqual(get_qty("2026-11-11", "00:00:00", batch_no=batch_no), [{"warehouse": warehouse, "qty": 90}])

		# item and warehouse, by batch
		self.assertEqual(get_qty("2026-11-11", "00:00:00", item_code=item_code, warehouse=warehouse),
			[{"batch_no": batch_no, "qty": 90}])

	@classmethod
	def make_new_batch_and_entry(cls, item_name, batch_name, warehouse):
		"""Make a new stock entry for given target warehouse and batch name of item"""

		if not frappe.db.exists("Batch", batch_name):
			batch = frappe.get_doc(dict(
				doctype="Batch",
				item=item_name,
				batch_id=batch_name,
			)).insert(ignore_permissions=True)
			batch.save()

		stock_entry = frappe.get_doc(dict(
			doctype="Stock Entry",
			purpose="Material Receipt",
			company="_Test Company",
			items=[
				dict(
					item_code=item_name,
					qty=90,
					t_warehouse=warehouse,
					cost_center="Main - _TC",
					rate=10,
					batch_no=batch_name,
					allow_zero_valuation_rate=1,
				),
			],
		))

		stock_entry.set_stock_entry_type()
		stock_entry.insert()
		stock_entry.submit()

	@change_settings("Stock Settings", {"use_naming_series": 1})
	def test_batch_name_with_naming_series(self):
		batch = self.make_new_batch("_Test Stock Item For Batch Test1")
		batch_name = batch.name

		self.assertTrue(batch_name.startswith("BATCH-"))

		batch.delete()
		batch = self.make_new_batch("_Test Stock Item For Batch Test2")

		self.assertEqual(batch_name, batch.name)

	def make_new_batch(self, item_name, batch_id=None, do_not_insert=0):
		batch = frappe.new_doc("Batch")
		item = self.make_batch_item(item_name)
		batch.item = item.name

		if batch_id:
			batch.batch_id = batch_id

		if not do_not_insert:
			batch.insert()

		return batch


def make_new_batch(**args):
	args = frappe._dict(args)

	try:
		batch = frappe.get_doc({
			"doctype": "Batch",
			"batch_id": args.batch_id,
			"item": args.item_code,
		}).insert()

	except frappe.DuplicateEntryError:
		batch = frappe.get_doc("Batch", args.batch_id)

	return batch


def make_batch_with_stock(item_code, batch_id, qty=5, expiry_date=None, disabled=0, days_ago=0,
		warehouse="_Test Warehouse - _TC"):
	batch = frappe.get_doc({"doctype": "Batch", "item": item_code, "batch_id": batch_id, "expiry_date": expiry_date}).insert()
	make_stock_entry(item_code=item_code, target=warehouse, qty=qty, basic_rate=10, batch_no=batch.name,
		posting_date=add_days(today(), -days_ago))
	if disabled:
		batch.db_set("disabled", 1)

	return batch.name


def make_batch_delivery_note(item_code, qty, uom=None, conversion_factor=1, warehouse="_Test Warehouse - _TC"):
	return frappe.get_doc({
		"doctype": "Delivery Note",
		"customer": "_Test Customer",
		"company": "_Test Company",
		"currency": "INR",
		"items": [{
			"item_code": item_code,
			"qty": qty,
			"uom": uom or frappe.get_cached_value("Item", item_code, "stock_uom"),
			"conversion_factor": conversion_factor,
			"rate": 10,
			"warehouse": warehouse,
		}],
	})


def make_transaction_type(name, **values):
	return frappe.get_doc({
		"doctype": "Transaction Type", "transaction_type_name": name, "selling": 1, "buying": 1, **values,
	}).insert()
