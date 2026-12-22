# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.report.stock_balance.stock_balance import execute

ITEM = "_Test Stock Balance Item"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"
FROM_DATE = "2026-11-01"
TO_DATE = "2026-11-20"


class TestStockBalance(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
		from erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation import create_stock_reconciliation

		if not frappe.db.exists("Brand", "_Test Stock Balance Brand"):
			frappe.get_doc({"doctype": "Brand", "brand": "_Test Stock Balance Brand"}).insert()
		make_item(ITEM, {
			"is_stock_item": 1, "stock_uom": "_Test UOM", "alt_uom": "_Test UOM 1", "alt_uom_size": 5,
			"brand": "_Test Stock Balance Brand", "valuation_method": "FIFO",
		})

		# Before the period
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=10, rate=50, posting_date="2026-10-05")

		pr = make_purchase_receipt(item_code=ITEM, warehouse=WAREHOUSE, qty=5, rate=60, posting_date="2026-11-02")
		make_purchase_receipt(item_code=ITEM, warehouse=WAREHOUSE, qty=-1, rate=60, posting_date="2026-11-03",
			is_return=1, return_against=pr.name)
		dn = create_delivery_note(item_code=ITEM, warehouse=WAREHOUSE, qty=3, rate=100, posting_date="2026-11-05")
		create_delivery_note(item_code=ITEM, warehouse=WAREHOUSE, qty=-1, rate=100, posting_date="2026-11-06",
			is_return=1, return_against=dn.name)
		make_stock_entry(item_code=ITEM, source=WAREHOUSE, qty=2, posting_date="2026-11-08")
		make_stock_entry(item_code=ITEM, source=WAREHOUSE, target=OTHER_WAREHOUSE, qty=1, posting_date="2026-11-10")
		create_stock_reconciliation(item_code=ITEM, warehouse=OTHER_WAREHOUSE, qty=3, rate=50, posting_date="2026-11-12")
		# After the period
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=100, rate=50, posting_date="2026-11-25")

	def setUp(self):
		frappe.db.savepoint("before_test_stock_balance")
		self.addCleanup(frappe.db.rollback, save_point="before_test_stock_balance")

	def test_movements(self):
		columns, data = run_report(show_amounts=1)
		self.assertEqual([get_qtys(d) for d in data], [
			(WAREHOUSE, 10, 6, 7, 9, 4, 2, 2, -1, 0),
			(OTHER_WAREHOUSE, 0, 3, 0, 3, 0, 0, 0, 1, 2),
		])
		main = data[0]
		self.assertEqual((main["opening_val"], main["uom"], main["alt_uom_size"], main["brand"]), (500, "_Test UOM", 5, "_Test Stock Balance Brand"))
		self.assertEqual(main["bal_val"], main["opening_val"] + main["in_val"] - main["out_val"])
		# The rate is rounded to 9 decimals
		self.assertAlmostEqual(main["val_rate"], main["bal_val"] / 9, 8)

		fieldnames = [c["fieldname"] for c in columns]
		for fieldname in ("warehouse", "bal_val", "alt_uom_size", "reorder_level"):
			self.assertIn(fieldname, fieldnames)
		for fieldname in ("batch_no", "packing_slip", "ordered_qty", "purchase_return_qty", "average_age"):
			self.assertNotIn(fieldname, fieldnames)

		# Without amounts
		columns, data = run_report()
		self.assertNotIn("bal_val", data[0])
		self.assertNotIn("bal_val", [c["fieldname"] for c in columns])

	def test_returns_separately(self):
		columns, data = run_report(show_returns_separately=1)
		main = data[0]
		self.assertEqual((main["purchase_qty"], main["purchase_return_qty"], main["sales_qty"], main["sales_return_qty"]), (5, 1, 3, 1))
		self.assertIn("purchase_return_qty", [c["fieldname"] for c in columns])

	def test_consolidated_and_contents_qty(self):
		data = run_report(consolidate_warehouse=1, show_amounts=1)[1]
		self.assertEqual(len(data), 1)
		self.assertEqual((data[0]["bal_qty"], data[0]["transferred_qty"]), (12, 0))
		self.assertNotIn("warehouse", [c["fieldname"] for c in run_report(consolidate_warehouse=1)[0]])

		data = run_report(qty_field="Contents Qty", show_amounts=1)[1]
		main = data[0]
		self.assertEqual((main["uom"], main["bal_qty"], main["opening_qty"]), ("_Test UOM 1", 45, 50))
		self.assertAlmostEqual(main["val_rate"], main["bal_val"] / 45, 8)

		# In another UOM
		columns, data = run_report(include_uom="_Test UOM 1")
		self.assertEqual(data[0]["bal_qty_alt"], 45)
		self.assertIn("bal_qty_alt", [c["fieldname"] for c in columns])

	def test_projected_qty_and_reorder(self):
		from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order

		create_purchase_order(item_code=ITEM, warehouse=WAREHOUSE, qty=4, rate=60, transaction_date="2026-11-15")
		item = frappe.get_doc("Item", ITEM)
		item.append("reorder_levels", {"warehouse": WAREHOUSE, "warehouse_reorder_level": 5, "warehouse_reorder_qty": 20, "material_request_type": "Purchase"})
		item.save()
		self.addCleanup(frappe.clear_document_cache, "Item", ITEM)

		columns, data = run_report(show_projected_qty=1)
		main = data[0]
		self.assertEqual((main["ordered_qty"], main["projected_qty"], main["reorder_level"], main["reorder_qty"]), (4, 13, 5, 20))
		self.assertIn("projected_qty", [c["fieldname"] for c in columns])

		self.assertRaises(frappe.ValidationError, run_report, show_projected_qty=1, batch_wise_stock=1)
		self.assertRaises(frappe.ValidationError, run_report, show_projected_qty=1, package_wise_stock="Packed Stock")

	def test_stock_ageing(self):
		columns, data = run_report(show_stock_ageing_data=1)
		main = data[0]
		# The oldest stock came in on 5 October, the latest on 6 November
		self.assertEqual((main["earliest_age"], main["latest_age"]), (46, 14))
		self.assertIn("average_age", [c["fieldname"] for c in columns])

	def test_filters(self):
		self.assertEqual(len(run_report(warehouse=OTHER_WAREHOUSE)[1]), 1)
		self.assertEqual(run_report(item_code=None, brand="_Test Stock Balance Brand")[1][0]["item_code"], ITEM)
		self.assertEqual(run_report(item_code=None, brand="_Test Stock Balance Brand", customer_provided_items="Customer Provided Items Only")[1], [])
		self.assertEqual(len(run_report(item_code=None, brand="_Test Stock Balance Brand", item_group="Products", customer_provided_items="Exclude Customer Provided Items")[1]), 2)
		self.assertEqual(run_report(to_date="2026-10-01", from_date="2026-09-01")[1], [])

		# Unpacked stock has a row per package (none here)
		columns, data = run_report(package_wise_stock="Unpacked Stock")
		self.assertEqual(len(data), 2)
		self.assertIn("packing_slip", [c["fieldname"] for c in columns])
		self.assertEqual(run_report(package_wise_stock="Packed Stock")[1], [])

		self.assertRaises(frappe.ValidationError, run_report, warehouse="_Test Missing Warehouse")
		self.assertRaises(frappe.ValidationError, run_report, from_date=TO_DATE, to_date=FROM_DATE)

	def test_zero_qty_rows(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_stock_entry(item_code=ITEM, source=OTHER_WAREHOUSE, qty=3, posting_date="2026-11-15")
		# A row with nothing in the period
		dates = {"from_date": "2026-11-16", "to_date": TO_DATE}
		self.assertEqual([d["warehouse"] for d in run_report(**dates)[1]], [WAREHOUSE])
		self.assertEqual([d["warehouse"] for d in run_report(show_zero_qty_rows=1, **dates)[1]], [WAREHOUSE, OTHER_WAREHOUSE])

		# Disabled items' empty rows are left out
		frappe.db.set_value("Item", ITEM, "disabled", 1)
		self.assertEqual([d["warehouse"] for d in run_report(show_zero_qty_rows=1, **dates)[1]], [WAREHOUSE])


def run_report(**filters):
	return execute({"company": "_Test Company", "item_code": ITEM, "from_date": FROM_DATE, "to_date": TO_DATE, **filters})


def get_qtys(row):
	return (
		row["warehouse"], row["opening_qty"], row["in_qty"], row["out_qty"], row["bal_qty"],
		row["purchase_qty"], row["sales_qty"], row["consumed_qty"], row["transferred_qty"], row["reconciled_qty"],
	)
