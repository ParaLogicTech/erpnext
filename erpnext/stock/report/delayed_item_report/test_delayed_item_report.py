# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.report.delayed_item_report.delayed_item_report import execute
from erpnext.tests.utils import insert_record, make_restricted_user


class TestDelayedItemReport(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_delayed_item_report")
		self.addCleanup(frappe.db.rollback, save_point="before_test_delayed_item_report")

	def test_user_permissions(self):
		make_late_delivery("_Test Company")
		other = make_late_delivery("_Test Company 1")
		self.assertEqual(len(get_deliveries()), 2)

		make_restricted_user(self, ["Stock User"], "Company", "_Test Company 1")
		self.assertEqual(get_deliveries(), [other])


def make_late_delivery(company):
	order = insert_record("Sales Order", company=company, customer="_Test Customer", docstatus=1)
	order_item = insert_record(
		"Sales Order Item",
		parent=order,
		parenttype="Sales Order",
		parentfield="items",
		item_code="_Test Item",
		delivery_date="2045-06-10",
		docstatus=1,
	)
	delivery = insert_record(
		"Delivery Note",
		company=company,
		customer="_Test Customer",
		posting_date="2045-06-15",
		docstatus=1,
	)
	insert_record(
		"Delivery Note Item",
		parent=delivery,
		parenttype="Delivery Note",
		parentfield="items",
		item_code="_Test Item",
		qty=1,
		sales_order=order,
		sales_order_item=order_item,
		docstatus=1,
	)
	return delivery


def get_deliveries():
	data = execute({"based_on": "Delivery Note", "from_date": "2045-06-01", "to_date": "2045-06-30"})[1]
	return [d.name for d in data]
