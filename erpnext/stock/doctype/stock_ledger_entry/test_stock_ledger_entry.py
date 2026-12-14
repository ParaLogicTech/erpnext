# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt

# test_records = frappe.get_test_records('Stock Ledger Entry')


class TestStockLedgerEntry(FrappeTestCase):
	def test_batch_is_refused_after_its_expiry_date(self):
		item_code = make_item("_Test SLE Expiry Batch Item", {"has_batch_no": 1, "is_stock_item": 1}).name

		def receive_into_batch(batch_id, expiry_date):
			batch_no = frappe.get_doc({
				"doctype": "Batch", "item": item_code, "batch_id": batch_id, "expiry_date": expiry_date,
			}).insert().name

			purchase_receipt = make_purchase_receipt(item_code=item_code, qty=1, do_not_submit=True)
			purchase_receipt.items[0].batch_no = batch_no
			purchase_receipt.save()
			return purchase_receipt

		purchase_receipt = receive_into_batch("_TBS SLE Expired", add_days(today(), -1))
		self.assertRaisesRegex(frappe.ValidationError, "has expired", purchase_receipt.submit)

		# usable on its expiry date
		purchase_receipt = receive_into_batch("_TBS SLE Expiring Today", today())
		purchase_receipt.submit()
		self.assertEqual(purchase_receipt.docstatus, 1)
