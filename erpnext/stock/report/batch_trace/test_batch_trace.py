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

	def test_returned_bundle_component_is_not_traced_to_the_others(self):
		from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return
		from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		other_item = make_item("_Test Batch Trace Other Part", {"is_stock_item": 1}).name
		make_stock_entry(item_code=other_item, target=WAREHOUSE, qty=5, rate=10)
		other_batch = make_stock_entry(item_code=RAW, target=WAREHOUSE, qty=5, rate=20).items[0].batch_no
		bundle_item = make_item("_Test Batch Trace Bundle", {"is_stock_item": 0}).name
		make_product_bundle(bundle_item, [RAW, other_item], qty=2)

		delivery_note = create_delivery_note(item_code=bundle_item, qty=1, do_not_submit=True)
		row = delivery_note.bundled_items[0]
		row.update({"qty": 1, "batch_no": self.raw_batch})
		# in two batches: neither is traced to the other
		delivery_note.append("bundled_items", row.as_dict(no_default_fields=True)).update({"qty": 1, "batch_no": other_batch})
		delivery_note.save()
		delivery_note.submit()
		make_sales_return(delivery_note.name).submit()

		rows = execute({"batch_no": self.raw_batch})[1]
		self.assertEqual([d for d in summarize(rows) if d[1] == "Delivery Note"], [
			(RAW, "Delivery Note", None, WAREHOUSE, -1),
			(RAW, "Delivery Note", None, WAREHOUSE, 1),
		])

	def test_batch_required(self):
		self.assertRaisesRegex(frappe.ValidationError, "Please select", execute, {})
