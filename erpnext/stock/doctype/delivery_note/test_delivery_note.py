# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import json
import unittest

import frappe
import frappe.defaults
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_days, cint, cstr, flt, nowdate, nowtime, today

from erpnext.accounts.doctype.account.test_account import create_account, get_inventory_account
from erpnext.accounts.utils import get_balance_on
from erpnext.selling.doctype.sales_order.test_sales_order import create_dn_against_so, make_sales_order
from erpnext.stock.doctype.delivery_note.delivery_note import make_delivery_trip, make_sales_invoice, make_sales_return
from erpnext.stock.doctype.item.test_item import create_item
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import get_gl_entries, set_perpetual_inventory
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from erpnext.stock.doctype.stock_entry.test_stock_entry import (
	get_qty_after_transaction,
	make_serialized_item,
	make_stock_entry,
)
from erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation import (
	create_stock_reconciliation,
	set_valuation_method,
)
from erpnext.stock.doctype.warehouse.test_warehouse import get_warehouse
from erpnext.stock.stock_ledger import get_previous_sle
from erpnext.tests.utils import assert_raises_and_rollback, rollback_to_savepoint, set_return_against_row_references


class TestDeliveryNote(IntegrationTestCase):
	def setUp(self):
		set_perpetual_inventory(0)

	@change_settings("Stock Settings", {"allow_negative_stock": 1})
	def test_over_billing_against_dn(self):
		dn = create_delivery_note(do_not_submit=True)
		self.assertRaises(frappe.ValidationError, make_sales_invoice, dn.name)

		dn.submit()
		si = make_sales_invoice(dn.name)
		self.assertEqual(len(si.get("items")), len(dn.get("items")))

	def test_delivery_note_no_gl_entry(self):
		company = frappe.db.get_value("Warehouse", "_Test Warehouse - _TC", "company")
		set_perpetual_inventory(0, company)
		make_stock_entry(target="_Test Warehouse - _TC", qty=5, basic_rate=100)

		stock_queue = json.loads(get_previous_sle({
			"item_code": "_Test Item",
			"warehouse": "_Test Warehouse - _TC",
			"posting_date": nowdate(),
			"posting_time": nowtime(),
		}).stock_queue or "[]")

		dn = create_delivery_note()

		sle = frappe.get_doc("Stock Ledger Entry", {"voucher_type": "Delivery Note", "voucher_no": dn.name})

		self.assertEqual(sle.stock_value_difference, flt(-1 * stock_queue[0][1], sle.precision("stock_value_difference")))

		self.assertFalse(get_gl_entries("Delivery Note", dn.name))

	def test_delivery_note_gl_entry(self):
		frappe.db.get_value("Warehouse", "Stores - TCP1", "company")

		set_valuation_method("_Test Item", "FIFO")

		make_stock_entry(target="Stores - TCP1", qty=5, basic_rate=100)

		stock_in_hand_account = get_inventory_account("_Test Company with perpetual inventory")
		prev_bal = get_balance_on(stock_in_hand_account)

		dn = create_delivery_note(company="_Test Company with perpetual inventory", warehouse="Stores - TCP1", cost_center="Main - TCP1", expense_account="Cost of Goods Sold - TCP1")

		gl_entries = get_gl_entries("Delivery Note", dn.name)
		self.assertTrue(gl_entries)

		stock_value_difference = abs(frappe.db.get_value("Stock Ledger Entry",
			{"voucher_type": "Delivery Note", "voucher_no": dn.name}, "stock_value_difference"))

		expected_values = {
			stock_in_hand_account: [0.0, stock_value_difference],
			"Cost of Goods Sold - TCP1": [stock_value_difference, 0.0],
		}
		for _i, gle in enumerate(gl_entries):
			self.assertEqual([gle.debit, gle.credit], expected_values.get(gle.account))

		# check stock in hand balance
		bal = get_balance_on(stock_in_hand_account)
		self.assertEqual(flt(bal, 2), flt(prev_bal - stock_value_difference, 2))

		# back dated incoming entry
		make_stock_entry(posting_date=add_days(nowdate(), -2), target="Stores - TCP1",
			qty=5, basic_rate=100)

		gl_entries = get_gl_entries("Delivery Note", dn.name)
		self.assertTrue(gl_entries)

		stock_value_difference = abs(frappe.db.get_value("Stock Ledger Entry",
			{"voucher_type": "Delivery Note", "voucher_no": dn.name}, "stock_value_difference"))

		expected_values = {
			stock_in_hand_account: [0.0, stock_value_difference],
			"Cost of Goods Sold - TCP1": [stock_value_difference, 0.0],
		}
		for _i, gle in enumerate(gl_entries):
			self.assertEqual([gle.debit, gle.credit], expected_values.get(gle.account))

		dn.cancel()
		self.assertFalse(get_gl_entries("Delivery Note", dn.name))

	def test_delivery_note_gl_entry_packing_item(self):
		frappe.db.get_value("Warehouse", "Stores - TCP1", "company")

		make_stock_entry(item_code="_Test Item", target="Stores - TCP1", qty=10, basic_rate=100)
		make_stock_entry(item_code="_Test Item Home Desktop 100",
			target="Stores - TCP1", qty=10, basic_rate=100)

		stock_in_hand_account = get_inventory_account("_Test Company with perpetual inventory")
		prev_bal = get_balance_on(stock_in_hand_account)

		dn = create_delivery_note(item_code="_Test Product Bundle Item", company="_Test Company with perpetual inventory", warehouse="Stores - TCP1", cost_center="Main - TCP1", expense_account="Cost of Goods Sold - TCP1")

		stock_value_diff_rm1 = abs(frappe.db.get_value("Stock Ledger Entry",
			{"voucher_type": "Delivery Note", "voucher_no": dn.name, "item_code": "_Test Item"},
			"stock_value_difference"))

		stock_value_diff_rm2 = abs(frappe.db.get_value("Stock Ledger Entry",
			{"voucher_type": "Delivery Note", "voucher_no": dn.name,
				"item_code": "_Test Item Home Desktop 100"}, "stock_value_difference"))

		stock_value_diff = stock_value_diff_rm1 + stock_value_diff_rm2

		gl_entries = get_gl_entries("Delivery Note", dn.name)
		self.assertTrue(gl_entries)

		expected_values = {
			stock_in_hand_account: [0.0, stock_value_diff],
			"Cost of Goods Sold - TCP1": [stock_value_diff, 0.0],
		}
		for _i, gle in enumerate(gl_entries):
			self.assertEqual([gle.debit, gle.credit], expected_values.get(gle.account))

		# check stock in hand balance
		bal = get_balance_on(stock_in_hand_account)
		self.assertEqual(flt(bal, 2), flt(prev_bal - stock_value_diff, 2))

		dn.cancel()
		self.assertFalse(get_gl_entries("Delivery Note", dn.name))

	def test_serialized(self):
		se = make_serialized_item()
		serial_no = get_serial_nos(se.get("items")[0].serial_no)[0]

		dn = create_delivery_note(item_code="_Test Serialized Item With Series", serial_no=serial_no)

		self.check_serial_no_values(serial_no, {
			"warehouse": "",
			"delivery_document_no": dn.name,
		})

		si = make_sales_invoice(dn.name)
		si.insert(ignore_permissions=True)
		self.assertEqual(dn.items[0].serial_no, si.items[0].serial_no)

		dn.cancel()

		self.check_serial_no_values(serial_no, {
			"warehouse": "_Test Warehouse - _TC",
			"delivery_document_no": "",
		})

	def test_serialized_partial_sales_invoice(self):
		se = make_serialized_item()
		serial_no = get_serial_nos(se.get("items")[0].serial_no)
		serial_no = "\n".join(serial_no)

		dn = create_delivery_note(item_code="_Test Serialized Item With Series", qty=2, serial_no=serial_no)

		si = make_sales_invoice(dn.name)
		si.items[0].qty = 1
		si.submit()
		self.assertEqual(si.items[0].qty, 1)

		si = make_sales_invoice(dn.name)
		si.submit()
		self.assertEqual(si.items[0].qty, len(get_serial_nos(si.items[0].serial_no)))

	def test_serialize_status(self):
		from frappe.model.naming import make_autoname
		serial_no = frappe.get_doc({
			"doctype": "Serial No",
			"item_code": "_Test Serialized Item With Series",
			"serial_no": make_autoname("SR", "Serial No"),
		})
		serial_no.save()

		dn = create_delivery_note(item_code="_Test Serialized Item With Series",
			serial_no=serial_no.name, do_not_submit=True)

		assert_raises_and_rollback(self, frappe.ValidationError, dn.submit)

	def check_serial_no_values(self, serial_no, field_values):
		serial_no = frappe.get_doc("Serial No", serial_no)
		for field, value in field_values.items():
			self.assertEqual(cstr(serial_no.get(field)), value)

	def test_sales_return_for_non_bundled_items(self):
		company = frappe.db.get_value("Warehouse", "Stores - TCP1", "company")

		make_stock_entry(item_code="_Test Item", target="Stores - TCP1", qty=50, basic_rate=100)

		actual_qty_0 = get_qty_after_transaction(warehouse="Stores - TCP1")

		dn = create_delivery_note(qty=5, rate=500, warehouse="Stores - TCP1", company=company,
			expense_account="Cost of Goods Sold - TCP1", cost_center="Main - TCP1")

		actual_qty_1 = get_qty_after_transaction(warehouse="Stores - TCP1")
		self.assertEqual(actual_qty_0 - 5, actual_qty_1)

		# outgoing_rate
		outgoing_rate = frappe.db.get_value("Stock Ledger Entry", {"voucher_type": "Delivery Note",
			"voucher_no": dn.name}, "stock_value_difference") / 5

		# return entry
		dn1 = create_delivery_note(is_return=1, return_against=dn.name, qty=-2, rate=500,
			company=company, warehouse="Stores - TCP1", expense_account="Cost of Goods Sold - TCP1", cost_center="Main - TCP1")

		actual_qty_2 = get_qty_after_transaction(warehouse="Stores - TCP1")

		self.assertEqual(actual_qty_1 + 2, actual_qty_2)

		incoming_rate, stock_value_difference = frappe.db.get_value("Stock Ledger Entry",
			{"voucher_type": "Delivery Note", "voucher_no": dn1.name},
			["incoming_rate", "stock_value_difference"])

		# outgoing_rate is worked out from the rounded stock value difference
		self.assertAlmostEqual(incoming_rate, abs(outgoing_rate), delta=0.01)
		stock_in_hand_account = get_inventory_account(company, dn1.items[0].warehouse)

		gle_warehouse_amount = frappe.db.get_value("GL Entry", {"voucher_type": "Delivery Note",
			"voucher_no": dn1.name, "account": stock_in_hand_account}, "debit")

		self.assertEqual(gle_warehouse_amount, stock_value_difference)

	def test_return_entire_bundled_items(self):
		company = frappe.db.get_value("Warehouse", "Stores - TCP1", "company")

		create_stock_reconciliation(item_code="_Test Item",
			warehouse="Stores - TCP1", qty=50, rate=100,
			company=company, expense_account="Stock Adjustment - TCP1")
		create_stock_reconciliation(item_code="_Test Item Home Desktop 100",
			warehouse="Stores - TCP1", qty=50, rate=100,
			company=company, expense_account="Stock Adjustment - TCP1")

		actual_qty = get_qty_after_transaction(warehouse="Stores - TCP1")
		self.assertEqual(actual_qty, 50)

		dn = create_delivery_note(item_code="_Test Product Bundle Item",
			qty=5, rate=500, company=company, warehouse="Stores - TCP1", expense_account="Cost of Goods Sold - TCP1", cost_center="Main - TCP1")

		# qty after return
		actual_qty = get_qty_after_transaction(warehouse="Stores - TCP1")
		self.assertEqual(actual_qty, 25)

		# return 2 of the 5 bundles: the components follow the bundle qty
		dn1 = make_sales_return(dn.name)
		dn1.items[0].qty = -2
		dn1.insert()
		self.assertEqual([(d.item_code, d.qty) for d in dn1.bundled_items], [
			("_Test Item", -10),
			("_Test Item Home Desktop 100", -4),
		])
		dn1.submit()

		# qty after return
		actual_qty = get_qty_after_transaction(warehouse="Stores - TCP1")
		self.assertEqual(actual_qty, 35)

		# Check incoming rate for return entry
		incoming_rate, _stock_value_difference = frappe.db.get_value("Stock Ledger Entry",
			{"voucher_type": "Delivery Note", "voucher_no": dn1.name},
			["incoming_rate", "stock_value_difference"])

		self.assertEqual(incoming_rate, 100)
		stock_in_hand_account = get_inventory_account("_Test Company", dn1.items[0].warehouse)

		# Check gl entry for warehouse
		gle_warehouse_amount = frappe.db.get_value("GL Entry", {"voucher_type": "Delivery Note",
			"voucher_no": dn1.name, "account": stock_in_hand_account}, "debit")

		self.assertEqual(gle_warehouse_amount, 1400)

	def test_return_for_serialized_items(self):
		se = make_serialized_item()
		serial_no = get_serial_nos(se.get("items")[0].serial_no)[0]

		dn = create_delivery_note(item_code="_Test Serialized Item With Series", rate=500, serial_no=serial_no)

		self.check_serial_no_values(serial_no, {
			"warehouse": "",
			"delivery_document_no": dn.name,
		})

		# return entry
		dn1 = create_delivery_note(item_code="_Test Serialized Item With Series",
			is_return=1, return_against=dn.name, qty=-1, rate=500, serial_no=serial_no)

		self.check_serial_no_values(serial_no, {
			"warehouse": "_Test Warehouse - _TC",
			"delivery_document_no": "",
		})

		dn1.cancel()

		self.check_serial_no_values(serial_no, {
			"warehouse": "",
			"delivery_document_no": dn.name,
		})

		# the return updated the Delivery Note's returned qty
		dn.reload()
		dn.cancel()

		self.check_serial_no_values(serial_no, {
			"warehouse": "_Test Warehouse - _TC",
			"delivery_document_no": "",
			"purchase_document_no": se.name,
		})

	# Temporary: Stock Ledger Entry Dependency can't tell apart the entries of one row (several items or warehouses),
	# so this fails with "Invalid reference in Stock Ledger Entry Dependency" until that is fixed
	@unittest.expectedFailure
	def test_delivery_of_bundled_items_to_target_warehouse(self):
		company = frappe.db.get_value("Warehouse", "Stores - TCP1", "company")

		set_valuation_method("_Test Item", "FIFO")
		set_valuation_method("_Test Item Home Desktop 100", "FIFO")

		target_warehouse = get_warehouse(company=company, abbr="TCP1",
			warehouse_name="_Test Customer Warehouse").name

		for warehouse in ("Stores - TCP1", target_warehouse):
			create_stock_reconciliation(item_code="_Test Item", warehouse=warehouse, company=company,
				expense_account="Stock Adjustment - TCP1", qty=500, rate=100)
			create_stock_reconciliation(item_code="_Test Item Home Desktop 100", company=company,
				expense_account="Stock Adjustment - TCP1", warehouse=warehouse, qty=500, rate=100)

		dn = create_delivery_note(item_code="_Test Product Bundle Item",
			company="_Test Company with perpetual inventory", cost_center="Main - TCP1",
			expense_account="Cost of Goods Sold - TCP1", do_not_submit=True, qty=5, rate=500,
			warehouse="Stores - TCP1", target_warehouse=target_warehouse)

		dn.submit()

		# qty after delivery
		actual_qty_at_source = get_qty_after_transaction(warehouse="Stores - TCP1")
		self.assertEqual(actual_qty_at_source, 475)

		actual_qty_at_target = get_qty_after_transaction(warehouse=target_warehouse)
		self.assertEqual(actual_qty_at_target, 525)

		# stock value diff for source warehouse for "_Test Item"
		stock_value_difference = frappe.db.get_value("Stock Ledger Entry",
			{"voucher_type": "Delivery Note", "voucher_no": dn.name,
				"item_code": "_Test Item", "warehouse": "Stores - TCP1"},
			"stock_value_difference")

		# stock value diff for target warehouse
		stock_value_difference1 = frappe.db.get_value("Stock Ledger Entry",
			{"voucher_type": "Delivery Note", "voucher_no": dn.name,
				"item_code": "_Test Item", "warehouse": target_warehouse},
			"stock_value_difference")

		self.assertEqual(abs(stock_value_difference), stock_value_difference1)

		# Check gl entries
		gl_entries = get_gl_entries("Delivery Note", dn.name)
		self.assertTrue(gl_entries)

		stock_value_difference = abs(frappe.db.sql("""select sum(stock_value_difference)
			from `tabStock Ledger Entry` where voucher_type='Delivery Note' and voucher_no=%s
			and warehouse='Stores - TCP1'""", dn.name)[0][0])

		expected_values = {
			"Stock In Hand - TCP1": [0.0, stock_value_difference],
			target_warehouse: [stock_value_difference, 0.0],
		}
		for _i, gle in enumerate(gl_entries):
			self.assertEqual([gle.debit, gle.credit], expected_values.get(gle.account))

	def test_closed_delivery_note(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import update_delivery_note_status
		from erpnext.tests.utils import get_user_without_roles

		make_stock_entry(target="Stores - TCP1", qty=1, basic_rate=100)
		dn = create_delivery_note(company="_Test Company with perpetual inventory", warehouse="Stores - TCP1", cost_center="Main - TCP1", expense_account="Cost of Goods Sold - TCP1", do_not_submit=True)

		dn.submit()

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, update_delivery_note_status, dn.name, "Closed")
		frappe.set_user("Administrator")

		update_delivery_note_status(dn.name, "Closed")
		self.assertEqual(frappe.db.get_value("Delivery Note", dn.name, "Status"), "Closed")

	def test_dn_billing_status_case1(self):
		# SO -> DN -> SI
		so = make_sales_order()
		dn = create_dn_against_so(so.name, delivered_qty=2)

		self.assertEqual(dn.status, "To Bill")
		self.assertEqual(dn.per_billed, 0)

		si = make_sales_invoice(dn.name)
		si.submit()

		dn.load_from_db()
		self.assertEqual(dn.get("items")[0].billed_amt, 200)
		self.assertEqual(dn.per_billed, 100)
		self.assertEqual(dn.status, "Completed")

	@change_settings("Stock Settings", {"allow_negative_stock": 0})
	def test_dn_billing_status_case2(self):
		# SO -> SI and SO -> DN1, DN2
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note, make_sales_invoice

		so = make_sales_order()

		si = make_sales_invoice(so.name)
		si.get("items")[0].qty = 5
		si.insert()
		si.submit()

		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)

		dn1 = make_delivery_note(so.name)
		dn1.set_posting_time = 1
		dn1.posting_time = "10:00"
		dn1.get("items")[0].qty = 2
		dn1.submit()

		self.assertEqual(dn1.get("items")[0].billed_amt, 200)
		self.assertEqual(dn1.per_billed, 100)
		self.assertEqual(dn1.status, "Completed")

		dn2 = make_delivery_note(so.name)
		dn2.set_posting_time = 1
		dn2.posting_time = "08:00"
		dn2.get("items")[0].qty = 4
		dn2.submit()

		dn1.load_from_db()
		self.assertEqual(dn1.get("items")[0].billed_amt, 100)
		self.assertEqual(dn1.per_billed, 50)
		self.assertEqual(dn1.status, "To Bill")

		self.assertEqual(dn2.get("items")[0].billed_amt, 400)
		self.assertEqual(dn2.per_billed, 100)
		self.assertEqual(dn2.status, "Completed")

	@change_settings("Stock Settings", {"allow_negative_stock": 0})
	def test_dn_billing_status_case3(self):
		# SO -> DN1 -> SI and SO -> SI and SO -> DN2
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
		from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice as make_sales_invoice_from_so
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)

		so = make_sales_order()

		dn1 = make_delivery_note(so.name)
		dn1.set_posting_time = 1
		dn1.posting_time = "10:00"
		dn1.get("items")[0].qty = 2
		dn1.submit()

		si1 = make_sales_invoice(dn1.name)
		si1.submit()

		dn1.load_from_db()
		self.assertEqual(dn1.per_billed, 100)

		si2 = make_sales_invoice_from_so(so.name)
		si2.get("items")[0].qty = 4
		si2.submit()

		dn2 = make_delivery_note(so.name)
		dn2.posting_time = "08:00"
		dn2.get("items")[0].qty = 5
		dn2.submit()

		dn1.load_from_db()
		self.assertEqual(dn1.get("items")[0].billed_amt, 200)
		self.assertEqual(dn1.per_billed, 100)
		self.assertEqual(dn1.status, "Completed")

		self.assertEqual(dn2.get("items")[0].billed_amt, 400)
		self.assertEqual(dn2.per_billed, 80)
		self.assertEqual(dn2.status, "To Bill")

	def test_dn_billing_status_case4(self):
		# SO -> SI -> DN
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_delivery_note
		from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

		so = make_sales_order()

		si = make_sales_invoice(so.name)
		si.submit()

		dn = make_delivery_note(si.name)
		dn.submit()

		self.assertEqual(dn.get("items")[0].billed_amt, 1000)
		self.assertEqual(dn.per_billed, 100)
		self.assertEqual(dn.status, "Completed")

	@change_settings("Selling Settings", {"dn_required": "Required after Sales Invoice"})
	@change_settings("Stock Settings", {"allow_delivery_returns_after_billing": 1})
	def test_credit_note_against_return_of_dn_against_si(self):
		# SI -> DN -> DN Return -> Credit Note
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_delivery_note
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
		from erpnext.controllers.queries import _get_delivery_notes_to_be_billed

		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=5, basic_rate=100)

		si = create_sales_invoice(qty=5)
		dn = make_delivery_note(si.name)
		dn.submit()

		dn_return = make_sales_return(dn.name)
		dn_return.items[0].qty = -2
		dn_return.submit()
		self.assertEqual([(d.sales_invoice, d.sales_invoice_item) for d in dn_return.items], [(None, None)])
		self.assertEqual((dn_return.status, dn_return.billing_status), ("Return", "To Bill"))
		to_bill = _get_delivery_notes_to_be_billed(filters={"customer": si.customer, "is_return": 1})
		self.assertIn(dn_return.name, [d.name for d in to_bill])

		si.reload()
		self.assertEqual((si.items[0].delivered_qty, si.delivery_status), (5, "Delivered"))

		# the return of a delivery not made from an invoice has nothing to bill
		with change_settings("Selling Settings", {"dn_required": "No"}):
			other_dn = create_delivery_note(qty=1)
		other_return = make_sales_return(other_dn.name)
		other_return.submit()
		self.assertEqual(other_return.billing_status, "Not Applicable")

		credit_note = make_sales_invoice(dn_return.name)
		self.assertEqual([(d.delivery_note_item, d.qty) for d in credit_note.items], [(dn_return.items[0].name, -2)])
		credit_note.submit()

		dn_return.reload()
		self.assertEqual((dn_return.items[0].billed_qty, dn_return.billing_status), (-2, "Billed"))
		self.assertEqual(credit_note.delivery_status, "Delivered")

	def test_delivery_trip(self):
		dn = create_delivery_note()
		dt = make_delivery_trip(dn.name)
		self.assertEqual(dn.name, dt.delivery_stops[0].delivery_note)

	@change_settings("Accounts Settings", {"allow_cost_center_in_entry_of_bs_account": 1})
	def test_delivery_note_with_cost_center(self):
		from erpnext.accounts.doctype.cost_center.test_cost_center import create_cost_center
		cost_center = "_Test Cost Center for BS Account - TCP1"
		create_cost_center(cost_center_name="_Test Cost Center for BS Account", company="_Test Company with perpetual inventory")

		frappe.db.get_value("Warehouse", "Stores - TCP1", "company")

		set_valuation_method("_Test Item", "FIFO")

		make_stock_entry(target="Stores - TCP1", qty=5, basic_rate=100)

		stock_in_hand_account = get_inventory_account("_Test Company with perpetual inventory")
		dn = create_delivery_note(company="_Test Company with perpetual inventory", warehouse="Stores - TCP1", expense_account="Cost of Goods Sold - TCP1", cost_center=cost_center)

		gl_entries = get_gl_entries("Delivery Note", dn.name)
		self.assertTrue(gl_entries)

		expected_values = {
			"Cost of Goods Sold - TCP1": {
				"cost_center": cost_center,
			},
			stock_in_hand_account: {
				"cost_center": cost_center,
			},
		}
		for _i, gle in enumerate(gl_entries):
			self.assertEqual(expected_values[gle.account]["cost_center"], gle.cost_center)

	@change_settings("Accounts Settings", {"allow_cost_center_in_entry_of_bs_account": 1})
	def test_delivery_note_cost_center_with_balance_sheet_account(self):
		cost_center = "Main - TCP1"

		frappe.db.get_value("Warehouse", "Stores - TCP1", "company")

		set_valuation_method("_Test Item", "FIFO")

		make_stock_entry(target="Stores - TCP1", qty=5, basic_rate=100)

		stock_in_hand_account = get_inventory_account("_Test Company with perpetual inventory")
		dn = create_delivery_note(company="_Test Company with perpetual inventory", warehouse="Stores - TCP1", cost_center="Main - TCP1", expense_account="Cost of Goods Sold - TCP1",
			do_not_submit=1)

		dn.get("items")[0].cost_center = None
		dn.submit()

		gl_entries = get_gl_entries("Delivery Note", dn.name)

		self.assertTrue(gl_entries)
		expected_values = {
			"Cost of Goods Sold - TCP1": {
				"cost_center": cost_center,
			},
			stock_in_hand_account: {
				"cost_center": cost_center,
			},
		}
		for _i, gle in enumerate(gl_entries):
			self.assertEqual(expected_values[gle.account]["cost_center"], gle.cost_center)

	def test_make_sales_invoice_from_dn_for_returned_qty(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice

		so = make_sales_order(qty=2)
		so.submit()

		dn = make_delivery_note(so.name)
		dn.submit()

		dn1 = create_delivery_note(is_return=1, return_against=dn.name, qty=-1, do_not_submit=True)
		dn1.items[0].sales_order = so.name
		dn1.items[0].sales_order_item = so.items[0].name
		dn1.items[0].delivery_note_item = dn.items[0].name
		dn1.submit()

		si = make_sales_invoice(dn.name)
		self.assertEqual(si.items[0].qty, 1)

	def test_make_sales_invoice_from_dn_with_returned_qty_duplicate_items(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice

		dn = create_delivery_note(qty=8, do_not_submit=True)
		dn.append("items", {
			"item_code": "_Test Item",
			"warehouse": "_Test Warehouse - _TC",
			"qty": 1,
			"rate": 100,
			"conversion_factor": 1.0,
			"expense_account": "Cost of Goods Sold - _TC",
			"cost_center": "_Test Cost Center - _TC",
		})
		dn.submit()

		si1 = make_sales_invoice(dn.name)
		si1.items[0].qty = 4
		si1.items.pop(1)
		si1.save()
		si1.submit()

		dn1 = create_delivery_note(is_return=1, return_against=dn.name, qty=-2, do_not_submit=True)
		dn1.items[0].delivery_note_item = dn.items[0].name
		dn1.submit()

		si2 = make_sales_invoice(dn.name)
		self.assertEqual(si2.items[0].qty, 2)
		self.assertEqual(si2.items[1].qty, 1)


class TestDeliveryNoteForkCode(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_delivery_note_fork_code")
		self.addCleanup(rollback_to_savepoint, "before_test_delivery_note_fork_code")
		self.addCleanup(frappe.clear_document_cache, "Selling Settings", "Selling Settings")
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=20, basic_rate=100)

	def test_previous_documents_submitted(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		si = create_sales_invoice(do_not_submit=1)
		dn = create_delivery_note(do_not_save=True)
		dn.items[0].sales_invoice = si.name
		self.assertRaisesRegex(frappe.ValidationError, f"Sales Invoice {si.name} is not submitted", dn.validate_previous_docstatus)

		so = make_sales_order(do_not_submit=True)
		dn.items[0].update({"sales_invoice": None, "sales_order": so.name})
		self.assertRaisesRegex(frappe.ValidationError, f"Sales Order {so.name} is not submitted", dn.validate_previous_docstatus)

		dn.items[0].sales_order = None
		dn.return_against = create_delivery_note(do_not_submit=True).name
		self.assertRaisesRegex(frappe.ValidationError, "Return Against Delivery Note .* is not submitted", dn.validate_previous_docstatus)

	def test_return_for_another_customer(self):
		dn = create_delivery_note(qty=2)
		return_dn = make_sales_return(dn.name)
		return_dn.customer = "_Test Customer 1"
		self.assertRaisesRegex(frappe.ValidationError, f"Customer must be same as .*{dn.name}", return_dn.validate_return_against, dn)

	def test_order_required(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		si = create_sales_invoice()
		frappe.db.set_single_value("Selling Settings", "so_required", "Yes")
		frappe.clear_document_cache("Selling Settings", "Selling Settings")
		dn = create_delivery_note(do_not_save=True)
		self.assertRaisesRegex(frappe.ValidationError, "Sales Order is required", dn.validate_order_required)

		# The Transaction Type decides over the settings
		frappe.get_doc({"doctype": "Transaction Type", "transaction_type_name": "_Test DN Type", "selling": 1,
			"so_required": "No", "dn_required": "Required after Sales Invoice"}).insert()
		dn.transaction_type = "_Test DN Type"
		self.assertRaisesRegex(frappe.ValidationError, "Sales Invoice is required", dn.validate_order_required)
		dn.items[0].sales_invoice = si.name
		dn.validate_order_required()

		# Not for returns
		dn = create_delivery_note(do_not_save=True)
		dn.is_return = 1
		dn.validate_order_required()

	def test_make_proforma_invoice(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_proforma_invoice

		dn = create_delivery_note(qty=5)
		pfi = make_proforma_invoice(dn.name)
		self.assertEqual((pfi.doctype, pfi.customer), ("Proforma Invoice", dn.customer))
		self.assertEqual([(d.delivery_note, d.delivery_note_item, d.qty) for d in pfi.items], [(dn.name, dn.items[0].name, 5)])

		pfi.items[0].qty = 2
		pfi.insert()
		pfi.submit()
		dn.reload()
		self.assertEqual(dn.items[0].proforma_qty, 2)
		self.assertEqual(make_proforma_invoice(dn.name).items[0].qty, 3)

		# Only the items, into another Proforma Invoice
		target = frappe.new_doc("Proforma Invoice")
		target.customer = "_Test Customer 1"
		pfi = make_proforma_invoice(dn.name, target_doc=target, only_items=1)
		self.assertEqual((pfi.customer, [d.qty for d in pfi.items]), ("_Test Customer 1", [3]))

		return_dn = make_sales_return(dn.name)
		return_dn.items[0].qty = -1
		return_dn.submit()
		self.assertRaises(frappe.ValidationError, make_proforma_invoice, return_dn.name)

	def test_depreciation_billing(self):
		dn = create_delivery_note()
		make_depreciation_invoice(dn, make_sales_invoice, "After Depreciation Amount", 20)
		dn.load_from_db()
		self.assertEqual(dn.per_billed, 0)

		make_depreciation_invoice(dn, make_sales_invoice, "Depreciation Amount Only", 20)
		dn.load_from_db()
		self.assertEqual(dn.per_billed, 100)

	def test_depreciation_billing_without_customer_share(self):
		dn = create_delivery_note()
		make_depreciation_invoice(dn, make_sales_invoice, "After Depreciation Amount", 0)
		dn.load_from_db()
		self.assertEqual(dn.per_billed, 100)

	def test_depreciation_billing_through_sales_order_without_customer_share(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice as make_sales_invoice_from_so

		so = make_sales_order(qty=1)
		make_depreciation_invoice(so, make_sales_invoice_from_so, "After Depreciation Amount", 0)
		dn = create_dn_against_so(so.name, delivered_qty=1)
		self.assertEqual(dn.per_billed, 100)

	def test_depreciation_proforma(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_proforma_invoice

		dn = create_delivery_note()
		make_depreciation_invoice(dn, make_proforma_invoice, "After Depreciation Amount", 20)
		dn.load_from_db()
		self.assertEqual(dn.items[0].proforma_qty, 0)

		make_depreciation_invoice(dn, make_proforma_invoice, "Depreciation Amount Only", 20)
		dn.load_from_db()
		self.assertEqual(dn.items[0].proforma_qty, 1)

		dn = create_delivery_note()
		make_depreciation_invoice(dn, make_proforma_invoice, "After Depreciation Amount", 0)
		dn.load_from_db()
		self.assertEqual(dn.items[0].proforma_qty, 1)

	def test_close_and_reopen(self):
		dn = create_delivery_note(qty=2)
		self.assertEqual(dn.billing_status, "To Bill")
		dn.update_status("Closed")
		dn.reload()
		self.assertEqual((dn.status, dn.billing_status), ("Closed", "Not Applicable"))
		dn.update_status("Submitted")
		dn.reload()
		self.assertEqual(dn.billing_status, "To Bill")

	def test_close_with_unbilled_stock(self):
		account = frappe.db.exists("Account", {"account_name": "_Test Stock Delivered But Not Billed", "company": "_Test Company"})
		if not account:
			account = frappe.get_doc({"doctype": "Account", "account_name": "_Test Stock Delivered But Not Billed",
				"parent_account": "Current Assets - _TC", "company": "_Test Company"}).insert().name
		frappe.db.set_value("Company", "_Test Company", "stock_delivered_but_not_billed", account)
		frappe.clear_document_cache("Company", "_Test Company")
		self.addCleanup(frappe.clear_document_cache, "Company", "_Test Company")

		# Its cost is held until it's invoiced, so it can't be closed before
		dn = create_delivery_note(qty=2)
		self.assertEqual(dn.items[0].unbilled_stock_account, account)
		self.assertRaisesRegex(frappe.ValidationError, "Invoice or return it before closing", dn.update_status, "Closed")

		# Invoiced in part and the rest returned: nothing is held
		si = make_sales_invoice(dn.name)
		si.items[0].qty = 1
		si.insert()
		si.submit()
		dn.reload()
		self.assertRaises(frappe.ValidationError, dn.update_status, "Closed")
		return_dn = make_sales_return(dn.name)
		return_dn.items[0].qty = -1
		return_dn.submit()
		dn.reload()
		dn.update_status("Closed")
		self.assertEqual(frappe.db.get_value("Delivery Note", dn.name, "status"), "Closed")

		# Billed from the Sales Order directly while held (as before invoices were stopped from doing it): it counts as
		# billed, its cost is held either way, so it can be closed
		from unittest.mock import patch

		from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
		from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice as make_invoice_from_sales_order

		so = make_sales_order(qty=1)
		si = make_invoice_from_sales_order(so.name)
		si.insert()
		dn = make_delivery_note(so.name)
		dn.insert()
		dn.submit()
		with patch.object(SalesInvoice, "validate_unbilled_deliveries_against_sales_order"):
			si.submit()
		dn.reload()
		self.assertEqual((dn.items[0].unbilled_stock_account, dn.items[0].billed_qty), (account, 1))
		dn.update_status("Closed")
		self.assertEqual(frappe.db.get_value("Delivery Note", dn.name, "status"), "Closed")

	def test_bundle_components_follow_the_order_qty_per_bundle(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note

		bundle_item = make_bundle_with_qty_on_order()
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=2, basic_rate=100)

		# the item and its qty are entered on the order: 2 per bundle
		so = make_sales_order(item_code=bundle_item, qty=2, do_not_submit=True)
		so.bundled_items[0].update({"item_code": "_Test Item", "qty": 4})
		so.submit()

		dn = make_delivery_note(so.name)
		dn.items[0].qty = 1
		dn.insert()
		self.assertEqual([(d.item_code, d.qty, d.allow_edit_qty) for d in dn.bundled_items], [("_Test Item", 2, 0)])
		dn.submit()

		so.reload()
		self.assertEqual((so.items[0].delivered_qty, so.bundled_items[0].delivered_qty), (1, 2))

		dn_return = make_sales_return(dn.name)
		dn_return.insert()
		self.assertEqual([(d.item_code, d.qty) for d in dn_return.bundled_items], [("_Test Item", -2)])

		dn = make_delivery_note(so.name)
		dn.items[0].qty = 0.5
		self.assertRaisesRegex(frappe.ValidationError, "must be a whole number", dn.insert)

	def set_unbilled_stock_account(self):
		account = frappe.db.exists("Account", {"account_name": "_Test Stock Delivered But Not Billed", "company": "_Test Company"})
		if not account:
			account = frappe.get_doc({"doctype": "Account", "account_name": "_Test Stock Delivered But Not Billed",
				"parent_account": "Current Assets - _TC", "company": "_Test Company"}).insert().name
		frappe.db.set_value("Company", "_Test Company", {"stock_delivered_but_not_billed": account, "enable_perpetual_inventory": 1})
		frappe.clear_document_cache("Company", "_Test Company")
		frappe.local.enable_perpetual_inventory = {}
		self.addCleanup(frappe.clear_document_cache, "Company", "_Test Company")
		self.addCleanup(setattr, frappe.local, "enable_perpetual_inventory", {})
		return account

	def test_return_clears_unbilled_stock_at_the_delivered_rate(self):
		from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
		from erpnext.stock.doctype.item.test_item import make_item

		account = self.set_unbilled_stock_account()
		component = make_item("_Test Unbilled Return Part", {"is_stock_item": 1, "valuation_method": "FIFO"}).name
		bundle_item = make_item("_Test Unbilled Return Kit", {"is_stock_item": 0}).name
		make_product_bundle(bundle_item, [component], qty=2)
		make_stock_entry(item_code=component, target="_Test Warehouse - _TC", qty=4, basic_rate=10)

		so = make_sales_order(item_code=bundle_item, qty=2)
		dn = make_delivery_note(so.name)
		dn.insert()
		dn.submit()

		# stock comes in at another rate: the components come back at the warehouse's rate, not the delivered one
		make_stock_entry(item_code=component, target="_Test Warehouse - _TC", qty=10, basic_rate=50)
		si = make_sales_invoice(dn.name)
		si.items[0].qty = 1
		si.insert()
		si.submit()
		dn_return = make_sales_return(dn.name)
		dn_return.items[0].qty = -1
		dn_return.submit()

		# the unbilled stock account is cleared at the delivered rate, the difference goes to the stock adjustment account
		self.assertEqual(get_gl_balances(dn_return.name), {
			"Stock In Hand - _TC": 100,
			account: -20,
			frappe.get_cached_value("Company", "_Test Company", "stock_adjustment_account"): -80,
		})
		self.assertEqual(sum(get_gl_balances(voucher_no).get(account, 0) for voucher_no in (dn.name, si.name, dn_return.name)), 0)

	def test_plain_item_return_posts_no_stock_adjustment(self):
		from erpnext.stock.doctype.item.test_item import make_item

		account = self.set_unbilled_stock_account()
		item_code = make_item("_Test Unbilled Return Item", {
			"is_stock_item": 1,
			"valuation_method": "Moving Average",
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [{"from_qty": 10, "from_uom": "_Test UOM", "to_qty": 1, "to_uom": "_Test UOM 1"}],
		}).name
		make_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=10, basic_rate=10)
		dn = create_delivery_note(item_code=item_code, qty=1, do_not_save=True)
		dn.items[0].update({"uom": "_Test UOM 1", "conversion_factor": 10})
		dn.insert()
		dn.submit()

		# the item comes back at the rate it was delivered at, not the warehouse's current rate, and in its stock UOM,
		# so nothing is left over
		make_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=10, basic_rate=50)
		dn_return = make_sales_return(dn.name)
		dn_return.items[0].update({"uom": "_Test UOM", "conversion_factor": 1, "qty": -1})
		dn_return.submit()
		self.assertEqual(get_gl_balances(dn_return.name), {"Stock In Hand - _TC": 10, account: -10})

	def test_return_follows_a_repost_of_the_delivery(self):
		from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
		from erpnext.stock.doctype.item.test_item import make_item

		account = self.set_unbilled_stock_account()
		component = make_item("_Test Unbilled Repost Part", {"is_stock_item": 1, "valuation_method": "Moving Average"}).name
		bundle_item = make_item("_Test Unbilled Repost Kit", {"is_stock_item": 0}).name
		make_product_bundle(bundle_item, [component], qty=2)
		make_stock_entry(item_code=component, target="_Test Warehouse - _TC", qty=4, basic_rate=10,
			posting_date=add_days(nowdate(), -3))

		dn = create_delivery_note(item_code=bundle_item, qty=1)
		dn_return = make_sales_return(dn.name)
		dn_return.submit()
		self.assertEqual(sum(get_gl_balances(voucher_no).get(account, 0) for voucher_no in (dn.name, dn_return.name)), 0)

		# a backdated receipt revalues the delivery, but not the bundle's return, which came back at the rate of its day
		make_stock_entry(item_code=component, target="_Test Warehouse - _TC", qty=4, basic_rate=40,
			posting_date=add_days(nowdate(), -1))
		self.assertEqual(get_gl_balances(dn.name)[account], 50)
		self.assertEqual(get_gl_balances(dn_return.name), {
			"Stock In Hand - _TC": 20,
			account: -50,
			frappe.get_cached_value("Company", "_Test Company", "stock_adjustment_account"): 30,
		})

	def test_partial_bundle_return(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note

		bundle_item = make_bundle_with_qty_on_order()
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=4, basic_rate=100)

		so = make_sales_order(item_code=bundle_item, qty=2, do_not_submit=True)
		so.bundled_items[0].update({"item_code": "_Test Item", "qty": 4})
		so.submit()
		dn = make_delivery_note(so.name)
		dn.insert()
		dn.submit()

		# 1 of the 2 bundles comes back and is delivered again
		dn_return = make_sales_return(dn.name)
		dn_return.items[0].qty = -1
		dn_return.reopen_order = 1
		dn_return.insert()
		self.assertEqual([(d.item_code, d.qty) for d in dn_return.bundled_items], [("_Test Item", -2)])
		dn_return.submit()

		so.reload()
		self.assertEqual((so.items[0].delivered_qty, so.bundled_items[0].delivered_qty), (1, 2))
		dn2 = make_delivery_note(so.name)
		self.assertEqual([(d.item_code, d.qty) for d in dn2.items], [(bundle_item, 1)])
		self.assertEqual([d.qty for d in dn2.bundled_items], [2])

		# the other one comes back without reopening the order
		dn_return = make_sales_return(dn.name)
		dn_return.items[0].qty = -1
		dn_return.reopen_order = 0
		dn_return.insert()
		self.assertEqual([d.qty for d in dn_return.bundled_items], [-2])
		dn_return.submit()

		# both returns count as returned, as for any row
		so.reload()
		self.assertEqual((so.items[0].delivered_qty, so.items[0].total_returned_qty), (1, 2))
		dn.reload()
		self.assertEqual(dn.items[0].returned_qty, 2)

	def test_return_of_two_rows_of_a_bundle(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note

		bundle_item = make_bundle_with_qty_on_order()
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=2, basic_rate=100)
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse 1 - _TC", qty=2, basic_rate=100)

		so = make_sales_order(item_code=bundle_item, qty=2, do_not_submit=True)
		so.bundled_items[0].update({"item_code": "_Test Item", "qty": 4})
		so.submit()

		# the 2 bundles in a row each, the second one's components from another warehouse
		dn = make_delivery_note(so.name)
		dn.items[0].qty = 1
		dn.append("items", dn.items[0].as_dict(no_default_fields=True))
		dn.insert()
		dn.bundled_items[1].warehouse = "_Test Warehouse 1 - _TC"
		dn.save()
		self.assertEqual([(d.qty, d.warehouse) for d in dn.bundled_items], [
			(2, "_Test Warehouse - _TC"),
			(2, "_Test Warehouse 1 - _TC"),
		])
		dn.submit()

		# each row's components come back to its own warehouse
		dn_return = make_sales_return(dn.name)
		dn_return.insert()
		self.assertEqual([(d.parent_detail_docname, d.qty, d.warehouse) for d in dn_return.bundled_items], [
			(dn_return.items[0].name, -2, "_Test Warehouse - _TC"),
			(dn_return.items[1].name, -2, "_Test Warehouse 1 - _TC"),
		])

		# Duplicate (which drops no copy fields) keeps each row's components too
		duplicate = frappe.copy_doc(dn, ignore_no_copy=False)
		duplicate.docstatus = 0
		duplicate.insert()
		self.assertEqual([d.warehouse for d in duplicate.bundled_items], ["_Test Warehouse - _TC", "_Test Warehouse 1 - _TC"])

	def test_amend_keeps_bundle_component_warehouse(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note

		bundle_item = make_bundle_with_qty_on_order()
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse 1 - _TC", qty=4, basic_rate=100)

		so = make_sales_order(item_code=bundle_item, qty=2, do_not_submit=True)
		so.bundled_items[0].update({"item_code": "_Test Item", "qty": 4})
		so.submit()
		dn = make_delivery_note(so.name)
		dn.insert()
		dn.bundled_items[0].warehouse = "_Test Warehouse 1 - _TC"
		dn.save()
		dn.submit()
		dn.cancel()

		# like the form's Amend, which keeps no copy fields
		amended = frappe.copy_doc(dn)
		amended.update({"amended_from": dn.name, "docstatus": 0})
		amended.insert()
		self.assertEqual([(d.qty, d.warehouse) for d in amended.bundled_items], [(4, "_Test Warehouse 1 - _TC")])

	def test_split_component_rows_follow_the_bundle_qty(self):
		dn = make_split_bundle_delivery()

		# fewer bundles: the first row covers them, the second is dropped
		dn.items[0].qty = 1
		dn.save()
		self.assertEqual([(d.qty, d.warehouse) for d in dn.bundled_items], [(2, "_Test Warehouse 1 - _TC")])

		dn.items[0].qty = 2
		dn.save()
		self.assertEqual([(d.qty, d.warehouse) for d in dn.bundled_items], [(4, "_Test Warehouse 1 - _TC")])

	def test_amend_keeps_split_component_rows(self):
		dn = make_split_bundle_delivery()
		dn.submit()
		dn.cancel()

		amended = frappe.copy_doc(dn)
		amended.update({"amended_from": dn.name, "docstatus": 0})
		amended.insert()
		self.assertEqual([(d.qty, d.warehouse) for d in amended.bundled_items], [
			(3, "_Test Warehouse 1 - _TC"),
			(1, "_Test Warehouse - _TC"),
		])

	def test_duplicate_keeps_split_component_rows(self):
		for fixed_qty in (False, True):
			duplicate = frappe.copy_doc(make_split_bundle_delivery(fixed_qty=fixed_qty), ignore_no_copy=False)
			duplicate.insert()
			# saved again, without the order components that tied the split rows together
			duplicate.save()
			self.assertEqual([(d.qty, d.warehouse) for d in duplicate.bundled_items], [
				(3, "_Test Warehouse 1 - _TC"),
				(1, "_Test Warehouse - _TC"),
			])

	def test_packed_qty_and_print(self):
		dn = create_delivery_note(qty=2, do_not_save=True)
		dn.validate_packed_qty()
		dn.items[0].packed_qty = 1
		self.assertRaises(frappe.ValidationError, dn.validate_packed_qty)
		dn.items[0].packed_qty = 2
		dn.validate_packed_qty()

		dn.set_company_address_doc_before_print()
		self.assertTrue(hasattr(dn, "company_address_doc"))

	def test_available_qty(self):
		from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.packing_slip.packing_slip import (
			make_delivery_note as make_delivery_note_from_package,
		)
		from erpnext.stock.tests.test_stock_availability import WAREHOUSE, make_availability_example

		example = make_availability_example()

		# Against the order
		dn = make_delivery_note_from_package(example.order_a_package.name)
		dn.insert()
		self.assertEqual((dn.items[0].actual_qty, dn.items[0].available_qty), (100, 55))

		# Bundled rows, without and with an order
		bundle_item = make_item(f"_Test Availability Kit {frappe.generate_hash(length=8)}", {"is_stock_item": 0}).name
		make_product_bundle(bundle_item, [example.item_code], qty=2)

		dn = create_delivery_note(customer=example.customer_w, item_code=bundle_item, qty=1, warehouse=WAREHOUSE,
			do_not_save=True)
		dn.insert()
		self.assertEqual((dn.bundled_items[0].actual_qty, dn.bundled_items[0].available_qty), (100, 25))

		so = make_sales_order(customer=example.customer_w, item_code=bundle_item, qty=1, warehouse=WAREHOUSE)
		dn = make_delivery_note(so.name)
		dn.insert()
		self.assertEqual(dn.bundled_items[0].available_qty, 25)


def get_gl_balances(voucher_no):
	balances = {}
	for d in frappe.get_all("GL Entry", filters={"voucher_no": voucher_no}, fields=["account", "debit", "credit"]):
		balances[d.account] = flt(balances.get(d.account)) + flt(d.debit) - flt(d.credit)

	return {account: flt(balance, 2) for account, balance in balances.items() if flt(balance, 2)}


def make_bundle_with_qty_on_order():
	"""A bundle whose item and qty are entered on the order, in a UOM that allows fractions so the whole bundle check
	is what stops them"""
	from erpnext.stock.doctype.item.test_item import make_item

	bundle_item = "_Test Bundle Qty On Order"
	make_item(bundle_item, {"is_stock_item": 0, "stock_uom": "_Test UOM 1"})
	if not frappe.db.exists("Product Bundle", {"new_item_code": bundle_item}):
		frappe.get_doc({
			"doctype": "Product Bundle",
			"new_item_code": bundle_item,
			"items": [{"type": "Item Group", "item_group": "_Test Item Group", "qty": 0}],
		}).insert()

	return bundle_item


def make_split_bundle_delivery(fixed_qty=False):
	"""A draft delivery of 2 bundles of 2 _Test Item each, split into 3 from _Test Warehouse 1 and 1 from _Test Warehouse,
	as a Pick List splits a component picked from 2 warehouses. The qty per bundle is entered on the order, or with
	fixed_qty, set by the Product Bundle"""
	from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
	from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
	from erpnext.stock.doctype.item.test_item import make_item

	if fixed_qty:
		bundle_item = make_item("_Test Bundle Fixed Qty", {"is_stock_item": 0}).name
		make_product_bundle(bundle_item, ["_Test Item"], qty=2)
	else:
		bundle_item = make_bundle_with_qty_on_order()

	make_stock_entry(item_code="_Test Item", target="_Test Warehouse 1 - _TC", qty=3, basic_rate=100)
	make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=1, basic_rate=100)

	so = make_sales_order(item_code=bundle_item, qty=2, do_not_submit=True)
	if not fixed_qty:
		so.bundled_items[0].update({"item_code": "_Test Item", "qty": 4})
	so.submit()

	dn = make_delivery_note(so.name)
	dn.insert()
	row = dn.bundled_items[0]
	row.update({"qty": 3, "warehouse": "_Test Warehouse 1 - _TC"})
	dn.append("bundled_items", row.as_dict(no_default_fields=True)).update({"qty": 1, "warehouse": "_Test Warehouse - _TC"})
	dn.save()
	return dn


def make_depreciation_invoice(source, make_invoice, depreciation_type, depreciation_percentage):
	invoice = make_invoice(source.name)
	invoice.depreciation_type = depreciation_type
	if depreciation_type == "After Depreciation Amount":
		invoice.bill_to = "_Test Customer 1"

	invoice.items[0].depreciation_percentage = depreciation_percentage
	invoice.insert()
	invoice.submit()


def create_delivery_note(**args):
	dn = frappe.new_doc("Delivery Note")
	args = frappe._dict(args)
	dn.posting_date = args.posting_date or nowdate()
	dn.posting_time = args.posting_time or nowtime()
	dn.set_posting_time = 1

	dn.company = args.company or "_Test Company"
	dn.customer = args.customer or "_Test Customer"
	dn.currency = args.currency or "INR"
	dn.is_return = args.is_return
	dn.return_against = args.return_against

	dn.append("items", {
		"item_code": args.item or args.item_code or "_Test Item",
		"warehouse": args.warehouse or "_Test Warehouse - _TC",
		"qty": args.qty or 1,
		"rate": args.rate if args.get("rate") is not None else 100,
		"conversion_factor": 1.0,
		"expense_account": args.expense_account or "Cost of Goods Sold - _TC",
		"cost_center": args.cost_center or "_Test Cost Center - _TC",
		"serial_no": args.serial_no,
		"target_warehouse": args.target_warehouse,
		"allow_zero_valuation_rate": cint(args.allow_zero_valuation),
	})

	if args.return_against:
		set_return_against_row_references(dn)

	if not args.do_not_save:
		dn.insert()
		if not args.do_not_submit:
			dn.submit()
	return dn


test_dependencies = ["Product Bundle"]
