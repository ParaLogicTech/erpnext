# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.doctype.proforma_invoice.proforma_invoice import make_sales_invoice, update_status
from erpnext.selling.doctype.sales_order.sales_order import make_proforma_invoice
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.item.test_item import make_item

ITEM = "_Test Proforma Item"


class TestProformaInvoice(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(ITEM, {"is_stock_item": 0})

	def setUp(self):
		frappe.db.savepoint("before_test_proforma_invoice")
		self.addCleanup(frappe.db.rollback, save_point="before_test_proforma_invoice")

	def test_proforma_from_sales_order(self):
		so = make_test_sales_order()
		proforma = make_proforma_invoice(so.name)
		proforma.insert()
		self.assertEqual((proforma.status, proforma.outstanding_amount), ("Draft", 1000))

		proforma.submit()
		self.assertEqual((proforma.status, proforma.billing_status, proforma.outstanding_amount), ("To Bill", "To Bill", 1000))
		self.assertEqual(frappe.db.get_value("Sales Order Item", so.items[0].name, "proforma_qty"), 10)

		# The order can't go on another Proforma Invoice
		self.assertEqual(make_proforma_invoice(so.name).items, [])

		proforma.cancel()
		self.assertEqual(frappe.db.get_value("Proforma Invoice", proforma.name, "status"), "Cancelled")
		self.assertEqual(frappe.db.get_value("Sales Order Item", so.items[0].name, "proforma_qty"), 0)

	def test_sales_order_must_be_submitted(self):
		so = make_test_sales_order()
		proforma = make_proforma_invoice(so.name)
		proforma.insert()

		frappe.db.set_value("Sales Order", so.name, "docstatus", 0)
		self.assertRaises(frappe.ValidationError, proforma.submit)

	def test_bill_proforma(self):
		so = make_test_sales_order()
		proforma = make_test_proforma(so)

		si = make_sales_invoice(proforma.name)
		self.assertEqual([(d.proforma_invoice, d.proforma_invoice_item, d.sales_order_item, d.qty) for d in si.items], [
			(proforma.name, proforma.items[0].name, so.items[0].name, 10),
		])
		self.assertEqual(si.update_stock, 0)
		si.items[0].qty = 4
		si.insert()
		si.submit()

		proforma.reload()
		self.assertEqual((proforma.items[0].billed_qty, proforma.per_billed, proforma.billing_status), (4, 40, "To Bill"))
		self.assertEqual(proforma.outstanding_amount, 0)

		# Only the rest is billed next
		si = make_sales_invoice(proforma.name)
		self.assertEqual([d.qty for d in si.items], [6])
		si.insert()
		si.submit()

		proforma.reload()
		self.assertEqual((proforma.status, proforma.billing_status, proforma.per_billed), ("Billed", "Billed", 100))
		self.assertEqual(make_sales_invoice(proforma.name).items, [])
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "billing_status"), "Billed")

	def test_items_only(self):
		so = make_test_sales_order()
		proforma = make_test_proforma(so, bill_to="_Test Customer 1")

		self.assertIsNone(make_sales_invoice(proforma.name, do_not_map_bill_to=1).bill_to)
		self.assertEqual(make_sales_invoice(proforma.name).bill_to, "_Test Customer 1")

		target = frappe.new_doc("Sales Invoice")
		target.customer = "_Test Customer"
		target = make_sales_invoice(proforma.name, target, only_items=1)
		self.assertEqual((target.bill_to, len(target.items)), (None, 1))

		# Rows already on the invoice aren't added again
		self.assertEqual(len(make_sales_invoice(proforma.name, target, only_items=1).items), 1)

	def test_close(self):
		so = make_test_sales_order()
		proforma = make_test_proforma(so)

		update_status("Closed", proforma.name)
		proforma.reload()
		self.assertEqual((proforma.status, proforma.billing_status, proforma.outstanding_amount), ("Closed", "Not Applicable", 0))

		update_status("Draft", proforma.name)
		proforma.reload()
		self.assertEqual((proforma.status, proforma.billing_status, proforma.outstanding_amount), ("To Bill", "To Bill", 1000))

	def test_advance_payment(self):
		so = make_test_sales_order()
		proforma = make_test_proforma(so)
		self.assertEqual(proforma.get_orders_for_advance_entries(), [("Sales Order", so.name)])

		details = proforma.get_reference_details_for_payment("Customer", "_Test Customer", proforma.debit_to, "Receive")
		self.assertEqual(details, {
			"total_amount": 1000, "outstanding_amount": 1000, "exchange_rate": 1, "posting_date": proforma.transaction_date,
		})

		pe = get_payment_entry("Proforma Invoice", proforma.name, bank_account="_Test Bank - _TC", bank_amount=300)
		pe.reference_no = "PROFORMA-ADVANCE"
		pe.reference_date = pe.posting_date
		pe.insert()
		pe.submit()

		proforma.reload()
		self.assertEqual((proforma.advance_paid, proforma.outstanding_amount), (300, 700))

		pe.cancel()
		proforma.reload()
		self.assertEqual((proforma.advance_paid, proforma.outstanding_amount), (0, 1000))


def make_test_sales_order():
	return make_sales_order(item_code=ITEM, qty=10, rate=100)


def make_test_proforma(so, **args):
	proforma = make_proforma_invoice(so.name)
	proforma.update(args)
	proforma.insert()
	proforma.submit()
	return proforma
