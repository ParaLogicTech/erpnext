# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.report.stock_projected_qty.stock_projected_qty import execute

ITEM = "_Test Stock Projected Qty Item"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"


class TestStockProjectedQty(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		make_item(ITEM, {"is_stock_item": 1, "item_name": "_Test Projected Item Name"})

	def setUp(self):
		frappe.db.savepoint("before_test_stock_projected_qty")
		self.addCleanup(frappe.db.rollback, save_point="before_test_stock_projected_qty")

	def test_grouping(self):
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=5, basic_rate=10, company="_Test Company")
		make_stock_entry(item_code=ITEM, target=OTHER_WAREHOUSE, qty=3, basic_rate=10, company="_Test Company")

		for group_by_2 in ("", "Group by Warehouse"):
			with self.subTest(group_by_2=group_by_2):
				data = run_report(group_by_1="Group by Item", group_by_2=group_by_2)
				item = data[0]
				total = frappe._dict(item.totals)
				self.assertEqual((item.group_value, total.item_code, total.item_name, total.actual_qty), (
					ITEM, ITEM, "_Test Projected Item Name", 8,
				))

				# With a second level, the item's rows are its warehouses
				if group_by_2:
					self.assertEqual(sorted(d.group_value for d in item.rows), [WAREHOUSE, OTHER_WAREHOUSE])

	def test_ordered_and_reserved_totals(self):
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=5, basic_rate=10, company="_Test Company")
		make_stock_entry(item_code=ITEM, target=OTHER_WAREHOUSE, qty=3, basic_rate=10, company="_Test Company")
		frappe.db.set_value("Bin", {"item_code": ITEM, "warehouse": WAREHOUSE}, {
			"ordered_qty": 4, "planned_qty": 2,
			"reserved_qty": 3, "reserved_qty_for_production": 1, "reserved_qty_for_sub_contract": 0.5,
		})
		frappe.db.set_value("Bin", {"item_code": ITEM, "warehouse": OTHER_WAREHOUSE}, {
			"ordered_qty": 1, "reserved_qty_for_sub_contract": 2,
		})

		rows = {d["warehouse"]: frappe._dict(d) for d in run_report()}
		self.assertEqual((rows[WAREHOUSE].total_ordered_qty, rows[WAREHOUSE].total_reserved_qty), (6, 4.5))
		self.assertEqual((rows[OTHER_WAREHOUSE].total_ordered_qty, rows[OTHER_WAREHOUSE].total_reserved_qty), (1, 2))

		total = frappe._dict(run_report(group_by_1="Group by Item")[0].totals)
		self.assertEqual((total.total_ordered_qty, total.total_reserved_qty), (7, 6.5))

	def test_packed_qty_column_only_with_packed_stock(self):
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=5, basic_rate=10, company="_Test Company")
		self.assertNotIn("packed_qty", get_report_fieldnames())

		frappe.db.set_value("Bin", {"item_code": ITEM, "warehouse": WAREHOUSE}, "packed_qty", 2)
		self.assertIn("packed_qty", get_report_fieldnames())

	def test_expired_qty(self):
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=5, basic_rate=10, company="_Test Company")
		self.assertNotIn("expired_qty", get_report_fieldnames())

		frappe.db.set_value("Bin", {"item_code": ITEM, "warehouse": WAREHOUSE}, "expired_qty", 2)
		self.assertIn("expired_qty", get_report_fieldnames())
		row = frappe._dict(run_report()[0])
		self.assertEqual((row.actual_qty, row.expired_qty, row.available_qty), (5, 2, 3))

	def test_availability(self):
		from erpnext.stock.tests.test_stock_availability import WAREHOUSE as EXAMPLE_WAREHOUSE
		from erpnext.stock.tests.test_stock_availability import make_availability_example

		example = make_availability_example()

		def get_row(**filters):
			columns, data = execute(frappe._dict({
				"company": "_Test Company",
				"item_code": example.item_code,
				"warehouse": EXAMPLE_WAREHOUSE,
				**filters,
			}))
			self.assertEqual(len(data), 1)
			return [c["fieldname"] for c in columns], frappe._dict(data[0])

		def get_figures(row):
			return (row.available_qty, row.own_packed_qty, row.own_reserved_qty)

		# Without a customer or document: Available only
		fieldnames, row = get_row()
		self.assertEqual(row.available_qty, 25)
		self.assertNotIn("own_reserved_qty", fieldnames)

		_fieldnames, row = get_row(for_customer=example.customer_y)
		self.assertEqual(get_figures(row), (45, 20, 0))

		_fieldnames, row = get_row(reference_doctype="Sales Order", reference_name=example.order_a.name)
		self.assertEqual(get_figures(row), (55, 30, 0))

		# A Delivery Note delivering the order's package
		from erpnext.stock.doctype.packing_slip.packing_slip import make_delivery_note

		dn = make_delivery_note(example.order_a_package.name)
		dn.insert()
		_fieldnames, row = get_row(reference_doctype="Delivery Note", reference_name=dn.name)
		self.assertEqual(get_figures(row), (55, 30, 0))

		# A Quotation's customer is its party
		from erpnext.selling.doctype.quotation.test_quotation import make_quotation

		quotation = make_quotation(party_name=example.customer_y, item_code=example.item_code,
			warehouse=EXAMPLE_WAREHOUSE, do_not_submit=True)
		_fieldnames, row = get_row(reference_doctype="Quotation", reference_name=quotation.name)
		self.assertEqual(get_figures(row), (45, 20, 0))

		# Before it's saved, a document gives only its customer
		_fieldnames, row = get_row(reference_doctype="Quotation", for_customer=example.customer_y)
		self.assertEqual(get_figures(row), (45, 20, 0))

		# A document with no availability context is shown like no document
		fieldnames, row = get_row(reference_doctype="Material Request", for_customer=example.customer_y)
		self.assertEqual(row.available_qty, 25)
		self.assertNotIn("own_reserved_qty", fieldnames)
		self.assertNotIn("reserved_qty_covered_by_production", fieldnames)

		# Order B's own Work Order will produce 20 of its 25
		from erpnext.manufacturing.doctype.production_plan.test_production_plan import make_bom
		from erpnext.manufacturing.doctype.work_order.test_work_order import make_wo_order_test_record
		from erpnext.stock.doctype.item.test_item import make_item

		material = make_item("_Test Projected Qty Material", {"is_stock_item": 1, "stock_uom": "Nos"}).name
		bom = make_bom(item=example.item_code, raw_materials=[material], rate=100)
		work_order = make_wo_order_test_record(production_item=example.item_code, bom_no=bom.name, qty=20,
			stock_uom="Nos", fg_warehouse=EXAMPLE_WAREHOUSE, do_not_submit=True)
		work_order.update({"sales_order": example.order_b.name, "sales_order_item": example.order_b.items[0].name})
		work_order.submit()

		fieldnames, row = get_row()
		self.assertEqual((row.reserved_qty_covered_by_production, row.available_qty), (20, 45))
		self.assertIn("reserved_qty_covered_by_production", fieldnames)

		_fieldnames, row = get_row(reference_doctype="Sales Order", reference_name=example.order_b.name)
		self.assertEqual((row.own_reserved_qty, row.available_qty), (5, 50))


def run_report(**filters):
	return execute(frappe._dict({"company": "_Test Company", "item_code": ITEM, **filters}))[1]


def get_report_fieldnames(**filters):
	columns = execute(frappe._dict({"company": "_Test Company", "item_code": ITEM, **filters}))[0]
	return [c["fieldname"] for c in columns]
