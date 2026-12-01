# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from erpnext.stock.report.batch_item_expiry_status.batch_item_expiry_status import execute

ITEM = "_Test Batch Expiry Item"
BATCH = "_Test Batch Expiry Batch"
WAREHOUSE = "_Test Warehouse - _TC"


class TestBatchItemExpiryStatus(FrappeTestCase):
	def setUp(self):
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		frappe.db.savepoint("before_test_batch_item_expiry_status")
		self.addCleanup(frappe.db.rollback, save_point="before_test_batch_item_expiry_status")

		make_item(ITEM, {"has_batch_no": 1, "is_stock_item": 1})
		frappe.get_doc({"doctype": "Batch", "item": ITEM, "batch_id": BATCH, "expiry_date": add_days(nowdate(), 10)}).insert()
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=5, basic_rate=10, batch_no=BATCH, posting_date="2026-11-10")

	def test_batches_received_up_to_date(self):
		def get_batches(to_date):
			data = execute({"from_date": "2026-11-01", "to_date": to_date})[1]
			return [row for row in data if row[0] == ITEM]

		self.assertEqual(get_batches("2026-11-09"), [])
		self.assertEqual(get_batches("2026-11-10"),
			[[ITEM, ITEM, ITEM, WAREHOUSE, BATCH, getdate(add_days(nowdate(), 10)), 10]])
