import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.report.batch_trace.batch_trace import execute

RAW = "_Test Batch Trace Raw"
PRODUCT = "_Test Batch Trace Product"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"


def summarize(rows):
	out = []
	for row in rows:
		if row.get("_isGroup"):
			sle = row.totals
			out.append((sle.item_code, sle.voucher_type, sle.purpose, sle.warehouse, sle.actual_qty, summarize(row.rows)))
		else:
			out.append((row.item_code, row.voucher_type, row.purpose, row.warehouse, row.actual_qty))
	return out


class TestBatchTrace(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		for item_code in (RAW, PRODUCT):
			make_item(item_code, {"is_stock_item": 1, "has_batch_no": 1, "create_new_batch": 1})

		receipt = make_stock_entry(item_code=RAW, target=WAREHOUSE, qty=10, rate=10)
		cls.raw_batch = receipt.items[0].batch_no

		repack = make_stock_entry(purpose="Repack", do_not_save=True)
		repack.items = []
		repack.append("items", {"item_code": RAW, "s_warehouse": WAREHOUSE, "qty": 4, "batch_no": cls.raw_batch,
			"conversion_factor": 1, "uom": "Nos", "cost_center": "_Test Cost Center - _TC"})
		repack.append("items", {"item_code": PRODUCT, "t_warehouse": WAREHOUSE, "qty": 2,
			"conversion_factor": 1, "uom": "Nos", "cost_center": "_Test Cost Center - _TC"})
		repack.insert()
		repack.submit()
		cls.product_batch = repack.items[1].batch_no

		make_stock_entry(item_code=PRODUCT, source=WAREHOUSE, target=OTHER_WAREHOUSE, qty=1, batch_no=cls.product_batch)

	def setUp(self):
		frappe.db.savepoint("before_test_batch_trace")
		self.addCleanup(frappe.db.rollback, save_point="before_test_batch_trace")

	def test_trace_to_raw_material(self):
		columns, rows = execute({"batch_no": self.product_batch})
		self.assertEqual(summarize(rows), [
			# the product's batch comes from the raw material batch consumed, which came from its receipt
			(PRODUCT, "Stock Entry", "Repack", WAREHOUSE, 2, [
				(RAW, "Stock Entry", "Repack", WAREHOUSE, -4, [
					(RAW, "Stock Entry", "Material Receipt", WAREHOUSE, 10),
				]),
			]),
			(PRODUCT, "Stock Entry", "Material Transfer", WAREHOUSE, -1),
			(PRODUCT, "Stock Entry", "Material Transfer", OTHER_WAREHOUSE, 1),
		])
		self.assertIn("batch_no", [c["fieldname"] for c in columns])

	def test_raw_material_batch(self):
		rows = execute({"batch_no": self.raw_batch})[1]
		self.assertEqual(summarize(rows), [
			(RAW, "Stock Entry", "Material Receipt", WAREHOUSE, 10),
			(RAW, "Stock Entry", "Repack", WAREHOUSE, -4),
		])

	def test_batch_required(self):
		self.assertRaisesRegex(frappe.ValidationError, "Please select", execute, {})
