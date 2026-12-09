# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.report.transit_items_to_be_received.transit_items_to_be_received import execute
from erpnext.tests.utils import make_restricted_user


class TestTransitItemsToBeReceived(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_transit_items")
		self.addCleanup(frappe.db.rollback, save_point="before_test_transit_items")

	def test_user_permissions(self):
		make_transfer("_Test Warehouse - _TC")
		other = make_transfer("_Test Warehouse 1 - _TC")
		self.assertEqual(len(run_report()), 2)

		# Transfers go by the Stock Entry's User Permissions
		make_restricted_user(self, ["Stock User"], "Warehouse", "_Test Warehouse 1 - _TC")
		self.assertEqual([d.stock_entry for d in run_report()], [other])


def make_transfer(to_warehouse):
	# Inserted as it is: the report only reads it
	entry = insert(
		"Stock Entry",
		company="_Test Company",
		purpose="Send to Warehouse",
		transfer_status="In Transit",
		docstatus=1,
		posting_date="2045-06-15",
		to_warehouse=to_warehouse,
	)
	insert(
		"Stock Entry Detail",
		parent=entry,
		parenttype="Stock Entry",
		parentfield="items",
		docstatus=1,
		item_code="_Test Item",
		s_warehouse="_Test Warehouse 2 - _TC",
		qty=1,
		stock_qty=1,
		transferred_qty=0,
		uom="_Test UOM",
		stock_uom="_Test UOM",
		conversion_factor=1,
	)
	return entry


def insert(doctype, **values):
	doc = frappe.get_doc({"doctype": doctype, **values})
	doc.name = frappe.generate_hash(length=10)
	doc.db_insert()
	return doc.name


def run_report():
	return execute({"company": "_Test Company", "item_code": "_Test Item"})[1]
