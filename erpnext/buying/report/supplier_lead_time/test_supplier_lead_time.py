# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
from erpnext.buying.report.supplier_lead_time.supplier_lead_time import (
	SupplierLeadTime,
	execute,
	set_lead_times,
)
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.tests.utils import get_user_without_roles

ITEM = "_Test Lead Time Item"
SUPPLIER = "_Test Supplier 2"


class TestSupplierLeadTime(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(ITEM, {"is_stock_item": 1})

	def setUp(self):
		frappe.db.savepoint("before_test_supplier_lead_time")
		self.addCleanup(frappe.db.rollback, save_point="before_test_supplier_lead_time")

	def test_group_totals(self):
		lines = [
			frappe._dict(purchase_order="PO-1", days=10, qty=10),
			frappe._dict(purchase_order="PO-2", days=20, qty=10),
			# One big order received late, in three lines
			frappe._dict(purchase_order="PO-3", days=40, qty=100),
			frappe._dict(purchase_order="PO-3", days=40, qty=100),
			frappe._dict(purchase_order="PO-3", days=45, qty=100),
		]
		totals = SupplierLeadTime().calculate_group_totals(lines, "supplier", SUPPLIER, {"supplier": SUPPLIER})

		# Each order counts once: 10, 20 and 40 days
		self.assertEqual((totals.orders, totals.receipts, totals.qty), (3, 5, 320))
		self.assertEqual((totals.median_days, totals.percentile_80_days, totals.suggested_days), (20, 40, 20))
		self.assertEqual((totals.average_days, totals.min_days, totals.max_days), (23.3, 10, 40))
		# By qty, the big order decides
		self.assertEqual(totals.median_days_by_qty, 40)

	def test_report(self):
		for order_date, receipt_date in (("2026-01-01", "2026-01-11"), ("2026-02-01", "2026-02-21")):
			po = create_purchase_order(item_code=ITEM, customer=SUPPLIER, transaction_date=order_date, qty=5)
			pr = make_purchase_receipt(po.name)
			pr.set_posting_time = 1
			pr.posting_date = receipt_date
			pr.insert()
			pr.submit()

		filters = {"company": "_Test Company", "from_date": "2026-01-01", "to_date": "2026-03-31", "item_code": ITEM}
		data = execute(filters)[1]
		self.assertEqual(len(data), 1)
		self.assertEqual((data[0].reference, data[0].orders, data[0].min_days, data[0].max_days), (SUPPLIER, 2, 10, 20))

		# Too few orders to trust
		self.assertEqual(execute({**filters, "min_orders": 3})[1], [])

		data = execute({**filters, "group_by_1": "Group by Item"})[1]
		self.assertEqual((data[0].reference_type, data[0].reference), ("Item", ITEM))

	def test_set_lead_times(self):
		frappe.db.set_value("Supplier", SUPPLIER, "lead_time_days", 0)
		versions = frappe.db.count("Version", {"ref_doctype": "Supplier", "docname": SUPPLIER})

		self.assertEqual(set_lead_times("Supplier", [{"name": SUPPLIER, "lead_time_days": 14}]), 1)
		self.assertEqual(frappe.db.get_value("Supplier", SUPPLIER, "lead_time_days"), 14)

		version = frappe.get_last_doc("Version", {"ref_doctype": "Supplier", "docname": SUPPLIER})
		self.assertEqual(frappe.db.count("Version", {"ref_doctype": "Supplier", "docname": SUPPLIER}), versions + 1)
		self.assertEqual(frappe.parse_json(version.data).changed, [["lead_time_days", "0", "14"]])

		# Unchanged: nothing to do
		self.assertEqual(set_lead_times("Supplier", frappe.as_json([{"name": SUPPLIER, "lead_time_days": 14}])), 0)

		self.assertRaises(frappe.ValidationError, set_lead_times, "Supplier", [{"name": SUPPLIER, "lead_time_days": -1}])
		self.assertRaises(frappe.ValidationError, set_lead_times, "Customer", [{"name": "_Test Customer", "lead_time_days": 1}])

		# Not allowed to run the report
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, set_lead_times, "Item", [{"name": ITEM, "lead_time_days": 3}])
