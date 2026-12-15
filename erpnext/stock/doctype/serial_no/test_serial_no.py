# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

# ERPNext - web based ERP (http://erpnext.com)
# For license information, please see license.txt


from contextlib import contextmanager

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt, set_perpetual_inventory
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.doctype.stock_entry.test_stock_entry import make_serialized_item
from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
from erpnext.tests.utils import rollback_to_savepoint

test_dependencies = ["Item"]
test_records = frappe.get_test_records("Serial No")

from erpnext.stock.doctype.serial_no.serial_no import *


class TestSerialNo(FrappeTestCase):
	def test_cannot_create_direct(self):
		frappe.delete_doc_if_exists("Serial No", "_TCSER0001")

		sr = frappe.new_doc("Serial No")
		sr.item_code = "_Test Serialized Item"
		sr.warehouse = "_Test Warehouse - _TC"
		sr.serial_no = "_TCSER0001"
		sr.purchase_rate = 10
		self.assertRaises(SerialNoCannotCreateDirectError, sr.insert)

		sr.warehouse = None
		sr.insert()
		self.assertTrue(sr.name)

		sr.warehouse = "_Test Warehouse - _TC"
		self.assertRaises(SerialNoCannotCannotChangeError, sr.save)

	def test_inter_company_transfer(self):
		set_perpetual_inventory(0, "_Test Company 1")
		set_perpetual_inventory(0)
		se = make_serialized_item(target_warehouse="_Test Warehouse - _TC")
		serial_nos = get_serial_nos(se.get("items")[0].serial_no)

		create_delivery_note(item_code="_Test Serialized Item With Series", qty=1, serial_no=serial_nos[0])

		wh = create_warehouse("_Test Warehouse", company="_Test Company 1")
		make_purchase_receipt(item_code="_Test Serialized Item With Series", qty=1, serial_no=serial_nos[0],
			company="_Test Company 1", warehouse=wh)

		serial_no = frappe.db.get_value("Serial No", serial_nos[0], ["warehouse", "company"], as_dict=1)

		self.assertEqual(serial_no.warehouse, wh)
		self.assertEqual(serial_no.company, "_Test Company 1")

	def tearDown(self):
		frappe.db.rollback()


