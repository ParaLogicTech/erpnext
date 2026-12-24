# Python bytecode 2.7 (62211)
# Embedded file name: /Users/anuragmishra/frappe-develop/apps/erpnext/erpnext/buying/report/subcontracted_item_to_be_received/test_subcontracted_item_to_be_received.py
# Compiled at: 2019-05-06 09:51:46
# Decompiled by https://python-decompiler.com
from pprint import pprint

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt, make_rm_stock_entry
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
from erpnext.buying.report.subcontracted_item_to_be_received.subcontracted_item_to_be_received import execute
from erpnext.stock.doctype.stock_entry.test_stock_entry import make_stock_entry
from erpnext.tests.utils import insert_record, make_restricted_user


class TestSubcontractedItemToBeReceived(IntegrationTestCase):

	def test_pending_and_received_qty(self):
		po = create_purchase_order(item_code="_Test FG Item", is_subcontracted=1)
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=100, basic_rate=100)
		make_stock_entry(item_code="_Test Item Home Desktop 100", target="_Test Warehouse - _TC", qty=100, basic_rate=100)
		transfer_raw_materials(po.name)
		make_purchase_receipt_against_po(po.name)
		po.reload()
		_col, data = execute(filters=frappe._dict({"supplier": po.supplier,
		   "from_date": frappe.utils.get_datetime(frappe.utils.add_to_date(po.transaction_date, days=-10)),
		   "to_date": frappe.utils.get_datetime(frappe.utils.add_to_date(po.transaction_date, days=10))}))
		self.assertEqual(data[0]["pending_qty"], 5)
		self.assertEqual(data[0]["received_qty"], 5)
		self.assertEqual(data[0]["purchase_order"], po.name)
		self.assertEqual(data[0]["supplier"], po.supplier)

	def test_user_permissions(self):
		make_subcontracted_order("_Test Company")
		other = make_subcontracted_order("_Test Company 1")
		self.assertEqual(len(run_report()), 2)

		make_restricted_user(self, ["Purchase User"], "Company", "_Test Company 1")
		self.assertEqual([d["purchase_order"] for d in run_report()], [other])


def make_subcontracted_order(company):
	po = insert_record(
		"Purchase Order",
		company=company,
		supplier="_Test Supplier",
		is_subcontracted=1,
		transaction_date="2045-06-15",
		docstatus=1,
	)
	insert_record(
		"Purchase Order Item",
		parent=po,
		parenttype="Purchase Order",
		parentfield="items",
		item_code="_Test FG Item",
		qty=10,
		received_qty=0,
		docstatus=1,
	)
	return po


def run_report():
	return execute(frappe._dict({"supplier": "_Test Supplier", "from_date": "2045-06-01", "to_date": "2045-06-30"}))[1]


def transfer_raw_materials(po):
	# The receipt consumes the raw materials sent to the supplier
	se = frappe.get_doc(make_rm_stock_entry(po))
	for d in se.items:
		d.s_warehouse = "_Test Warehouse - _TC"

	se.save()
	se.submit()


def make_purchase_receipt_against_po(po, quantity=5):
	pr = make_purchase_receipt(po)
	pr.items[0].qty = quantity
	pr.items[0].received_qty = pr.items[0].qty
	pr.supplier_warehouse = "_Test Warehouse 1 - _TC"
	pr.insert()
	pr.submit()
