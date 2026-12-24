# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.report.stock_ageing.stock_ageing import execute, get_average_age

ITEM = "_Test Stock Ageing Item"
SERIAL_ITEM = "_Test Stock Ageing Serial Item"
BRAND = "_Test Stock Ageing Brand"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"
TO_DATE = "2026-05-31"


class TestStockAgeing(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		if not frappe.db.exists("Brand", BRAND):
			frappe.get_doc({"doctype": "Brand", "brand": BRAND}).insert()
		make_item(ITEM, {"is_stock_item": 1, "brand": BRAND, "valuation_method": "FIFO"})
		make_item(SERIAL_ITEM, {"is_stock_item": 1, "brand": BRAND, "has_serial_no": 1, "valuation_method": "FIFO"})

	def setUp(self):
		frappe.db.savepoint("before_test_stock_ageing")
		self.addCleanup(frappe.db.rollback, save_point="before_test_stock_ageing")

	def test_fifo_ageing(self):
		receive(ITEM, 10, 100, "2026-01-01")
		receive(ITEM, 10, 200, "2026-03-01")
		# Taken from the oldest stock first
		make_stock_entry(item_code=ITEM, source=WAREHOUSE, qty=5, posting_date="2026-04-01")

		columns, data = run_report(item_code=ITEM)
		self.assertEqual([c["label"] for c in columns if c.get("ageing_column")], ["0-30", "31-60", "61-90", "91-120", "121-Above"])
		self.assertNotIn("batch_no", [c["fieldname"] for c in columns])

		row = data[0]
		self.assertEqual((row.item_code, row.warehouse, row.bal_qty, row.bal_val, row.uom, row.brand), (ITEM, WAREHOUSE, 15, 2500, "Nos", BRAND))
		# 5 of 150 days and 10 of 91 days
		self.assertEqual((row.earliest_age, row.latest_age), (150, 91))
		self.assertAlmostEqual(row.average_age, (5 * 150 + 10 * 91) / 15)
		self.assertEqual(get_ranges(row), [0, 0, 0, 1666.67, 833.33])

		row = run_report(item_code=ITEM, ageing_based_on="Incoming Rate")[1][0]
		self.assertEqual(get_ranges(row), [0, 0, 0, 2000, 500])

		# Ages as of another date
		row = run_report(item_code=ITEM, to_date="2026-03-15")[1][0]
		self.assertEqual((row.bal_qty, row.earliest_age, row.latest_age), (20, 73, 14))

	def test_transfers(self):
		receive(ITEM, 10, 100, "2026-01-01")
		receive(ITEM, 10, 200, "2026-03-01")
		# Moved stock keeps its age
		make_stock_entry(item_code=ITEM, source=WAREHOUSE, target=OTHER_WAREHOUSE, qty=12, posting_date="2026-05-01")

		data = run_report(item_code=ITEM)[1]
		self.assertEqual([(d.warehouse, d.bal_qty, d.earliest_age, d.latest_age) for d in data], [
			(WAREHOUSE, 8, 91, 91),
			(OTHER_WAREHOUSE, 12, 150, 91),
		])

		data = run_report(item_code=ITEM, warehouse=OTHER_WAREHOUSE)[1]
		self.assertEqual([d.warehouse for d in data], [OTHER_WAREHOUSE])

		columns, data = run_report(item_code=ITEM, consolidate_warehouse=1)[:2]
		self.assertEqual([(d.bal_qty, d.earliest_age, d.latest_age) for d in data], [(20, 150, 91)])
		self.assertNotIn("warehouse", [c["fieldname"] for c in columns])

	def test_negative_stock(self):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)
		self.addCleanup(frappe.clear_document_cache, "Stock Settings", "Stock Settings")
		receive(ITEM, 2, 100, "2026-01-01")
		make_stock_entry(item_code=ITEM, source=WAREHOUSE, qty=5, posting_date="2026-05-11")

		# The shortfall takes the age of the last stock taken out
		row = run_report(item_code=ITEM)[1][0]
		self.assertEqual((row.bal_qty, row.earliest_age), (-3, 150))
		self.assertEqual(get_ranges(row), [0, 0, 0, 0, -300])

		# Received again: the shortfall is filled first
		receive(ITEM, 4, 100, "2026-05-21")
		row = run_report(item_code=ITEM)[1][0]
		self.assertEqual((row.bal_qty, row.earliest_age, get_ranges(row)), (1, 10, [100, 0, 0, 0, 0]))

	def test_serial_nos(self):
		receive(SERIAL_ITEM, 2, 100, "2026-01-01", serial_no="_TSA-SN-1\n_TSA-SN-2")
		receive(SERIAL_ITEM, 1, 200, "2026-05-01", serial_no="_TSA-SN-3")
		make_stock_entry(item_code=SERIAL_ITEM, source=WAREHOUSE, qty=1, serial_no="_TSA-SN-2", posting_date="2026-05-10")

		row = run_report(item_code=SERIAL_ITEM)[1][0]
		self.assertEqual((row.bal_qty, row.bal_val, row.earliest_age, row.latest_age, row.average_age), (2, 300, 150, 30, 90))
		# Each serial no counts as one unit
		self.assertEqual(get_ranges(row), [150, 0, 0, 0, 150])
		self.assertEqual(get_ranges(row, "Incoming Rate"), [200, 0, 0, 0, 100])

		# A serial no received again keeps its first date
		receive(SERIAL_ITEM, 1, 100, "2026-05-20", serial_no="_TSA-SN-2")
		row = run_report(item_code=SERIAL_ITEM)[1][0]
		self.assertEqual((row.bal_qty, row.earliest_age, row.latest_age), (3, 150, 30))

	def test_filters_and_permissions(self):
		receive(ITEM, 1, 100, "2026-01-01")

		self.assertEqual([d.item_code for d in run_report(brand=BRAND)[1]], [ITEM])
		# Stock back to nothing isn't shown
		make_stock_entry(item_code=ITEM, source=WAREHOUSE, qty=1, posting_date="2026-02-01")
		self.assertEqual(run_report(item_code=ITEM)[1], [])
		self.assertEqual(len(run_report(item_code=ITEM, to_date="2026-01-15")[1]), 1)
		self.assertEqual(run_report(brand="_Test Stock Ageing No Brand")[1], [])
		# Nothing before the stock came in
		self.assertEqual(run_report(item_code=ITEM, to_date="2025-12-31")[1], [])
		self.assertEqual(run_report(item_code=ITEM, batch_no="_Test Stock Ageing Batch", batch_wise_stock=1)[1], [])

		# Without permission to see values
		with patch("erpnext.stock.report.stock_ageing.stock_ageing.has_valuation_read_permission", return_value=False):
			columns, data = run_report(item_code=ITEM, to_date="2026-01-15")
		fieldnames = [c["fieldname"] for c in columns]
		self.assertNotIn("bal_val", fieldnames)
		self.assertNotIn("range1", fieldnames)
		self.assertNotIn("range1", data[0])

		self.addCleanup(frappe.db.set_default, "item_naming_by", frappe.db.get_default("item_naming_by"))
		for naming, shown in [("Item Code", True), ("Item Name", False)]:
			frappe.db.set_default("item_naming_by", naming)
			self.assertEqual("item_name" in [c["fieldname"] for c in run_report(item_code=ITEM, to_date="2026-01-15")[0]], shown, naming)

	def test_average_age(self):
		self.assertEqual(get_average_age([], "2026-05-31"), 0)
		# Weighted by qty
		self.assertAlmostEqual(get_average_age([[1, "2026-05-21", 100], [3, "2026-05-30", 100]], "2026-05-31"), (10 + 3) / 4)


def receive(item_code, qty, rate, posting_date, serial_no=None):
	return make_stock_entry(item_code=item_code, target=WAREHOUSE, qty=qty, rate=rate, posting_date=posting_date, serial_no=serial_no)


def run_report(**filters):
	return execute({"company": "_Test Company", "to_date": TO_DATE, "ageing_range": "30, 60, 90, 120", **filters})


def get_ranges(row, ageing_based_on=None):
	if ageing_based_on:
		row = run_report(item_code=row.item_code, ageing_based_on=ageing_based_on)[1][0]
	return [flt(row[f"range{i}"], 2) for i in range(1, 6)]
