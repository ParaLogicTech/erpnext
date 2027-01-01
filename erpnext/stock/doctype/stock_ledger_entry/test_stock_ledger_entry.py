# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from erpnext.stock.doctype.batch.test_batch import make_transaction_type
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt

# test_records = frappe.get_test_records('Stock Ledger Entry')


class TestStockLedgerEntry(FrappeTestCase):
	def test_batch_is_refused_after_its_expiry_date(self):
		item_code = make_item("_Test SLE Expiry Batch Item", {"has_batch_no": 1, "is_stock_item": 1}).name

		purchase_receipt = make_batch_receipt(item_code, "_TBS SLE Expired", expiry_date=add_days(today(), -1))
		self.assertRaisesRegex(frappe.ValidationError, "has expired", purchase_receipt.submit)

		# bought with a type that allows it
		purchase_receipt = make_batch_receipt(item_code, "_TBS SLE Expired Allowed", expiry_date=add_days(today(), -1))
		make_transaction_type("_Test Expired Purchase", allow_expired_stock=1)
		purchase_receipt.transaction_type = "_Test Expired Purchase"
		purchase_receipt.submit()
		self.assertEqual(purchase_receipt.docstatus, 1)

		# usable on its expiry date
		purchase_receipt = make_batch_receipt(item_code, "_TBS SLE Expiring Today", expiry_date=today())
		purchase_receipt.submit()
		self.assertEqual(purchase_receipt.docstatus, 1)

		# cancelled even if the expiry date has moved before the posting date since
		batch_no = purchase_receipt.items[0].batch_no
		frappe.db.set_value("Batch", batch_no, "expiry_date", add_days(today(), -1))
		frappe.db.value_cache.clear()
		purchase_receipt.cancel()
		self.assertEqual(purchase_receipt.docstatus, 2)

	def test_batch_must_be_of_the_item(self):
		item_code = make_item("_Test SLE Batch Item", {"has_batch_no": 1, "is_stock_item": 1}).name
		other_item_code = make_item("_Test SLE Other Batch Item", {"has_batch_no": 1, "is_stock_item": 1}).name

		purchase_receipt = make_batch_receipt(item_code, "_TBS SLE Other Item", batch_item_code=other_item_code)
		self.assertRaisesRegex(frappe.ValidationError, "not a valid Batch Number", purchase_receipt.submit)


def make_batch_receipt(item_code, batch_id, expiry_date=None, batch_item_code=None):
	"""A saved Purchase Receipt of the item into a new batch, of another item if given"""
	batch_no = frappe.get_doc({
		"doctype": "Batch", "item": batch_item_code or item_code, "batch_id": batch_id, "expiry_date": expiry_date,
	}).insert().name

	purchase_receipt = make_purchase_receipt(item_code=item_code, qty=1, do_not_submit=True)
	purchase_receipt.items[0].batch_no = batch_no
	purchase_receipt.save()
	return purchase_receipt
