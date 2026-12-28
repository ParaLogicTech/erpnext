# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_days, getdate, nowdate

from erpnext.stock.report.batch_item_expiry_status.batch_item_expiry_status import execute
from erpnext.tests.utils import make_restricted_user

ITEM = "_Test Batch Expiry Item"
BATCH = "_Test Batch Expiry Batch"
WAREHOUSE = "_Test Warehouse - _TC"


class TestBatchItemExpiryStatus(IntegrationTestCase):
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

	@change_settings("System Settings", {"time_zone": "America/New_York"})
	def test_expiry_days_from_site_date(self):
		# 22:00 in New York is already the next day in UTC
		with self.freeze_time("2026-11-20 22:00:00"):
			data = execute({"from_date": "2026-11-01", "to_date": "2026-11-20"})[1]

		expiry_days = [row[6] for row in data if row[0] == ITEM]
		self.assertEqual(expiry_days, [(getdate(add_days(nowdate(), 10)) - getdate("2026-11-20")).days])

	def test_user_permissions(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_stock_entry(
			item_code=ITEM,
			target="_Test Warehouse 1 - _TC",
			qty=5,
			basic_rate=10,
			batch_no=BATCH,
			posting_date="2026-11-10",
		)

		def get_warehouses():
			data = execute({"from_date": "2026-11-01", "to_date": "2026-11-10"})[1]
			return [row[3] for row in data if row[0] == ITEM]

		self.assertEqual(get_warehouses(), [WAREHOUSE, "_Test Warehouse 1 - _TC"])

		make_restricted_user(self, ["Stock User"], "Warehouse", "_Test Warehouse 1 - _TC")
		self.assertEqual(get_warehouses(), ["_Test Warehouse 1 - _TC"])
