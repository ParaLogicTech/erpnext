# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate

from erpnext.manufacturing.report.production_register.production_register import execute

ITEM = "_Test Production Register Item"
OTHER_ITEM = "_Test Production Register Other Item"
OPERATION = "_Test Production Register Operation"
WORKSTATION = "_Test Production Register Workstation"
FROM_DATE = "2026-11-01"
TO_DATE = "2026-11-05"


class TestProductionRegister(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		if not frappe.db.exists("Brand", "_Test Production Register Brand"):
			frappe.get_doc({"doctype": "Brand", "brand": "_Test Production Register Brand"}).insert()
		make_item(ITEM, {"is_stock_item": 1, "brand": "_Test Production Register Brand"})
		make_item(OTHER_ITEM, {"is_stock_item": 1, "item_group": "_Test Item Group Desktops"})

	def setUp(self):
		frappe.db.savepoint("before_test_production_register")
		self.addCleanup(frappe.db.rollback, save_point="before_test_production_register")

		# Inserted as they are: the report only reads these
		self.work_order = insert("Work Order", production_item=ITEM, item_name=ITEM, customer="_Test Customer",
			customer_name="_Test Customer", sales_order="_Test Production Register Order")
		self.other_work_order = insert("Work Order", production_item=OTHER_ITEM, item_name=OTHER_ITEM)
		insert("Work Order Operation", parent=self.work_order, parenttype="Work Order", parentfield="operations", operation=OPERATION, docstatus=1)

		self.entries = [
			make_entry(self.work_order, 5, "2026-11-03"),
			make_entry(self.work_order, 3, "2026-11-04"),
			make_entry(self.other_work_order, 2, "2026-11-04"),
		]
		make_entry(self.work_order, 7, "2026-11-04", purpose="Material Transfer for Manufacture")
		make_entry(self.work_order, 7, "2026-11-04", docstatus=0)
		make_entry(self.work_order, 7, "2026-11-06")

		self.job_card = insert("Job Card", work_order=self.work_order, operation=OPERATION, workstation=WORKSTATION,
			actual_end_dt="2026-11-03 10:00:00", total_completed_qty=4, process_loss_qty=1)
		self.other_job_card = insert("Job Card", work_order=self.other_work_order, operation=OPERATION, workstation=WORKSTATION,
			actual_end_dt="2026-11-04 12:00:00", total_completed_qty=2)

	def test_manufacture_entries(self):
		columns, data, _message, chart = run_report()
		self.assertEqual([(d.reference, d.work_order, d.production_item, d.qty, d.uom) for d in data], [
			(self.entries[0], self.work_order, ITEM, 5, "Nos"),
			(self.entries[1], self.work_order, ITEM, 3, "Nos"),
			(self.entries[2], self.other_work_order, OTHER_ITEM, 2, "Nos"),
		])
		self.assertEqual((data[0].customer, data[0].sales_order, data[0].reference_type), ("_Test Customer", "_Test Production Register Order", "Stock Entry"))
		self.assertEqual(chart["data"]["datasets"], [{"name": "Total Production", "values": [0, 0, 5, 5, 0]}])
		self.assertEqual(len(chart["data"]["labels"]), 5)

		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("stock_entry", fieldnames)
		for fieldname in ("operation", "workstation", "job_card", "reference", "customer_name"):
			self.assertNotIn(fieldname, fieldnames)

	def test_work_order_without_dates(self):
		# All the Work Order's entries whatever their dates, charted over their days; anything else needs From Date
		_columns, data, _message, chart = run_report(work_order=self.work_order, from_date=None, to_date=None)
		self.assertEqual([(d.posting_date, d.qty) for d in data], [
			(getdate("2026-11-03"), 5), (getdate("2026-11-04"), 3), (getdate("2026-11-06"), 7),
		])
		self.assertEqual(chart["data"]["datasets"], [{"name": "Total Production", "values": [5, 3, 0, 7]}])

		self.assertRaises(frappe.ValidationError, run_report, from_date=None, to_date=None)

	def test_operation_entries(self):
		columns, data, _message, chart = run_report(based_on="Operation Entry")
		self.assertEqual([(d.reference, d.operation, d.workstation, d.qty, d.reference_type) for d in data], [
			(self.job_card, OPERATION, WORKSTATION, 5, "Job Card"),
			(self.other_job_card, OPERATION, WORKSTATION, 2, "Job Card"),
		])
		self.assertEqual(chart["data"]["datasets"], [{"name": OPERATION, "values": [0, 0, 5, 2, 0]}])
		self.assertIn("job_card", [c["fieldname"] for c in columns])

		# Grouped, operations come first
		data = run_report(based_on="Operation Entry", group_by_1="Group by Production Item", totals_only=1)[1]
		self.assertEqual((data[0].group_value, data[0].totals.reference_type, data[0].totals.reference, data[0].totals.qty), (OPERATION, "Operation", OPERATION, 7))
		self.assertEqual([(d.reference, d.item_name, d.qty) for d in data[0].rows], [(ITEM, ITEM, 5), (OTHER_ITEM, OTHER_ITEM, 2)])

	def test_consumption_entries(self):
		# The material consumption entry the Job Card made
		stock_entry = insert("Stock Entry", purpose="Material Consumption for Manufacture", job_card=self.job_card,
			work_order=self.work_order, posting_date="2026-11-03")

		data = run_report(based_on="Operation Entry")[1]
		self.assertEqual([(d.reference, d.stock_entry, d.qty) for d in data], [(self.job_card, stock_entry, 5), (self.other_job_card, None, 2)])

	def test_grouping(self):
		columns, data = run_report(group_by_1="Group by Customer", group_by_2="Group by Work Order")[:2]
		total = data[0].totals
		self.assertEqual((total.reference, total.qty, total.uom), ("'Total'", 10, "Nos"))
		self.assertEqual([(d.group_value, d.totals.reference, d.totals.qty) for d in data[0].rows], [
			("_Test Customer", "_Test Customer", 8), (None, None, 2),
		])
		customer = data[0].rows[0]
		self.assertEqual((customer.totals.reference_type, customer.totals.customer_name), ("Customer", "_Test Customer"))
		work_order = customer.rows[0]
		self.assertEqual((work_order.totals.reference_type, work_order.totals.reference, work_order.totals.customer), ("Work Order", self.work_order, "_Test Customer"))
		self.assertEqual(columns[0]["fieldname"], "reference")

		columns = run_report(group_by_1="Group by Production Item", totals_only=1)[0]
		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("production_item", fieldnames)
		self.assertNotIn("work_order", fieldnames)
		self.assertNotIn("posting_dt", fieldnames)

		fieldnames = [c["fieldname"] for c in run_report(group_by_1="Group by Customer", group_by_2="Group by Workstation", totals_only=1)[0]]
		self.assertIn("customer", fieldnames)
		self.assertIn("workstation", fieldnames)
		fieldnames = [c["fieldname"] for c in run_report(group_by_1="Group by Work Order", totals_only=1)[0]]
		self.assertIn("work_order", fieldnames)

	def test_filters(self):
		for filters, expected in [
			({"customer": "_Test Customer"}, [ITEM, ITEM]),
			({"work_order": self.other_work_order}, [OTHER_ITEM]),
			({"production_item": OTHER_ITEM}, [OTHER_ITEM]),
			({"item_group": "_Test Item Group Desktops"}, [OTHER_ITEM]),
			({"brand": "_Test Production Register Brand"}, [ITEM, ITEM]),
			({"operation": OPERATION}, [ITEM, ITEM]),
			({"workstation": WORKSTATION}, [ITEM, ITEM, OTHER_ITEM]),
			({"customer_provided_items": "Customer Provided Items Only"}, []),
			({"customer_provided_items": "Exclude Customer Provided Items"}, [ITEM, ITEM, OTHER_ITEM]),
			({"company": "_Test Company 1"}, []),
			({"based_on": "Operation Entry", "operation": OPERATION, "workstation": WORKSTATION}, [ITEM, OTHER_ITEM]),
			({"based_on": "Operation Entry", "from_date": "2026-11-04"}, [OTHER_ITEM]),
		]:
			self.assertEqual([d.production_item for d in run_report(**filters)[1]], expected, filters)

		# A template's variants
		frappe.db.set_value("Item", OTHER_ITEM, "variant_of", ITEM)
		frappe.db.set_value("Item", ITEM, "has_variants", 1)
		self.assertEqual([d.production_item for d in run_report(production_item=ITEM)[1]], [OTHER_ITEM])

		self.assertRaises(frappe.ValidationError, run_report, from_date=TO_DATE, to_date=FROM_DATE)


def insert(doctype, **values):
	doc = frappe.get_doc({"doctype": doctype, "company": "_Test Company", "docstatus": 1, "stock_uom": "Nos", **values})
	doc.name = doc.name or frappe.generate_hash(length=10)
	doc.db_insert()
	return doc.name


def make_entry(work_order, qty, posting_date, purpose="Manufacture", docstatus=1):
	return insert("Stock Entry", purpose=purpose, stock_entry_type=purpose, work_order=work_order, fg_completed_qty=qty,
		posting_date=posting_date, posting_time="10:00:00", docstatus=docstatus)


def run_report(**filters):
	return execute({"company": "_Test Company", "based_on": "Manufacture Entry", "from_date": FROM_DATE, "to_date": TO_DATE, **filters})