class TestSerialNoForkCode(FrappeTestCase):
	ITEM = "_Test Serial No Fork Item"
	WAREHOUSE = "_Test Warehouse - _TC"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		make_item(cls.ITEM, {"is_stock_item": 1, "has_serial_no": 1, "warranty_period": 30})

	def setUp(self):
		frappe.db.savepoint("before_test_serial_no_fork_code")
		self.addCleanup(frappe.db.rollback, save_point="before_test_serial_no_fork_code")

	@contextmanager
	def raises_and_rollback(self, exception, regex=""):
		frappe.db.savepoint("before_raises")
		try:
			with self.assertRaisesRegex(exception, regex):
				yield
		finally:
			rollback_to_savepoint("before_raises")

	def receive(self, serial_no, supplier="_Test Supplier", **args):
		return make_purchase_receipt(item_code=self.ITEM, qty=len(get_serial_nos(serial_no)), rate=100, serial_no=serial_no,
			supplier=supplier, warehouse=self.WAREHOUSE, **args)

	def test_validations(self):
		sr = frappe.get_doc({"doctype": "Serial No", "serial_no": "_TSNF-V1", "item_code": "_Test Item"})
		self.assertRaisesRegex(frappe.ValidationError, "is not setup for Serial Nos", sr.insert)

		self.receive("_TSNF-V1")
		sr = frappe.get_doc("Serial No", "_TSNF-V1")
		sr.item_code = "_Test Serialized Item"
		self.assertRaises(SerialNoCannotCannotChangeError, sr.save)
		sr.reload()
		sr.warehouse = "_Test Warehouse 1 - _TC"
		self.assertRaises(SerialNoCannotCannotChangeError, sr.save)

		self.assertRaisesRegex(frappe.ValidationError, "cannot be merged", sr.before_rename, "_TSNF-V1", "_TSNF-V2", merge=True)

	def test_rename_updates_serial_no_fields(self):
		pr = self.receive("_TSNF-R1\n_TSNF-R10")
		frappe.rename_doc("Serial No", "_TSNF-R1", "_TSNF-R2")

		# Only the renamed serial no changes, not one it's part of
		self.assertEqual(frappe.db.get_value("Purchase Receipt Item", pr.items[0].name, "serial_no"), "_TSNF-R2\n_TSNF-R10")
		self.assertEqual(frappe.db.get_value("Stock Ledger Entry", {"voucher_no": pr.name}, "serial_no"), "_TSNF-R2\n_TSNF-R10")

	def test_purchase_delivery_and_warranty(self):
		pr = self.receive("_TSNF-D1")
		sr = frappe.get_doc("Serial No", "_TSNF-D1")
		self.assertEqual((sr.status, sr.supplier, sr.purchase_document_no, sr.warranty_status), ("Active", "_Test Supplier", pr.name, None))
		self.assertFalse(sr.cant_change_customer())

		dn = create_delivery_note(item_code=self.ITEM, qty=1, serial_no="_TSNF-D1", customer="_Test Customer")
		sr.reload()
		self.assertEqual((sr.status, sr.customer, sr.delivery_document_no), ("Delivered", "_Test Customer", dn.name))
		self.assertEqual((str(sr.warranty_expiry_date), sr.warranty_status), (add_days(dn.posting_date, 30), "Under Warranty"))
		self.assertTrue(sr.cant_change_customer())

		# Expired warranties are updated
		sr.db_set("warranty_expiry_date", add_days(nowdate(), -1))
		update_warranty_status()
		self.assertEqual(frappe.db.get_value("Serial No", sr.name, "warranty_status"), "Out of Warranty")
		# Also when the status was never set
		sr.db_set("warranty_status", None)
		update_warranty_status()
		self.assertEqual(frappe.db.get_value("Serial No", sr.name, "warranty_status"), "Out of Warranty")

		self.assertEqual(get_delivery_note_serial_no(self.ITEM, 1, dn.name), "_TSNF-D1")
		self.assertEqual(get_serial_no_item_customer("_TSNF-D1"), {
			"item_code": self.ITEM, "item_name": self.ITEM, "customer": "_Test Customer",
			"customer_name": frappe.db.get_value("Customer", "_Test Customer", "customer_name"),
		})
		self.assertRaisesRegex(frappe.ValidationError, "does not exist", get_serial_no_item_customer, "_TSNF-NONE")

		# Returned: in stock again, with no delivery
		return_dn = create_delivery_note(item_code=self.ITEM, qty=-1, serial_no="_TSNF-D1", is_return=1, return_against=dn.name)
		sr.reload()
		self.assertEqual((sr.status, sr.delivery_document_no, sr.warranty_expiry_date, sr.purchase_document_no), ("Active", None, None, pr.name))
		self.assertTrue(return_dn.name)

	def test_reservation(self):
		self.receive("_TSNF-RS1")
		sr = frappe.get_doc("Serial No", "_TSNF-RS1")

		sr.db_set("is_reserved", 1)
		dn = create_delivery_note(item_code=self.ITEM, qty=1, serial_no=sr.name, do_not_submit=True)
		with self.raises_and_rollback(frappe.ValidationError, "reserved without a Customer"):
			dn.submit()

		sr.db_set("reserved_customer", "_Test Customer 1")
		dn.reload()
		with self.raises_and_rollback(frappe.ValidationError, "reserved for Customer"):
			dn.submit()

		# only deliveries are checked: it moves like any other
		other_warehouse = create_warehouse("_Test Serial No Fork Warehouse")
		transfer = make_stock_entry(item_code=self.ITEM, source=self.WAREHOUSE, target=other_warehouse, qty=1,
			serial_no=sr.name)
		self.assertEqual(frappe.db.get_value("Serial No", sr.name, ["warehouse", "is_reserved"]), (other_warehouse, 1))
		transfer.cancel()

		dn = create_delivery_note(item_code=self.ITEM, qty=1, serial_no=sr.name, customer="_Test Customer 1")
		self.assertEqual(frappe.db.get_value("Serial No", sr.name, ["is_reserved", "customer"]), (0, "_Test Customer 1"))

	def test_serial_nos_bought_back_to_back_are_reserved(self):
		from erpnext.buying.doctype.purchase_order.purchase_order import (
			make_purchase_receipt as make_receipt_from_order,
		)
		from erpnext.selling.doctype.sales_order.sales_order import make_purchase_order
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

		so = make_sales_order(item_code=self.ITEM, qty=2, customer="_Test Customer 1", warehouse=self.WAREHOUSE)
		po = make_purchase_order(so.name)
		po.supplier = "_Test Supplier"
		po.items[0].warehouse = self.WAREHOUSE
		po.items[0].qty = 3
		po.submit()

		pr = make_receipt_from_order(po.name)
		pr.items[0].serial_no = "_TSNF-B2B1\n_TSNF-B2B2\n_TSNF-B2B4"
		pr.submit()
		for serial_no in ("_TSNF-B2B1", "_TSNF-B2B2"):
			self.assertEqual(frappe.db.get_value("Serial No", serial_no, ["is_reserved", "reserved_customer", "sales_order"]),
				(1, "_Test Customer 1", so.name))

		# one more than the order needs stays free
		self.assertEqual(frappe.db.get_value("Serial No", "_TSNF-B2B4", ["is_reserved", "sales_order"]), (0, None))

		# a receipt that isn't for an order reserves nothing
		self.receive("_TSNF-B2B3")
		self.assertEqual(frappe.db.get_value("Serial No", "_TSNF-B2B3", "is_reserved"), 0)

		pr.cancel()
		self.assertEqual(frappe.db.get_value("Serial No", "_TSNF-B2B1", ["is_reserved", "sales_order"]), (0, None))

	def test_qty_validations(self):
		# Extra serial nos for the qty are dropped before this, so not tested here
		self.receive("_TSNF-Q1\n_TSNF-Q2")

		for serial_no, qty, error in [
			("_TSNF-Q1\n_TSNF-Q1", 2, "Duplicate Serial No"),
			("_TSNF-Q9", 1, "is not in stock"),
		]:
			dn = create_delivery_note(item_code=self.ITEM, qty=qty, serial_no=serial_no, do_not_submit=True)
			with self.raises_and_rollback(frappe.ValidationError, error):
				dn.submit()

		dn = create_delivery_note(item_code="_Test Serialized Item", qty=1, serial_no="_TSNF-Q1", do_not_submit=True)
		with self.raises_and_rollback(SerialNoItemError):
			dn.submit()

	def test_auto_fetch(self):
		self.receive("_TSNF-A2", posting_date="2025-02-01")
		self.receive("_TSNF-A1", posting_date="2025-01-01")
		self.receive("_TSNF-A3", posting_date="2025-03-01")

		fetched = auto_fetch_serial_number(5, self.ITEM, self.WAREHOUSE)
		self.assertEqual([d for d in fetched if d.startswith("_TSNF-A")], ["_TSNF-A1", "_TSNF-A2", "_TSNF-A3"])
		self.assertEqual(len(auto_fetch_serial_number(2, self.ITEM, self.WAREHOUSE)), 2)
