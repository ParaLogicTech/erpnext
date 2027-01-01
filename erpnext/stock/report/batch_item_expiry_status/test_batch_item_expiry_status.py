# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, getdate, nowdate

from erpnext.setup.doctype.item_default_rule.item_default_rule import clear_item_default_rule_cache
from erpnext.stock.report.batch_item_expiry_status.batch_item_expiry_status import execute
from erpnext.tests.utils import make_restricted_user

ITEM = "_Test Batch Expiry Item"
BATCH = "_Test Batch Expiry Batch"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"
DATE = "2026-11-10"


class TestBatchItemExpiryStatus(FrappeTestCase):
	def setUp(self):
		from erpnext.stock.doctype.item.test_item import make_item

		frappe.db.savepoint("before_test_batch_item_expiry_status")
		self.addCleanup(frappe.db.rollback, save_point="before_test_batch_item_expiry_status")

		make_item(ITEM, {"has_batch_no": 1, "is_stock_item": 1})

	def make_batch(self, batch_no=BATCH, expiry_date=None, **kwargs):
		frappe.get_doc({"doctype": "Batch", "item": ITEM, "batch_id": batch_no, "expiry_date": expiry_date}).insert()
		self.make_stock_entry(batch_no, target=WAREHOUSE, **kwargs)

	def make_stock_entry(self, batch_no=BATCH, qty=5, posting_date=DATE, **kwargs):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_stock_entry(item_code=ITEM, qty=qty, basic_rate=10, batch_no=batch_no, posting_date=posting_date, **kwargs)

	def get_rows(self, **filters):
		return execute({"item_code": ITEM, "date": DATE, "near_expiry_days": 30, **filters})[1]

	def test_status(self):
		for batch_no, days in {"_TBE 1": -1, "_TBE 2": 0, "_TBE 3": 30, "_TBE 4": 31}.items():
			self.make_batch(batch_no, add_days(DATE, days))
		self.make_batch("_TBE 5")

		rows = self.get_rows()
		self.assertEqual([(d.batch_no, d.days_to_expiry, d.status) for d in rows], [
			("_TBE 1", -1, "Expired"),
			("_TBE 2", 0, "Near Expiry"),
			("_TBE 3", 30, "Near Expiry"),
			("_TBE 4", 31, "Not Expired"),
		])

		self.assertEqual([d.batch_no for d in self.get_rows(status="Near Expiry")], ["_TBE 2", "_TBE 3"])

		undated = self.get_rows(show_without_expiry_date=1)[-1]
		self.assertEqual((undated.batch_no, undated.status), ("_TBE 5", "No Expiry Date"))

	def test_near_expiry_days_from_item_and_rule(self):
		def get_status():
			row = self.get_rows(near_expiry_days=30)[0]
			return row.near_expiry_days, row.status

		self.make_batch(expiry_date=add_days(DATE, 50))
		self.assertEqual(get_status(), (30, "Not Expired"))

		self.addCleanup(clear_item_default_rule_cache)
		frappe.get_doc({
			"doctype": "Item Default Rule",
			"item_default_rule_name": "_Test Near Expiry Days",
			"company": "_Test Company",
			"item_group": frappe.db.get_value("Item", ITEM, "item_group"),
			"near_expiry_days": 50,
		}).insert()
		self.assertEqual(get_status(), (50, "Near Expiry"))

		frappe.db.set_value("Item", ITEM, "near_expiry_days", 40)
		self.assertEqual(get_status(), (40, "Not Expired"))

	def test_stock_on_date(self):
		self.make_batch(expiry_date=add_days(DATE, 10))
		self.make_stock_entry(qty=2, source=WAREHOUSE, posting_date="2026-11-11")
		self.make_stock_entry(qty=3, source=WAREHOUSE, posting_date="2026-11-12")

		def get_stock(date):
			return [(d.qty, d.stock_value) for d in self.get_rows(date=date)]

		self.assertEqual(get_stock("2026-11-09"), [])
		self.assertEqual(get_stock("2026-11-10"), [(5, 50)])
		self.assertEqual(get_stock("2026-11-11"), [(3, 30)])
		self.assertEqual(get_stock("2026-11-12"), [])

	def test_received_date_per_warehouse(self):
		self.make_batch(expiry_date=add_days(DATE, 10))
		self.make_stock_entry(qty=2, target=WAREHOUSE, posting_date="2026-11-11")
		self.make_stock_entry(qty=3, source=WAREHOUSE, target=OTHER_WAREHOUSE, posting_date="2026-11-12")

		rows = self.get_rows(date="2026-11-12")
		self.assertEqual({d.warehouse: str(d.received_date) for d in rows},
			{WAREHOUSE: "2026-11-10", OTHER_WAREHOUSE: "2026-11-12"})

	def test_group_by_status(self):
		self.make_batch("_TBE 1", add_days(DATE, 60), qty=4)
		self.make_batch("_TBE 2", add_days(DATE, -1), qty=1)
		self.make_batch("_TBE 3", add_days(DATE, 90), qty=2)

		total = self.get_rows(group_by_1="Group by Status")[0]
		self.assertEqual((total.totals.qty, total.totals.stock_value, total.totals.batch_count), (7, 70, 3))

		groups = total.rows
		self.assertEqual([(g.totals.status, g.totals.qty, g.totals.stock_value) for g in groups], [
			("Expired", 1, 10),
			("Not Expired", 6, 60),
		])
		self.assertEqual([d.reference for d in groups[1].rows], ["_TBE 1", "_TBE 3"])

	def test_group_totals_only(self):
		self.make_batch("_TBE 1", add_days(DATE, -1), qty=1)
		self.make_batch("_TBE 2", add_days(DATE, 60), qty=4)

		columns, data, *_rest = execute({
			"item_code": ITEM,
			"date": DATE,
			"group_by_1": "Group by Item",
			"group_by_2": "Group by Status",
			"totals_only": 1,
		})
		self.assertEqual([c["fieldname"] for c in columns],
			["reference", "item_code", "item_name", "status", "qty", "stock_uom", "stock_value", "item_count",
				"batch_count"])
		self.assertEqual([(d.status, d.qty) for d in data[0].rows[0].rows], [("Expired", 1), ("Not Expired", 4)])

	def test_group_counts(self):
		self.make_batch("_TBE 1", add_days(DATE, 60))
		self.make_batch("_TBE 2", add_days(DATE, 60))
		self.make_stock_entry("_TBE 1", target=OTHER_WAREHOUSE)

		group = self.get_rows(group_by_1="Group by Status")[0].rows[0]
		self.assertEqual(len(group.rows), 3)
		self.assertEqual((group.totals.item_count, group.totals.batch_count), (1, 2))

	def test_warehouse_filter_includes_child_warehouses(self):
		self.make_batch(expiry_date=add_days(DATE, 10))
		self.make_stock_entry(target=OTHER_WAREHOUSE)

		parent = frappe.db.get_value("Warehouse", WAREHOUSE, "parent_warehouse")
		self.assertEqual([d.warehouse for d in self.get_rows(warehouse=parent)], [WAREHOUSE, OTHER_WAREHOUSE])
		self.assertEqual([d.warehouse for d in self.get_rows(warehouse=OTHER_WAREHOUSE)], [OTHER_WAREHOUSE])

	@change_settings("System Settings", {"time_zone": "America/New_York"})
	def test_expiry_days_from_site_date(self):
		expiry_date = add_days(nowdate(), 10)
		self.make_batch(expiry_date=expiry_date)

		# 22:00 in New York is already the next day in UTC
		with self.freeze_time("2026-11-20 22:00:00"):
			rows = self.get_rows(date=None)

		self.assertEqual([d.days_to_expiry for d in rows], [(getdate(expiry_date) - getdate("2026-11-20")).days])

	def test_user_permissions(self):
		self.make_batch(expiry_date=add_days(DATE, 10))
		self.make_stock_entry(target=OTHER_WAREHOUSE)

		make_restricted_user(self, ["Stock User"], "Warehouse", OTHER_WAREHOUSE)
		self.assertEqual([d.warehouse for d in self.get_rows()], [OTHER_WAREHOUSE])

	def test_stock_value_needs_valuation_permission(self):
		frappe.db.set_single_value("Stock Settings", "restrict_stock_valuation_to_role", "Accounts Manager")
		self.make_batch(expiry_date=add_days(DATE, 10))
		make_restricted_user(self, ["Stock User"], "Warehouse", WAREHOUSE)

		columns, rows, *_rest = execute({"item_code": ITEM, "date": DATE})
		self.assertNotIn("stock_value", [c["fieldname"] for c in columns])
		self.assertNotIn("stock_value", rows[0])
