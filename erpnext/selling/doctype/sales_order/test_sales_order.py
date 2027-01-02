# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt
import json
from unittest.mock import MagicMock

import frappe
import frappe.permissions
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, add_to_date, flt, getdate, now_datetime, nowdate

from erpnext.controllers.stock_controller import WarehouseRequired
from erpnext.controllers.transaction_controller import update_child_items
from erpnext.manufacturing.doctype.work_order.work_order import create_work_orders
from erpnext.projects.doctype.task.test_task import make_service_template
from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
from erpnext.selling.doctype.sales_order.sales_order import (
	close_or_unclose_sales_orders,
	create_pick_list,
	get_events,
	get_supplier,
	make_appointment,
	make_delivery_note,
	make_delivery_note_from_packing_slips,
	make_material_request,
	make_packing_slip,
	make_proforma_invoice,
	make_project,
	make_purchase_invoice,
	make_purchase_order,
	make_raw_material_request,
	make_sales_invoice,
	update_status,
	update_status_for_form,
)
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.utils import assert_raises_and_rollback, get_user_without_roles


class TestSalesOrder(FrappeTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")

	def test_make_material_request(self):
		so = make_sales_order(do_not_submit=True)

		self.assertRaises(frappe.ValidationError, make_material_request, so.name)

		so.submit()
		mr = make_material_request(so.name)

		# Material Request has no default type, the user picks one
		self.assertFalse(mr.material_request_type)
		self.assertEqual(len(mr.get("items")), len(so.get("items")))

	def test_make_delivery_note(self):
		so = make_sales_order(do_not_submit=True)

		self.assertRaises(frappe.ValidationError, make_delivery_note, so.name)

		so.submit()
		dn = make_delivery_note(so.name)

		self.assertEqual(dn.doctype, "Delivery Note")
		self.assertEqual(len(dn.get("items")), len(so.get("items")))

	def test_make_sales_invoice(self):
		so = make_sales_order(do_not_submit=True)

		self.assertRaises(frappe.ValidationError, make_sales_invoice, so.name)

		so.submit()
		si = make_sales_invoice(so.name)

		self.assertEqual(len(si.get("items")), len(so.get("items")))
		self.assertEqual(len(si.get("items")), 1)

		si.insert()
		si.submit()

		si1 = make_sales_invoice(so.name)
		self.assertEqual(len(si1.get("items")), 0)

	def test_so_billed_amount_against_return_entry(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
		so = make_sales_order(do_not_submit=True)
		so.submit()

		si = make_sales_invoice(so.name)
		si.insert()
		si.submit()

		si1 = make_sales_return(si.name)
		# only a return that reopens the order takes the billed qty back
		si1.reopen_order = 1
		si1.submit()
		so.load_from_db()
		self.assertEqual(so.per_billed, 0)

	def test_make_sales_invoice_with_terms(self):
		# Tax Rules left by other tests would add taxes, so the terms would split a larger total
		frappe.db.delete("Tax Rule")
		so = make_sales_order(do_not_submit=True)

		self.assertRaises(frappe.ValidationError, make_sales_invoice, so.name)

		so.update({"payment_terms_template": "_Test Payment Term Template"})

		so.save()
		so.submit()
		si = make_sales_invoice(so.name)

		self.assertEqual(len(si.get("items")), len(so.get("items")))
		self.assertEqual(len(si.get("items")), 1)

		si.insert()

		self.assertEqual(si.payment_schedule[0].payment_amount, 500.0)
		self.assertEqual(getdate(si.payment_schedule[0].due_date), getdate(so.transaction_date))
		self.assertEqual(si.payment_schedule[1].payment_amount, 500.0)
		self.assertEqual(getdate(si.payment_schedule[1].due_date), getdate(add_days(so.transaction_date, 30)))

		si.submit()

		si1 = make_sales_invoice(so.name)
		self.assertEqual(len(si1.get("items")), 0)

	def test_update_qty(self):
		so = make_sales_order()

		create_dn_against_so(so.name, 6)

		so.load_from_db()
		self.assertEqual(so.get("items")[0].delivered_qty, 6)

		# Check delivered_qty after make_sales_invoice without update_stock checked
		si1 = make_sales_invoice(so.name)
		si1.get("items")[0].qty = 6
		si1.insert()
		si1.submit()

		so.load_from_db()
		self.assertEqual(so.get("items")[0].delivered_qty, 6)

		# Check delivered_qty after make_sales_invoice with update_stock checked
		si2 = make_sales_invoice(so.name)
		si2.set("update_stock", 1)
		si2.get("items")[0].qty = 3
		si2.insert()
		si2.submit()

		so.load_from_db()
		self.assertEqual(so.get("items")[0].delivered_qty, 9)

	def test_return_against_sales_order(self):
		so = make_sales_order()

		dn = create_dn_against_so(so.name, 6)

		so.load_from_db()
		self.assertEqual(so.get("items")[0].delivered_qty, 6)

		# Check delivered_qty after make_sales_invoice with update_stock checked
		si2 = make_sales_invoice(so.name)
		si2.set("update_stock", 1)
		si2.get("items")[0].qty = 3
		si2.insert()
		si2.submit()

		so.load_from_db()

		self.assertEqual(so.get("items")[0].delivered_qty, 9)

		# Make return deliver note, sales invoice and check quantity
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
		from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note

		# only returns that reopen the order take the delivered qty back
		dn1 = create_delivery_note(is_return=1, return_against=dn.name, qty=-3, do_not_submit=True)
		dn1.reopen_order = 1
		dn1.items[0].sales_order = so.name
		dn1.items[0].sales_order_item = so.items[0].name
		dn1.submit()

		si1 = create_sales_invoice(is_return=1, return_against=si2.name, qty=-1, update_stock=1, do_not_submit=True)
		si1.reopen_order = 1
		si1.items[0].sales_order = so.name
		si1.items[0].sales_order_item = so.items[0].name
		si1.submit()

		so.load_from_db()
		self.assertEqual(so.get("items")[0].delivered_qty, 5)

	def test_reserved_qty_for_partial_delivery(self):
		make_stock_entry(target="_Test Warehouse - _TC", qty=10, rate=100)
		existing_reserved_qty = get_reserved_qty()

		so = make_sales_order()
		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 10)

		dn = create_dn_against_so(so.name)
		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 5)

		# close so
		so.load_from_db()
		so.update_status("Closed")
		self.assertEqual(get_reserved_qty(), existing_reserved_qty)

		# unclose so
		so.load_from_db()
		so.update_status("Re-Opened")
		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 5)

		dn.cancel()
		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 10)

		# cancel
		so.load_from_db()
		so.cancel()
		self.assertEqual(get_reserved_qty(), existing_reserved_qty)

	def test_reserved_qty_for_over_delivery(self):
		make_stock_entry(target="_Test Warehouse - _TC", qty=10, rate=100)
		# set over-delivery allowance
		frappe.db.set_value("Item", "_Test Item", "over_delivery_receipt_allowance", 50)

		existing_reserved_qty = get_reserved_qty()

		so = make_sales_order()
		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 10)

		dn = create_dn_against_so(so.name, 15)
		self.assertEqual(get_reserved_qty(), existing_reserved_qty)

		dn.cancel()
		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 10)

	@change_settings("Stock Settings", {"under_delivery_allowance": 10})
	def test_reserved_qty_for_delivery_within_under_delivery_allowance(self):
		item_2 = "_Test Item Home Desktop 100"
		existing_reserved_qty = get_reserved_qty()
		existing_reserved_qty_item_2 = get_reserved_qty(item_2)

		so = make_sales_order(item_list=[
			{"item_code": "_Test Item", "qty": 10, "rate": 100, "warehouse": "_Test Warehouse - _TC"},
			{"item_code": item_2, "qty": 10, "rate": 100, "warehouse": "_Test Warehouse - _TC"},
		])

		self.make_delivery_note_for_row(so, so.items[0], 9)
		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 1)

		# Delivering the second row completes the order within the allowance, releasing the first row too
		dn = self.make_delivery_note_for_row(so, so.items[1], 10)
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "delivery_status"), "Delivered")
		self.assertEqual(get_reserved_qty(), existing_reserved_qty)
		self.assertEqual(get_reserved_qty(item_2), existing_reserved_qty_item_2)

		dn.cancel()
		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 1)
		self.assertEqual(get_reserved_qty(item_2), existing_reserved_qty_item_2 + 10)

	def make_delivery_note_for_row(self, so, so_row, qty):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)

		dn = make_delivery_note(so.name)
		dn.items = [d for d in dn.items if d.sales_order_item == so_row.name]
		dn.items[0].qty = qty
		dn.insert()
		dn.submit()
		return dn

	def test_reserved_qty_for_over_delivery_via_sales_invoice(self):
		make_stock_entry(target="_Test Warehouse - _TC", qty=10, rate=100)

		# set over-delivery allowance
		frappe.db.set_value("Item", "_Test Item", "over_delivery_receipt_allowance", 50)
		frappe.db.set_value("Item", "_Test Item", "over_billing_allowance", 20)

		existing_reserved_qty = get_reserved_qty()

		so = make_sales_order()
		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 10)

		si = make_sales_invoice(so.name)
		si.update_stock = 1
		si.get("items")[0].qty = 12
		si.insert()
		si.submit()

		self.assertEqual(get_reserved_qty(), existing_reserved_qty)

		so.load_from_db()
		self.assertEqual(so.get("items")[0].delivered_qty, 12)
		self.assertEqual(so.per_delivered, 100)

		si.cancel()
		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 10)

		so.load_from_db()
		self.assertEqual(so.get("items")[0].delivered_qty, 0)
		self.assertEqual(so.per_delivered, 0)

	def test_reserved_qty_for_partial_delivery_with_packing_list(self):
		make_stock_entry(target="_Test Warehouse - _TC", qty=10, rate=100)
		make_stock_entry(item="_Test Item Home Desktop 100", target="_Test Warehouse - _TC", qty=10, rate=100)

		existing_reserved_qty_item1 = get_reserved_qty("_Test Item")
		existing_reserved_qty_item2 = get_reserved_qty("_Test Item Home Desktop 100")

		so = make_sales_order(item_code="_Test Product Bundle Item")

		self.assertEqual(get_reserved_qty("_Test Item"), existing_reserved_qty_item1 + 50)
		self.assertEqual(get_reserved_qty("_Test Item Home Desktop 100"),
			existing_reserved_qty_item2 + 20)

		dn = make_delivery_note(so.name)
		dn.items[0].qty = 5
		dn.insert()
		self.assertEqual([d.qty for d in dn.bundled_items], [25, 10])
		dn.submit()

		self.assertEqual(get_reserved_qty("_Test Item"), existing_reserved_qty_item1 + 25)
		self.assertEqual(get_reserved_qty("_Test Item Home Desktop 100"),
			existing_reserved_qty_item2 + 10)

		# close so
		so.load_from_db()
		so.update_status("Closed")

		self.assertEqual(get_reserved_qty("_Test Item"), existing_reserved_qty_item1)
		self.assertEqual(get_reserved_qty("_Test Item Home Desktop 100"), existing_reserved_qty_item2)

		# unclose so
		so.load_from_db()
		so.update_status("Draft")

		self.assertEqual(get_reserved_qty("_Test Item"), existing_reserved_qty_item1 + 25)
		self.assertEqual(get_reserved_qty("_Test Item Home Desktop 100"),
			existing_reserved_qty_item2 + 10)

		dn.cancel()
		self.assertEqual(get_reserved_qty("_Test Item"), existing_reserved_qty_item1 + 50)
		self.assertEqual(get_reserved_qty("_Test Item Home Desktop 100"),
			existing_reserved_qty_item2 + 20)

		so.load_from_db()
		so.cancel()
		self.assertEqual(get_reserved_qty("_Test Item"), existing_reserved_qty_item1)
		self.assertEqual(get_reserved_qty("_Test Item Home Desktop 100"), existing_reserved_qty_item2)

	def test_sales_order_on_hold(self):
		so = make_sales_order(item_code="_Test Product Bundle Item")
		so.db_set("Status", "On Hold")
		si = make_sales_invoice(so.name)
		self.assertRaises(frappe.ValidationError, create_dn_against_so, so.name)
		self.assertRaises(frappe.ValidationError, si.submit)

	def test_reserved_qty_for_over_delivery_with_packing_list(self):
		make_stock_entry(target="_Test Warehouse - _TC", qty=10, rate=100)
		make_stock_entry(item="_Test Item Home Desktop 100", target="_Test Warehouse - _TC", qty=10, rate=100)

		# set over-delivery allowance
		frappe.db.set_value("Item", "_Test Product Bundle Item", "over_delivery_receipt_allowance", 50)

		existing_reserved_qty_item1 = get_reserved_qty("_Test Item")
		existing_reserved_qty_item2 = get_reserved_qty("_Test Item Home Desktop 100")

		so = make_sales_order(item_code="_Test Product Bundle Item")

		self.assertEqual(get_reserved_qty("_Test Item"), existing_reserved_qty_item1 + 50)
		self.assertEqual(get_reserved_qty("_Test Item Home Desktop 100"),
			existing_reserved_qty_item2 + 20)

		dn = create_dn_against_so(so.name, 15)

		self.assertEqual(get_reserved_qty("_Test Item"), existing_reserved_qty_item1)
		self.assertEqual(get_reserved_qty("_Test Item Home Desktop 100"),
			existing_reserved_qty_item2)

		dn.cancel()
		self.assertEqual(get_reserved_qty("_Test Item"), existing_reserved_qty_item1 + 50)
		self.assertEqual(get_reserved_qty("_Test Item Home Desktop 100"),
			existing_reserved_qty_item2 + 20)

	def test_add_new_item_in_update_child_qty_rate(self):
		so = make_sales_order(item_code="_Test Item", qty=4)
		create_dn_against_so(so.name, 4)
		make_sales_invoice(so.name)

		first_item_of_so = so.get("items")[0]
		trans_item = json.dumps([
			{"item_code": first_item_of_so.item_code, "rate": first_item_of_so.rate,
				"qty": first_item_of_so.qty, "docname": first_item_of_so.name},
			{"item_code": "_Test Item 2", "rate": 200, "qty": 7},
		])
		update_child_items("Sales Order", so.name, trans_item)

		so.reload()
		self.assertEqual(so.get("items")[-1].item_code, "_Test Item 2")
		self.assertEqual(so.get("items")[-1].rate, 200)
		self.assertEqual(so.get("items")[-1].qty, 7)
		self.assertEqual(so.get("items")[-1].amount, 1400)
		self.assertEqual(so.status, "To Deliver and Bill")

	def test_remove_item_in_update_child_qty_rate(self):
		so = make_sales_order(**{
			"item_list": [{
				"item_code": "_Test Item",
				"qty": 5,
				"rate": 1000,
			}],
		})
		create_dn_against_so(so.name, 2)
		make_sales_invoice(so.name)

		# add an item so as to try removing items
		trans_item = json.dumps([
			{"item_code": "_Test Item", "qty": 5, "rate": 1000, "docname": so.get("items")[0].name},
			{"item_code": "_Test Item 2", "qty": 2, "rate": 500},
		])
		update_child_items("Sales Order", so.name, trans_item)
		so.reload()
		self.assertEqual(len(so.get("items")), 2)

		# check if delivered items can be removed
		trans_item = json.dumps([{
			"item_code": "_Test Item 2",
			"qty": 2,
			"rate": 500,
			"docname": so.get("items")[1].name,
		}])
		self.assertRaises(frappe.ValidationError, update_child_items, "Sales Order", so.name, trans_item)

		# remove last added item
		trans_item = json.dumps([{
			"item_code": "_Test Item",
			"qty": 5,
			"rate": 1000,
			"docname": so.get("items")[0].name,
		}])
		update_child_items("Sales Order", so.name, trans_item)

		so.reload()
		self.assertEqual(len(so.get("items")), 1)
		self.assertEqual(so.status, "To Deliver and Bill")

	def test_remove_item_in_update_child_qty_rate_releases_reserved_qty(self):
		make_item("_Product Bundle Item", {"is_stock_item": 0, "item_defaults": [{
			"company": "_Test Company",
			"default_warehouse": "_Test Warehouse - _TC",
		}]})
		make_item("_Packed Item", {"is_stock_item": 1})
		make_product_bundle("_Product Bundle Item", ["_Packed Item"], 2)
		reserved_before = (get_reserved_qty("_Test Item 2"), get_reserved_qty("_Packed Item"))

		so = make_sales_order(item_code="_Test Item", qty=1)
		kept_row = {"item_code": "_Test Item", "qty": 1, "rate": so.items[0].rate, "docname": so.items[0].name}
		update_child_items("Sales Order", so.name, json.dumps([
			kept_row,
			{"item_code": "_Test Item 2", "qty": 3, "rate": 100},
			{"item_code": "_Product Bundle Item", "qty": 2, "rate": 200},
		]))
		self.assertEqual((get_reserved_qty("_Test Item 2"), get_reserved_qty("_Packed Item")),
			(reserved_before[0] + 3, reserved_before[1] + 4))

		# Removing the rows releases what they reserved, bundle components included
		update_child_items("Sales Order", so.name, json.dumps([kept_row]))
		self.assertEqual((get_reserved_qty("_Test Item 2"), get_reserved_qty("_Packed Item")), reserved_before)

	def test_update_child_qty_rate(self):
		so = make_sales_order(item_code="_Test Item", qty=4)
		create_dn_against_so(so.name, 4)
		make_sales_invoice(so.name)

		existing_reserved_qty = get_reserved_qty()

		trans_item = json.dumps([{"item_code": "_Test Item", "rate": 200, "qty": 7, "docname": so.items[0].name}])
		update_child_items("Sales Order", so.name, trans_item)

		so.reload()
		self.assertEqual(so.get("items")[0].rate, 200)
		self.assertEqual(so.get("items")[0].qty, 7)
		self.assertEqual(so.get("items")[0].amount, 1400)
		self.assertEqual(so.status, "To Deliver and Bill")

		self.assertEqual(get_reserved_qty(), existing_reserved_qty + 3)

		trans_item = json.dumps([{"item_code": "_Test Item", "rate": 200, "qty": 2, "docname": so.items[0].name}])
		self.assertRaises(frappe.ValidationError, update_child_items, "Sales Order", so.name, trans_item)

	@change_settings("Selling Settings", {"restrict_price_list_rate": 0})
	def test_update_child_rate_sets_discount_or_margin(self):
		so = make_sales_order(item_list=[{"item_code": "_Test Item", "qty": 2, "price_list_rate": 100, "rate": 100}])
		row = so.items[0]

		def update_rate(rate, qty=2):
			update_child_items("Sales Order", so.name, json.dumps([
				{"item_code": "_Test Item", "rate": rate, "qty": qty, "docname": row.name},
			]))
			so.reload()
			return so.items[0]

		# Below the price list rate is a discount
		item = update_rate(80)
		self.assertEqual((item.rate, item.discount_percentage, item.discount_amount, item.amount), (80, 20, 20, 160))

		# Above it is a margin
		item = update_rate(120)
		self.assertEqual((item.rate, item.discount_percentage, item.margin_type, item.margin_rate_or_amount),
			(120, 0, "Amount", 20))

		self.assertRaises(frappe.ValidationError, update_rate, 120, qty=-1)

		# The amount can't go below what's billed
		si = make_sales_invoice(so.name)
		si.insert()
		si.submit()
		self.assertRaises(frappe.ValidationError, update_rate, 50)

		# Nor the rate change at all when the rate must stay the same
		with change_settings("Selling Settings", {"maintain_same_sales_rate": 1}):
			self.assertRaises(frappe.ValidationError, update_rate, 130)

		with self.assertRaisesRegex(frappe.ValidationError, "Not allowed to update"):
			update_child_items("Delivery Note", so.name, "[]")

	def test_update_child_qty_with_purchase_order(self):
		so = make_sales_order(item_code="_Test Item", qty=10, rate=100)
		row = so.items[0]

		frappe.flags.args = frappe._dict({"default_supplier": "_Test Supplier"})
		self.addCleanup(setattr, frappe.flags, "args", None)
		po = make_purchase_order(so.name)
		po.items[0].qty = 12
		po.insert()
		po.submit()
		so.reload()
		self.assertEqual(so.items[0].ordered_qty, 12)

		# The qty can stay below the Purchase Order qty
		update_child_items("Sales Order", so.name, json.dumps([
			{"item_code": row.item_code, "qty": 11, "rate": 100, "docname": row.name},
		]))
		so.reload()
		self.assertEqual(so.items[0].qty, 11)

		# But the row can't be removed
		self.assertRaises(frappe.ValidationError, update_child_items, "Sales Order", so.name, json.dumps([
			{"item_code": "_Test Item 2", "qty": 1, "rate": 100},
		]))

	def test_update_child_qty_rate_perm(self):
		so = make_sales_order(item_code="_Test Item", qty=4)

		user = "test@example.com"
		test_user = frappe.get_doc("User", user)
		# a role that can read but not edit Sales Orders
		test_user.remove_roles("Sales User", "Sales Manager", "Accounts User", "Cashier")
		test_user.add_roles("Stock User")
		frappe.set_user(user)

		# update qty
		trans_item = json.dumps([{"item_code": "_Test Item", "rate": 200, "qty": 7, "docname": so.items[0].name}])
		self.assertRaises(frappe.PermissionError, update_child_items, "Sales Order", so.name, trans_item)

		# add new item
		trans_item = json.dumps([{"item_code": "_Test Item", "rate": 100, "qty": 2}])
		self.assertRaises(frappe.PermissionError, update_child_items, "Sales Order", so.name, trans_item)
		frappe.set_user("Administrator")

	def test_update_child_qty_rate_with_workflow(self):
		from frappe.model.workflow import apply_workflow

		frappe.set_user("Administrator")
		workflow = make_sales_order_workflow()
		so = make_sales_order(item_code="_Test Item", qty=1, rate=150, do_not_submit=1)
		apply_workflow(so, "Approve")

		frappe.set_user("Administrator")
		user = "test@example.com"
		test_user = frappe.get_doc("User", user)
		test_user.add_roles("Sales User", "Test Junior Approver")
		frappe.set_user(user)

		# user shouldn't be able to edit since grand_total will become > 200 if qty is doubled
		trans_item = json.dumps([{"item_code": "_Test Item", "rate": 150, "qty": 2, "docname": so.items[0].name}])
		self.assertRaises(frappe.ValidationError, update_child_items, "Sales Order", so.name, trans_item)

		frappe.set_user("Administrator")
		user2 = "test2@example.com"
		test_user2 = frappe.get_doc("User", user2)
		test_user2.add_roles("Sales User", "Test Approver")
		frappe.set_user(user2)

		# Test Approver is allowed to edit with grand_total > 200
		update_child_items("Sales Order", so.name, trans_item)
		so.reload()
		self.assertEqual(so.items[0].qty, 2)

		frappe.set_user("Administrator")
		test_user.remove_roles("Sales User", "Test Junior Approver", "Test Approver")
		test_user2.remove_roles("Sales User", "Test Junior Approver", "Test Approver")
		workflow.is_active = 0
		workflow.save()

	def test_update_child_qty_rate_product_bundle(self):
		# test Update Items with product bundle
		make_item("_Product Bundle Item", {"is_stock_item": 0, "item_defaults": [{
			"company": "_Test Company",
			"default_warehouse": "_Test Warehouse - _TC",
		}]})

		make_item("_Packed Item", {"is_stock_item": 1})
		make_product_bundle("_Product Bundle Item", ["_Packed Item"], 2)

		so = make_sales_order(item_code="_Test Item", warehouse=None)

		added_item = json.dumps([{"item_code": "_Product Bundle Item", "rate": 200, "qty": 2}])
		update_child_items("Sales Order", so.name, added_item)

		so.reload()
		self.assertEqual(so.bundled_items[0].qty, 4)

	def test_update_items_keeps_entered_qty_per_bundle(self):
		from erpnext.stock.doctype.delivery_note.test_delivery_note import make_bundle_with_qty_on_order

		bundle_item = make_bundle_with_qty_on_order()
		so = make_sales_order(item_code=bundle_item, qty=2, do_not_submit=True)
		so.bundled_items[0].update({"item_code": "_Test Item", "qty": 4})
		so.submit()

		# 2 per bundle
		update_child_items("Sales Order", so.name, json.dumps([
			{"docname": so.items[0].name, "item_code": bundle_item, "qty": 3, "rate": so.items[0].rate},
		]))
		so.reload()
		self.assertEqual(so.bundled_items[0].qty, 6)

	def test_warehouse_user(self):
		frappe.permissions.add_user_permission("Warehouse", "_Test Warehouse 1 - _TC", "test@example.com")
		frappe.permissions.add_user_permission("Warehouse", "_Test Warehouse 2 - _TC1", "test2@example.com")
		frappe.permissions.add_user_permission("Company", "_Test Company 1", "test2@example.com")

		test_user = frappe.get_doc("User", "test@example.com")
		test_user.add_roles("Sales User", "Stock User")
		test_user.remove_roles("Sales Manager")

		test_user_2 = frappe.get_doc("User", "test2@example.com")
		test_user_2.add_roles("Sales User", "Stock User")
		test_user_2.remove_roles("Sales Manager")

		frappe.set_user("test@example.com")

		so = make_sales_order(company="_Test Company 1",
			warehouse="_Test Warehouse 2 - _TC1", do_not_save=True)
		so.conversion_rate = 0.02
		so.plc_conversion_rate = 0.02
		self.assertRaises(frappe.PermissionError, so.insert)

		frappe.set_user("test2@example.com")
		so.insert()

		frappe.set_user("Administrator")
		frappe.permissions.remove_user_permission("Warehouse", "_Test Warehouse 1 - _TC", "test@example.com")
		frappe.permissions.remove_user_permission("Warehouse", "_Test Warehouse 2 - _TC1", "test2@example.com")
		frappe.permissions.remove_user_permission("Company", "_Test Company 1", "test2@example.com")

	def test_block_delivery_note_against_cancelled_sales_order(self):
		so = make_sales_order()

		dn = make_delivery_note(so.name)
		dn.insert()

		so.cancel()

		self.assertRaises(frappe.CancelledLinkError, dn.submit)

	def test_service_type_product_bundle(self):
		make_item("_Test Service Product Bundle", {"is_stock_item": 0})
		make_item("_Test Service Product Bundle Item 1", {"is_stock_item": 0})
		make_item("_Test Service Product Bundle Item 2", {"is_stock_item": 0})

		make_product_bundle("_Test Service Product Bundle",
			["_Test Service Product Bundle Item 1", "_Test Service Product Bundle Item 2"])

		so = make_sales_order(item_code="_Test Service Product Bundle", warehouse=None)

		self.assertTrue("_Test Service Product Bundle Item 1" in [d.item_code for d in so.bundled_items])
		self.assertTrue("_Test Service Product Bundle Item 2" in [d.item_code for d in so.bundled_items])

	def test_mix_type_product_bundle(self):
		make_item("_Test Mix Product Bundle", {"is_stock_item": 0})
		# without make_item, which would give the stock item a default warehouse
		if not frappe.db.exists("Item", "_Test Mix Product Bundle Item 1"):
			frappe.get_doc({
				"doctype": "Item",
				"item_code": "_Test Mix Product Bundle Item 1",
				"item_name": "_Test Mix Product Bundle Item 1",
				"item_group": "Products",
				"is_stock_item": 1,
			}).insert()
		make_item("_Test Mix Product Bundle Item 2", {"is_stock_item": 0})

		make_product_bundle("_Test Mix Product Bundle",
			["_Test Mix Product Bundle Item 1", "_Test Mix Product Bundle Item 2"])

		self.assertRaises(WarehouseRequired, make_sales_order, item_code="_Test Mix Product Bundle", warehouse="")

	def test_item_group_product_bundle_without_item_selected(self):
		bundle = make_item("_Test Item Group Product Bundle", {"is_stock_item": 0})
		if not frappe.db.exists("Product Bundle", bundle.name):
			frappe.get_doc({"doctype": "Product Bundle", "new_item_code": bundle.name, "items": [
				{"type": "Item Group", "item_group": "_Test Item Group", "qty": 1},
			]}).insert()

		so = make_sales_order(item_code=bundle.name, do_not_submit=True)

		self.assertEqual(len(so.bundled_items), 1)
		self.assertEqual(so.bundled_items[0].item_group, "_Test Item Group")
		self.assertFalse(so.bundled_items[0].item_code)
		self.assertEqual(so.bundled_items[0].actual_qty, 0)

		self.assertRaisesRegex(frappe.ValidationError, "Please select Bundled Item", so.submit)
		so.reload()
		other_item = make_item("_Test Item Group Product Bundle Other Item", {"item_group": "Products"})
		so.bundled_items[0].item_code = other_item.name
		self.assertRaisesRegex(frappe.ValidationError, "does not belong to Item Group", so.save)

		so.reload()
		so.bundled_items[0].item_code = "_Test Item"
		so.submit()

	def test_item_group_listed_twice_in_product_bundle(self):
		bundle = make_item("_Test Item Group Twice Product Bundle", {"is_stock_item": 0})
		if not frappe.db.exists("Product Bundle", bundle.name):
			frappe.get_doc({"doctype": "Product Bundle", "new_item_code": bundle.name, "items": [
				{"type": "Item Group", "item_group": "_Test Item Group", "qty": 1},
				{"type": "Item Group", "item_group": "_Test Item Group", "qty": 2},
			]}).insert()

		other_item = make_item("_Test Item Group Twice Other Item", {"item_group": "_Test Item Group"}).name
		so = make_sales_order(item_code=bundle.name, qty=1, do_not_submit=True)
		so.bundled_items[0].item_code = "_Test Item"
		so.bundled_items[1].item_code = other_item
		so.save()

		# each component keeps its own qty per bundle when a saved order changes
		so.items[0].qty = 2
		so.save()
		self.assertEqual([(d.item_code, d.qty) for d in so.bundled_items], [("_Test Item", 2), (other_item, 4)])

	def test_drop_shipping(self):
		from erpnext.buying.doctype.purchase_order.purchase_order import update_status
		from erpnext.selling.doctype.sales_order.sales_order import make_purchase_order

		make_stock_entry(target="_Test Warehouse - _TC", qty=10, rate=100)
		po_item = make_item("_Test Item for Drop Shipping", {"is_stock_item": 1, "delivered_by_supplier": 1})

		dn_item = make_item("_Test Regular Item", {"is_stock_item": 1})

		so_items = [
			{
				"item_code": po_item.item_code,
				"warehouse": "",
				"qty": 2,
				"rate": 400,
				"delivered_by_supplier": 1,
				"supplier": "_Test Supplier",
			},
			{
				"item_code": dn_item.item_code,
				"warehouse": "_Test Warehouse - _TC",
				"qty": 2,
				"rate": 300,
				"conversion_factor": 1.0,
			},
		]

		if frappe.db.get_value("Item", "_Test Regular Item", "is_stock_item") == 1:
			make_stock_entry(item="_Test Regular Item", target="_Test Warehouse - _TC", qty=10, rate=100)

		# setuo existing qty from bin
		bin = frappe.get_all("Bin", filters={"item_code": po_item.item_code, "warehouse": "_Test Warehouse - _TC"},
			fields=["ordered_qty", "reserved_qty"])

		existing_ordered_qty = bin[0].ordered_qty if bin else 0.0
		existing_reserved_qty = bin[0].reserved_qty if bin else 0.0

		bin = frappe.get_all("Bin", filters={"item_code": dn_item.item_code,
			"warehouse": "_Test Warehouse - _TC"}, fields=["reserved_qty"])

		existing_reserved_qty_for_dn_item = bin[0].reserved_qty if bin else 0.0

		# create so, po and partial dn
		so = make_sales_order(item_list=so_items, do_not_submit=True)
		so.submit()

		# the purchase order takes every row to order, the user keeps the ones delivered by the supplier
		po = make_purchase_order(so.name)
		po.supplier = "_Test Supplier"
		po.items = [d for d in po.items if d.item_code == po_item.item_code]
		po.submit()

		dn = create_dn_against_so(so.name, delivered_qty=1)

		self.assertEqual(so.customer, po.customer)
		self.assertEqual(po.items[0].sales_order, so.name)
		self.assertEqual(po.items[0].item_code, po_item.item_code)
		self.assertEqual(dn.items[0].item_code, dn_item.item_code)

		# test ordered_qty and reserved_qty
		bin = frappe.get_all("Bin", filters={"item_code": po_item.item_code, "warehouse": "_Test Warehouse - _TC"},
			fields=["ordered_qty", "reserved_qty"])

		ordered_qty = bin[0].ordered_qty if bin else 0.0
		reserved_qty = bin[0].reserved_qty if bin else 0.0

		self.assertEqual(abs(flt(ordered_qty)), existing_ordered_qty)
		self.assertEqual(abs(flt(reserved_qty)), existing_reserved_qty)

		reserved_qty = frappe.db.get_value("Bin",
					{"item_code": dn_item.item_code, "warehouse": "_Test Warehouse - _TC"}, "reserved_qty")

		self.assertEqual(abs(flt(reserved_qty)), existing_reserved_qty_for_dn_item + 1)

		# test po_item length
		self.assertEqual(len(po.items), 1)

		# test per_delivered status
		update_status("Delivered", po.name)
		self.assertEqual(flt(frappe.db.get_value("Sales Order", so.name, "per_delivered"), 2), 75.00)

		# test reserved qty after complete delivery
		dn = create_dn_against_so(so.name, delivered_qty=1)
		reserved_qty = frappe.db.get_value("Bin",
			{"item_code": dn_item.item_code, "warehouse": "_Test Warehouse - _TC"}, "reserved_qty")

		self.assertEqual(abs(flt(reserved_qty)), existing_reserved_qty_for_dn_item)

		# test after closing so
		so.db_set("status", "Closed")
		so.update_reserved_qty()

		bin = frappe.get_all("Bin", filters={"item_code": po_item.item_code, "warehouse": "_Test Warehouse - _TC"},
			fields=["ordered_qty", "reserved_qty"])

		ordered_qty = bin[0].ordered_qty if bin else 0.0
		reserved_qty = bin[0].reserved_qty if bin else 0.0

		self.assertEqual(abs(flt(ordered_qty)), existing_ordered_qty)
		self.assertEqual(abs(flt(reserved_qty)), existing_reserved_qty)

		reserved_qty = frappe.db.get_value("Bin",
			{"item_code": dn_item.item_code, "warehouse": "_Test Warehouse - _TC"}, "reserved_qty")

		self.assertEqual(abs(flt(reserved_qty)), existing_reserved_qty_for_dn_item)

	def test_reserved_qty_for_closing_so(self):
		bin = frappe.get_all("Bin", filters={"item_code": "_Test Item", "warehouse": "_Test Warehouse - _TC"},
			fields=["reserved_qty"])

		existing_reserved_qty = bin[0].reserved_qty if bin else 0.0

		so = make_sales_order(item_code="_Test Item", qty=1)

		self.assertEqual(get_reserved_qty(item_code="_Test Item", warehouse="_Test Warehouse - _TC"), existing_reserved_qty + 1)

		so.update_status("Closed")

		self.assertEqual(get_reserved_qty(item_code="_Test Item", warehouse="_Test Warehouse - _TC"), existing_reserved_qty)

	@change_settings("Selling Settings", {"restrict_price_list_rate": 1})
	def test_create_so_with_margin(self):
		so = make_sales_order(item_code="_Test Item", qty=1, do_not_submit=True)

		# The price list rate comes from the item's price, converted to the order's currency
		if not frappe.db.exists("Item Price", {"item_code": "_Test Item", "price_list": so.selling_price_list}):
			set_test_item_price(self, "_Test Item", so.selling_price_list, 100)
		so.items[0].margin_type = "Percentage"
		so.items[0].margin_rate_or_amount = 25
		so.save()

		new_so = frappe.copy_doc(so)
		new_so.save(ignore_permissions=True)

		price_list_rate = new_so.get("items")[0].price_list_rate
		self.assertTrue(price_list_rate)
		self.assertEqual(new_so.get("items")[0].rate, flt((price_list_rate * 25) / 100 + price_list_rate))
		new_so.items[0].margin_rate_or_amount = 25
		new_so.payment_schedule = []
		new_so.save()
		new_so.submit()

		self.assertEqual(new_so.get("items")[0].rate, flt((price_list_rate * 25) / 100 + price_list_rate))

	def test_terms_auto_added(self):
		so = make_sales_order(do_not_save=1)

		self.assertFalse(so.get("payment_schedule"))

		so.insert()

		self.assertTrue(so.get("payment_schedule"))

	def test_terms_not_copied(self):
		so = make_sales_order()
		self.assertTrue(so.get("payment_schedule"))

		# without a template, the invoice gets a single due row of its own instead of the order's terms
		si = make_sales_invoice(so.name)
		self.assertFalse(si.payment_terms_template)
		self.assertEqual(len(si.payment_schedule), 1)
		self.assertFalse(si.payment_schedule[0].payment_term)

	def test_terms_copied(self):
		so = make_sales_order(do_not_copy=1, do_not_save=1)
		so.payment_terms_template = "_Test Payment Term Template"
		so.insert()
		so.submit()
		self.assertTrue(so.get("payment_schedule"))

		si = make_sales_invoice(so.name)
		si.insert()
		self.assertTrue(si.get("payment_schedule"))

	def test_make_work_order(self):
		# Make a new Sales Order
		so = make_sales_order(**{
			"item_list": [{
				"item_code": "_Test FG Item",
				"qty": 10,
				"rate": 100,
			},
			{
				"item_code": "_Test FG Item",
				"qty": 20,
				"rate": 200,
			}],
		})

		# Raise Work Orders
		work_order_items = so.get_work_order_items()
		so_item_name = {item.get("sales_order_item"): item.get("pending_qty") for item in work_order_items}
		create_work_orders(json.dumps(work_order_items, default=str), so.company)

		# Check if Work Orders were raised
		for item in so_item_name:
			wo_qty = frappe.db.sql("select sum(qty) from `tabWork Order` where sales_order=%s and sales_order_item=%s", (so.name, item))
			self.assertEqual(wo_qty[0][0], so_item_name.get(item))

	@change_settings("Stock Settings", {"automatically_set_serial_nos_based_on_fifo": 1})
	def test_serial_nos_produced_for_the_order_are_reserved(self):
		from erpnext.manufacturing.doctype.production_plan.test_production_plan import make_bom
		from erpnext.manufacturing.doctype.work_order.test_work_order import make_wo_order_test_record
		from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry as make_production_stock_entry
		from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note

		item_code = make_item("_Test SO Produced Serial Item", {
			"is_stock_item": 1, "has_serial_no": 1, "serial_no_series": "SOPS-.####", "valuation_rate": 500,
		}).name
		for raw_material in ("_Test Item A", "_Test Item B"):
			make_item(raw_material, {"is_stock_item": 1, "valuation_rate": 100})
		if not frappe.db.exists("BOM", {"item": item_code, "is_active": 1}):
			make_bom(item=item_code, rate=1000, raw_materials=["_Test Item A", "_Test Item B"])

		# older stock that isn't the order's
		make_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=1, posting_date=add_days(nowdate(), -3))

		so = make_sales_order(item_code=item_code, qty=1, rate=1000)
		work_order = make_wo_order_test_record(item=item_code, qty=1, skip_transfer=1, do_not_save=True)
		work_order.fg_warehouse = "_Test Warehouse - _TC"
		work_order.sales_order = so.name
		work_order.submit()
		se = frappe.get_doc(make_production_stock_entry(work_order.name, "Manufacture", 1))
		se.submit()

		produced_serial_no = [d for d in se.items if d.item_code == item_code][0].serial_no
		self.assertEqual(
			frappe.db.get_value("Serial No", produced_serial_no, ["is_reserved", "reserved_customer", "sales_order"]),
			(1, so.customer, so.name))

		# the order's Delivery Note takes it, and another customer's doesn't
		dn = make_delivery_note(so.name)
		dn.save()
		self.assertEqual(dn.items[0].serial_no, produced_serial_no)

		other_dn = create_delivery_note(item_code=item_code, qty=1, customer="_Test Customer 1",
			serial_no=produced_serial_no, do_not_submit=True)
		assert_raises_and_rollback(self, frappe.ValidationError, other_dn.submit)

		# the reserved one is moved like any other
		transfer = make_stock_entry(item_code=item_code, source="_Test Warehouse - _TC", target="_Test Warehouse 1 - _TC",
			qty=1, serial_no=produced_serial_no)
		self.assertEqual(frappe.db.get_value("Serial No", produced_serial_no, ["warehouse", "sales_order"]),
			("_Test Warehouse 1 - _TC", so.name))
		transfer.cancel()

		se.reload()
		se.cancel()
		self.assertFalse(frappe.db.exists("Serial No", {"sales_order": so.name}))

	@change_settings("Accounts Settings", {"unlink_advance_payment_on_cancelation_of_order": 0})
	def test_advance_payment_entry_unlink_against_sales_order(self):
		from erpnext.accounts.doctype.payment_entry.test_payment_entry import get_payment_entry

		so = make_sales_order()

		pe = get_payment_entry("Sales Order", so.name, bank_account="_Test Bank - _TC")
		pe.reference_no = "1"
		pe.reference_date = nowdate()
		pe.paid_from_account_currency = so.currency
		pe.paid_to_account_currency = so.currency
		pe.source_exchange_rate = 1
		pe.target_exchange_rate = 1
		pe.paid_amount = so.grand_total
		pe.save(ignore_permissions=True)
		pe.submit()

		so_doc = frappe.get_doc("Sales Order", so.name)

		self.assertRaises(frappe.LinkExistsError, so_doc.cancel)

	def test_request_for_raw_materials(self):
		item = make_item("_Test Finished Item", {"is_stock_item": 1,
			"maintain_stock": 1,
			"valuation_rate": 500,
			"item_defaults": [
				{
					"default_warehouse": "_Test Warehouse - _TC",
					"company": "_Test Company",
				}],
			})
		make_item("_Test Raw Item A", {"maintain_stock": 1,
					"valuation_rate": 100,
					"item_defaults": [
						{
							"default_warehouse": "_Test Warehouse - _TC",
							"company": "_Test Company",
						}],
					})
		make_item("_Test Raw Item B", {"maintain_stock": 1,
					"valuation_rate": 200,
					"item_defaults": [
						{
							"default_warehouse": "_Test Warehouse - _TC",
							"company": "_Test Company",
						}],
					})
		from erpnext.manufacturing.doctype.production_plan.test_production_plan import make_bom
		make_bom(item=item.item_code, rate=1000,
			raw_materials=["_Test Raw Item A", "_Test Raw Item B"])

		so = make_sales_order(**{
			"item_list": [{
				"item_code": item.item_code,
				"qty": 1,
				"rate": 1000,
			}],
		})
		so.submit()
		mr_dict = frappe._dict()
		items = so.get_work_order_items(1)
		mr_dict["items"] = items
		mr_dict["include_exploded_items"] = 0
		mr_dict["ignore_existing_ordered_qty"] = 1
		mr_doc = make_raw_material_request(mr_dict, so.company, so.name)
		mr_doc.material_request_type = "Purchase"
		mr_doc.insert()
		self.assertEqual(mr_doc.items[0].sales_order, so.name)

	def test_alt_uom_qty(self):
		so = make_sales_order(**{
			"item_list": [
				{
					"item_code": "_Test Item With Contents UOM",
					"qty": 10,
					"rate": 100,
				},
				{
					"item_code": "_Test Item",
					"qty": 10,
					"rate": 100,
				},
			],
		})

		self.assertEqual(so.items[0].alt_uom, "_Test UOM 1")
		self.assertEqual(so.items[0].alt_uom_size, 5)
		self.assertEqual(so.items[0].alt_uom_qty, 50)

		self.assertFalse(so.items[1].alt_uom)
		self.assertEqual(so.items[1].alt_uom_size, 1)
		self.assertEqual(so.items[1].alt_uom_qty, 10)

		self.assertEqual(so.total_alt_uom_qty, 60)

	def test_available_qty(self):
		from erpnext.stock.get_item_details import get_bin_details_and_serial_nos
		from erpnext.stock.tests.test_stock_availability import WAREHOUSE, make_availability_example

		example = make_availability_example()

		so = make_sales_order(customer=example.customer_y, item_code=example.item_code, qty=5, warehouse=WAREHOUSE,
			do_not_submit=True)
		self.assertEqual(so.items[0].available_qty, 45)

		# Once submitted, its own reservation counts for it
		so.submit()
		self.assertEqual(get_bin_details_and_serial_nos(example.item_code, WAREHOUSE, customer=example.customer_y,
			doctype="Sales Order", docname=so.name).available_qty, 45)
		self.assertEqual(get_bin_details_and_serial_nos(example.item_code, WAREHOUSE, customer=example.customer_y,
			doctype="Sales Order").available_qty, 40)

	def test_stock_qty_refreshed_on_load(self):
		from erpnext.stock.tests.test_stock_availability import WAREHOUSE, make_availability_example

		example = make_availability_example()
		bundle_item = make_item(f"_Test Availability Bundle {frappe.generate_hash(length=8)}", {
			"is_stock_item": 0,
		}).name
		make_product_bundle(bundle_item, [example.item_code])

		so = make_sales_order(customer=example.customer_y, warehouse=WAREHOUSE, item_list=[
			{"item_code": example.item_code, "warehouse": WAREHOUSE, "qty": 5, "rate": 100},
			{"item_code": bundle_item, "warehouse": WAREHOUSE, "qty": 2, "rate": 100},
		])
		make_stock_entry(item_code=example.item_code, target=WAREHOUSE, qty=10, basic_rate=100)

		so = frappe.get_doc("Sales Order", so.name)
		so.run_method("onload")
		self.assertEqual(so.items[0].actual_qty, 110)
		self.assertEqual(so.items[0].available_qty, 55)
		self.assertEqual(so.bundled_items[0].actual_qty, 110)
		self.assertEqual(so.bundled_items[0].available_qty, 55)

		update_status("Closed", so.name)
		so = frappe.get_doc("Sales Order", so.name)
		so.run_method("onload")
		self.assertEqual(so.items[0].actual_qty, 100)
		self.assertEqual(so.bundled_items[0].actual_qty, 100)


class TestSalesOrderStatusAndMappers(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item("_Test SO Service Item", {"is_stock_item": 0})

	def setUp(self):
		frappe.db.savepoint("before_test_so_mappers")
		self.addCleanup(frappe.db.rollback, save_point="before_test_so_mappers")

	def test_delivery_note_takes_the_order_line_batches(self):
		item_code = "_Test SO Back To Back Batch Item"
		so, own_batch = make_back_to_back_batch(item_code, ordered_qty=10, received_qty=6)
		# an older batch in the same warehouse isn't the order's
		make_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=10, basic_rate=10,
			posting_date=add_days(nowdate(), -3))

		# what the order's batch doesn't cover is left without a batch
		dn = make_delivery_note(so.name)
		self.assertEqual([(d.batch_no, d.qty) for d in dn.items], [(own_batch, 6), (None, 4)])

		# a batch that can't be issued isn't taken
		frappe.db.set_value("Batch", own_batch, "disabled", 1)
		dn = make_delivery_note(so.name)
		self.assertEqual([(d.batch_no or None, d.qty) for d in dn.items], [(None, 10)])

	def test_delivery_note_takes_whole_units_from_the_order_line_batches(self):
		item_code = "_Test SO Back To Back Box Item"
		make_item(item_code, {
			"is_stock_item": 1,
			"has_batch_no": 1,
			"create_new_batch": 1,
			"stock_uom": "_Test UOM 1",
			"uom_conversion_graph": [{"from_qty": 1, "from_uom": "_Test UOM", "to_uom": "_Test UOM 1", "to_qty": 10}],
		})
		so, own_batch = make_back_to_back_batch(item_code, ordered_qty=2, received_qty=2, uom="_Test UOM")
		# part of a unit of the order's batch goes elsewhere: _Test UOM must be a whole number
		make_stock_entry(item_code=item_code, source="_Test Warehouse - _TC", qty=5, batch_no=own_batch)

		dn = make_delivery_note(so.name)
		self.assertEqual([(d.batch_no or None, d.qty) for d in dn.items], [(own_batch, 1), (None, 1)])

	def test_close_and_reopen(self):
		coupon = make_coupon_code("_Test SO Service Item")
		so = make_sales_order(item_code="_Test SO Service Item", qty=1, rate=100, do_not_save=True)
		so.coupon_code = coupon
		so.insert()
		so.submit()
		self.assertEqual(frappe.db.get_value("Coupon Code", coupon, "used"), 1)

		close_or_unclose_sales_orders(json.dumps([so.name]), "Closed")
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "status"), "Closed")

		close_or_unclose_sales_orders(json.dumps([so.name]), "Draft")
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "status"), "To Bill")

		# Closing and reopening doesn't give the coupon back
		update_status("Closed", so.name)
		update_status("Draft", so.name)
		self.assertEqual(frappe.db.get_value("Coupon Code", coupon, "used"), 1)

		# Cancelling does, also when the order is closed
		update_status("Closed", so.name)
		frappe.get_doc("Sales Order", so.name).cancel()
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "status"), "Cancelled")
		self.assertEqual(frappe.db.get_value("Coupon Code", coupon, "used"), 0)

	def test_update_status_permission(self):
		so = make_sales_order(item_code="_Test SO Service Item", qty=1, rate=100)

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, update_status_for_form, "Closed", so.name)

		# Another document's action closing its Sales Orders doesn't need the user's Sales Order permission
		update_status("Closed", so.name)
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "status"), "Closed")

	def test_close_skips_completed_orders(self):
		so = make_sales_order(item_code="_Test SO Service Item", qty=1, rate=100)
		si = make_sales_invoice(so.name)
		si.insert()
		si.submit()

		close_or_unclose_sales_orders(json.dumps([so.name]), "Closed")
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "status"), "Completed")

	def test_cancel_with_submitted_documents(self):
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=10, basic_rate=100)
		so = make_sales_order(qty=2)
		dn = make_delivery_note(so.name)
		dn.items[0].qty = 1
		dn.insert()
		dn.submit()
		assert_cannot_cancel(self, so.name)

		dn.cancel()
		si = make_sales_invoice(so.name)
		si.insert()
		si.submit()
		assert_cannot_cancel(self, so.name)

	@change_settings("Selling Settings", {"allow_against_multiple_purchase_orders": 0})
	def test_validate_po(self):
		so = make_sales_order(qty=1, rate=100, do_not_save=True)
		so.po_no = "_Test SO PO 1"
		so.po_date = add_days(nowdate(), 5)
		so.delivery_date = so.items[0].delivery_date = add_days(nowdate(), 1)
		self.assertRaises(frappe.ValidationError, so.insert)

		so.po_date = nowdate()
		so.insert()

		# The same customer's purchase order on another order is only a warning
		frappe.clear_messages()
		other = frappe.copy_doc(so)
		other.insert()
		self.assertIn("_Test SO PO 1", str(frappe.get_message_log()))

	def test_supplier_after_purchase_order(self):
		so = make_sales_order(item_list=[
			{"item_code": "_Test SO Service Item", "qty": 2, "rate": 100, "supplier": "_Test Supplier", "warehouse": "_Test Warehouse - _TC"},
			{"item_code": "_Test SO Service Item", "qty": 3, "rate": 100, "supplier": "_Test Supplier 1", "warehouse": "_Test Warehouse - _TC"},
		])

		self.assertEqual(names(get_supplier("Supplier", "", "name", 0, 20, {"parent": so.name})), ["_Test Supplier", "_Test Supplier 1"])
		# Searches the search field, not only the supplier name
		supplier_group = frappe.db.get_value("Supplier", "_Test Supplier 1", "supplier_group")
		self.assertIn("_Test Supplier 1", names(get_supplier("Supplier", supplier_group, "supplier_group", 0, 20, {"parent": so.name})))

		frappe.flags.args = frappe._dict({"default_supplier": "_Test Supplier 1"})
		self.addCleanup(setattr, frappe.flags, "args", None)
		po = make_purchase_order(so.name)
		self.assertEqual(po.supplier, "_Test Supplier 1")
		self.assertEqual([(d.sales_order_item, d.qty) for d in po.items], [(d.name, d.qty) for d in so.items])

		po.items = po.items[1:]
		po.insert()
		po.submit()
		self.assertEqual(names(get_supplier("Supplier", "", "name", 0, 20, {"parent": so.name})), ["_Test Supplier"])

		# Only what isn't ordered yet is mapped
		self.assertEqual([d.sales_order_item for d in make_purchase_order(so.name).items], [so.items[0].name])

		# The ordered row's supplier can't change, whichever row of the same item comes first
		frappe.db.set_value("Sales Order Item", so.items[0].name, "modified", add_to_date(now_datetime(), seconds=10), update_modified=False)
		so.reload()
		so.save()
		so.items[1].supplier = "_Test Supplier"
		self.assertRaises(frappe.ValidationError, so.save)

	def test_drop_ship_purchase_order(self):
		so = make_sales_order(item_code="_Test SO Service Item", qty=2, rate=100, do_not_save=True)
		so.items[0].delivered_by_supplier = 1
		self.assertRaises(frappe.ValidationError, so.insert)

		so.items[0].supplier = "_Test Supplier"
		so.insert()
		so.submit()

		po = make_purchase_order(so.name)
		self.assertEqual((po.customer, po.items[0].qty), ("_Test Customer", 2))
		self.assertEqual(po.items[0].schedule_date, so.items[0].delivery_date)

	def test_make_purchase_invoice(self):
		so = make_sales_order(item_code="_Test SO Service Item", qty=2, rate=100)
		pi = make_purchase_invoice("_Test Supplier", so.name)

		self.assertEqual((pi.supplier, pi.update_stock, pi.discount_amount), ("_Test Supplier", 1, 0))
		self.assertEqual([(d.qty, d.rate, d.price_list_rate) for d in pi.items], [(2, 0, 0)])

	def test_make_project_and_appointment(self):
		template = make_service_template()
		so = make_sales_order(item_code="_Test SO Service Item", qty=1, rate=100, do_not_save=True)
		so.items[0].service_template = template.name
		so.append("items", frappe.copy_doc(so.items[0]))
		so.append("sales_team", {"sales_person": "_Test Sales Person", "allocated_percentage": 100})
		so.insert()
		so.submit()

		project = make_project(so.name)
		self.assertEqual((project.sales_order, project.customer, project.sales_person), (so.name, "_Test Customer", "_Test Sales Person"))
		self.assertEqual([(d.service_template, d.sales_order) for d in project.service_templates], [(template.name, so.name)])

		appointment = make_appointment(so.name)
		self.assertEqual((appointment.appointment_for, appointment.party_name), ("Customer", "_Test Customer"))
		self.assertEqual([d.service_template for d in appointment.service_templates], [template.name])

		appointment.flags.ignore_mandatory = True
		appointment.flags.ignore_validate = True
		appointment.insert()
		self.assertRaises(frappe.ValidationError, make_appointment, so.name)

	def test_make_proforma_invoice(self):
		so = make_sales_order(item_list=[
			{"item_code": "_Test SO Service Item", "qty": 4, "rate": 100, "warehouse": "_Test Warehouse - _TC"},
			{"item_code": "_Test SO Service Item", "qty": 1, "rate": 50, "warehouse": "_Test Warehouse - _TC"},
		])

		proforma = make_proforma_invoice(so.name)
		self.assertEqual([(d.sales_order_item, d.qty) for d in proforma.items], [(d.name, d.qty) for d in so.items])
		proforma.items[0].qty = 3
		proforma.items = proforma.items[:1]
		proforma.insert()
		proforma.submit()

		# Only what isn't on a Proforma Invoice yet
		proforma = make_proforma_invoice(so.name)
		self.assertEqual([(d.sales_order_item, d.qty) for d in proforma.items], [(so.items[0].name, 1), (so.items[1].name, 1)])

		# Only the items, into an existing invoice
		frappe.flags.args = frappe._dict({"only_items": 1})
		self.addCleanup(setattr, frappe.flags, "args", None)
		target = frappe.new_doc("Proforma Invoice")
		target.customer = "_Test Customer 1"
		target = make_proforma_invoice(so.name, target)
		self.assertEqual((target.customer, len(target.items)), ("_Test Customer 1", 2))

	def test_create_pick_list(self):
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=10, basic_rate=100)
		so = make_sales_order(qty=5)
		dn = make_delivery_note(so.name)
		dn.items[0].qty = 2
		dn.insert()
		dn.submit()

		pick_list = create_pick_list(so.name)
		self.assertEqual([(d.sales_order_item, d.qty, d.stock_qty) for d in pick_list.locations], [(so.items[0].name, 3, 3)])

	def test_get_events(self):
		so = make_sales_order(qty=1, rate=100, do_not_save=True)
		so.delivery_date = so.items[0].delivery_date = add_days(nowdate(), 3)
		so.insert()

		events = get_events(nowdate(), add_days(nowdate(), 5))
		self.assertIn(so.name, [d.name for d in events])
		self.assertNotIn(so.name, [d.name for d in get_events(add_days(nowdate(), 4), add_days(nowdate(), 5))])

	def test_on_recurring(self):
		reference = make_sales_order(item_code="_Test SO Service Item", qty=1, rate=100, do_not_save=True)
		reference.transaction_date = "2030-01-01"
		reference.delivery_date = reference.items[0].delivery_date = "2030-01-11"
		reference.insert()

		new_order = frappe.copy_doc(reference)
		new_order.transaction_date = getdate("2030-02-01")
		auto_repeat = MagicMock()

		# The next schedule date after the reference's delivery date
		auto_repeat.get_next_schedule_date.return_value = getdate("2030-02-11")
		new_order.on_recurring(reference, auto_repeat)
		self.assertEqual((new_order.delivery_date, new_order.items[0].delivery_date), (getdate("2030-02-11"), getdate("2030-02-11")))

		# Unless that's not after the new order's date: then as many days after it as on the reference
		auto_repeat.get_next_schedule_date.return_value = getdate("2030-01-15")
		new_order.on_recurring(reference, auto_repeat)
		self.assertEqual(getdate(new_order.delivery_date), getdate("2030-02-11"))

	def test_packing_slip_qty(self):
		from erpnext.stock.doctype.packing_slip.test_packing_slip import (
			PACKED_ITEM,
			SOURCE_WAREHOUSE,
			make_test_packing_items,
		)
		make_test_packing_items()
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)

		# Without a warehouse, the order's one is the target
		ps = make_packing_slip(so.name)
		self.assertEqual((ps.target_warehouse, ps.items[0].qty), (SOURCE_WAREHOUSE, 10))

		# A qty to pack in stock UOM
		self.assertEqual(make_packing_slip(so.name, qty_to_pack=7).items[0].qty, 7)

		frappe.flags.args = frappe._dict({"warehouse": "_Test Warehouse 1 - _TC"})
		self.addCleanup(setattr, frappe.flags, "args", None)
		self.assertEqual(make_packing_slip(so.name).target_warehouse, "_Test Warehouse 1 - _TC")

	def test_delivery_note_from_packing_slips(self):
		from erpnext.stock.doctype.packing_slip.test_packing_slip import (
			PACKED_ITEM,
			PACKED_WAREHOUSE,
			SOURCE_WAREHOUSE,
			create_packing_slip_from_sales_order,
			make_test_packing_items,
		)
		make_test_packing_items()
		make_stock_entry(item_code=PACKED_ITEM, target=SOURCE_WAREHOUSE, qty=20, basic_rate=100)
		so = make_sales_order(item_list=[
			{"item_code": PACKED_ITEM, "qty": 10, "rate": 100, "warehouse": SOURCE_WAREHOUSE},
			{"item_code": "_Test SO Service Item", "qty": 1, "rate": 50, "warehouse": SOURCE_WAREHOUSE},
		], do_not_save=True)
		so.skip_delivery_note = 0
		so.insert()
		so.submit()

		# Without packing slips, packed items only gives none
		dn = make_delivery_note_from_packing_slips(so.name, packing_filter="Packed Items Only")
		self.assertEqual(dn.items, [])

		ps = create_packing_slip_from_sales_order(so, qty=6)

		dn = make_delivery_note_from_packing_slips(so.name, packing_filter="Packed Items Only", warehouse=PACKED_WAREHOUSE)
		self.assertEqual([(d.packing_slip, d.qty) for d in dn.items], [(ps.name, 6)])
		self.assertEqual(dn.set_warehouse, PACKED_WAREHOUSE)

		# Unpacked qty comes from the order, after the packed rows
		frappe.flags.args = frappe._dict({"packing_filter": "", "warehouse": None})
		self.addCleanup(setattr, frappe.flags, "args", None)
		dn = make_delivery_note_from_packing_slips(so.name)
		self.assertEqual([(d.packing_slip, d.item_code, d.qty) for d in dn.items], [
			(ps.name, PACKED_ITEM, 6),
			(None, PACKED_ITEM, 4),
		])

		# Only the packing slips of the selected rows
		frappe.flags.selected_children = {"items": [so.items[1].name]}
		self.addCleanup(setattr, frappe.flags, "selected_children", None)
		dn = make_delivery_note_from_packing_slips(so.name, packing_filter="Packed Items Only")
		self.assertEqual(dn.items, [])

	def test_claim_billing(self):
		so = make_sales_order(item_list=[
			{"item_code": "_Test SO Service Item", "qty": 1, "rate": 100, "warehouse": "_Test Warehouse - _TC"},
			{"item_code": "_Test SO Service Item", "qty": 1, "rate": 50, "warehouse": "_Test Warehouse - _TC", "claim_customer": "_Test Customer 1"},
		])

		def get_billed_rows(**args):
			# As "Get Items From" does on an invoice with its customer set
			target = frappe.new_doc("Sales Invoice")
			target.update(args)
			return [d.sales_order_item for d in make_sales_invoice(so.name, target, only_items=1).items]

		self.assertEqual(get_billed_rows(), [d.name for d in so.items])
		self.assertEqual(get_billed_rows(claim_billing=1, customer="_Test Customer 1"), [so.items[1].name])
		self.assertEqual(get_billed_rows(claim_billing=1, customer="_Test Customer", bill_to="_Test Customer 1"), [so.items[1].name])
		self.assertEqual(get_billed_rows(claim_billing=1, customer="_Test Customer 2"), [])

		# Rows already on the invoice aren't added again
		target = make_sales_invoice(so.name)
		self.assertEqual(len(make_sales_invoice(so.name, target).items), 2)

	def test_depreciation_billing(self):
		so = make_sales_order(item_list=[
			{"item_code": "_Test SO Service Item", "qty": 1, "rate": 200, "warehouse": "_Test Warehouse - _TC"},
			{"item_code": "_Test SO Service Item", "qty": 1, "rate": 300, "warehouse": "_Test Warehouse - _TC"},
		])
		# (depreciation, underinsurance) per row
		percentages = {so.items[0].name: (20, 0), so.items[1].name: (0, 10)}

		make_depreciation_invoice(so.name, "After Depreciation Amount", percentages)
		so.load_from_db()
		self.assertEqual([d.billed_qty for d in so.items], [0, 0])
		self.assertEqual(so.billing_status, "To Bill")

		make_depreciation_invoice(so.name, "Depreciation Amount Only", percentages)
		so.load_from_db()
		self.assertEqual([d.billed_qty for d in so.items], [1, 1])
		self.assertEqual(so.billing_status, "Billed")

	def test_depreciation_billing_without_customer_share(self):
		so = make_sales_order(item_code="_Test SO Service Item", qty=1, rate=100)

		make_depreciation_invoice(so.name, "After Depreciation Amount", {so.items[0].name: (0, 0)})
		so.load_from_db()
		self.assertEqual(so.items[0].billed_qty, 1)
		self.assertEqual(so.billing_status, "Billed")

	def test_depreciation_proforma(self):
		so = make_sales_order(item_code="_Test SO Service Item", qty=1, rate=200)
		percentages = {so.items[0].name: (20, 0)}

		make_depreciation_invoice(so.name, "After Depreciation Amount", percentages, doctype="Proforma Invoice")
		so.load_from_db()
		self.assertEqual(so.items[0].proforma_qty, 0)

		make_depreciation_invoice(so.name, "Depreciation Amount Only", percentages, doctype="Proforma Invoice")
		so.load_from_db()
		self.assertEqual(so.items[0].proforma_qty, 1)

		so = make_sales_order(item_code="_Test SO Service Item", qty=1, rate=100)
		make_depreciation_invoice(so.name, "After Depreciation Amount", {so.items[0].name: (0, 0)}, doctype="Proforma Invoice")
		so.load_from_db()
		self.assertEqual(so.items[0].proforma_qty, 1)

	def test_depreciation_billing_credited_and_billed_again(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		so = make_sales_order(item_code="_Test SO Service Item", qty=1, rate=100)
		percentages = {so.items[0].name: (0, 0)}

		# Drafted together: once the insurer's invoice is submitted, the row is billed
		insurance_invoice = make_depreciation_invoice(so.name, "After Depreciation Amount", percentages, do_not_submit=True)
		customer_invoice = make_depreciation_invoice(so.name, "Depreciation Amount Only", percentages, do_not_submit=True)
		insurance_invoice.submit()
		customer_invoice.submit()
		self.assertEqual(customer_invoice.grand_total, 0)
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "billing_status"), "Billed")

		for invoice in (insurance_invoice, customer_invoice):
			credit_note = make_sales_return(invoice.name)
			credit_note.reopen_order = 1
			credit_note.insert()
			credit_note.submit()

		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "billing_status"), "To Bill")

		make_depreciation_invoice(so.name, "After Depreciation Amount", percentages)
		so.load_from_db()
		self.assertEqual(so.items[0].billed_qty, 1)
		self.assertEqual(so.billing_status, "Billed")


def names(results):
	return [d[0] for d in results]


def make_depreciation_invoice(
	sales_order,
	depreciation_type,
	percentages,
	insurance_company="_Test Customer 1",
	doctype="Sales Invoice",
	do_not_submit=False,
):
	make_invoice = make_proforma_invoice if doctype == "Proforma Invoice" else make_sales_invoice
	invoice = make_invoice(sales_order)
	invoice.depreciation_type = depreciation_type
	if depreciation_type == "After Depreciation Amount":
		invoice.bill_to = insurance_company

	for d in invoice.items:
		d.depreciation_percentage, d.underinsurance_percentage = percentages[d.sales_order_item]

	invoice.insert()
	if not do_not_submit:
		invoice.submit()

	return invoice


def assert_cannot_cancel(test_case, sales_order):
	# A failed cancel leaves its earlier writes, which a request would roll back
	frappe.db.savepoint("before_cancel")
	test_case.assertRaises(frappe.ValidationError, frappe.get_doc("Sales Order", sales_order).cancel)
	frappe.db.rollback(save_point="before_cancel")


def make_coupon_code(item_code):
	pricing_rule = frappe.get_doc({
		"doctype": "Pricing Rule",
		"title": f"_Test SO Coupon Rule {frappe.generate_hash(length=6)}",
		"apply_on": "Item Code",
		"items": [{"item_code": item_code}],
		"coupon_code_based": 1,
		"selling": 1,
		"rate_or_discount": "Discount Percentage",
		"discount_percentage": 10,
		"company": "_Test Company",
		"currency": "INR",
	}).insert()

	code = f"_TEST{frappe.generate_hash(length=6).upper()}"
	return frappe.get_doc({
		"doctype": "Coupon Code",
		"coupon_name": code,
		"coupon_code": code,
		"coupon_type": "Promotional",
		"pricing_rule": pricing_rule.name,
		"maximum_use": 5,
	}).insert().name


def make_sales_order(**args):
	so = frappe.new_doc("Sales Order")
	args = frappe._dict(args)
	if args.transaction_date:
		so.transaction_date = args.transaction_date

	so.set_warehouse = ""  # no need to test set_warehouse permission since it only affects the client
	so.company = args.company or "_Test Company"
	so.customer = args.customer or "_Test Customer"
	so.currency = args.currency or "INR"
	if args.selling_price_list:
		so.selling_price_list = args.selling_price_list

	if "warehouse" not in args:
		args.warehouse = "_Test Warehouse - _TC"

	if args.item_list:
		for item in args.item_list:
			so.append("items", item)

	else:
		so.append("items", {
			"item_code": args.item or args.item_code or "_Test Item",
			"warehouse": args.warehouse,
			"qty": args.qty or 10,
			"uom": args.uom or None,
			"rate": args.rate or 100,
		})

	so.delivery_date = add_days(so.transaction_date, 10)

	if not args.do_not_save:
		so.insert()
		if not args.do_not_submit:
			so.submit()
		else:
			so.payment_schedule = []
	else:
		so.payment_schedule = []

	return so


def create_dn_against_so(so, delivered_qty=0):
	frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)

	dn = make_delivery_note(so)
	dn.get("items")[0].qty = delivered_qty or 5
	dn.insert()
	dn.submit()
	return dn


def get_reserved_qty(item_code="_Test Item", warehouse="_Test Warehouse - _TC"):
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse},
		"reserved_qty"))


test_dependencies = ["Currency Exchange"]


def make_back_to_back_batch(item_code, ordered_qty, received_qty, warehouse="_Test Warehouse - _TC", uom=None):
	"""A Sales Order with part of its qty bought back-to-back into a batch"""
	from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt

	make_item(item_code, {"is_stock_item": 1, "has_batch_no": 1, "create_new_batch": 1})
	so = make_sales_order(item_code=item_code, qty=ordered_qty, warehouse=warehouse, uom=uom)
	po = make_purchase_order(so.name)
	po.supplier = "_Test Supplier"
	po.items[0].warehouse = warehouse
	po.submit()
	pr = make_purchase_receipt(po.name)
	pr.items[0].update({"qty": received_qty, "received_qty": received_qty, "warehouse": warehouse})
	pr.submit()
	return so, pr.items[0].batch_no


def make_sales_order_workflow():
	if frappe.db.exists("Workflow", "SO Test Workflow"):
		doc = frappe.get_doc("Workflow", "SO Test Workflow")
		doc.set("is_active", 1)
		doc.save()
		return doc

	frappe.get_doc(dict(doctype="Role", role_name="Test Junior Approver")).insert(ignore_if_duplicate=True)
	frappe.get_doc(dict(doctype="Role", role_name="Test Approver")).insert(ignore_if_duplicate=True)
	frappe.db.commit()
	frappe.cache.hdel("roles", frappe.session.user)

	workflow = frappe.get_doc({
		"doctype": "Workflow",
		"workflow_name": "SO Test Workflow",
		"document_type": "Sales Order",
		"workflow_state_field": "workflow_state",
		"is_active": 1,
		"send_email_alert": 0,
	})
	workflow.append("states", dict(state="Pending", allow_edit="All"))
	workflow.append("states", dict(state="Approved", allow_edit="Test Approver", doc_status=1))
	workflow.append("transitions", dict(
		state="Pending", action="Approve", next_state="Approved", allowed="Test Junior Approver", allow_self_approval=1,
		condition="doc.grand_total < 200",
	))
	workflow.append("transitions", dict(
		state="Pending", action="Approve", next_state="Approved", allowed="Test Approver", allow_self_approval=1,
		 condition="doc.grand_total > 200",
	))
	workflow.insert(ignore_permissions=True)

	return workflow


def set_test_item_price(test_case, item_code, price_list, rate):
	"""Creates an Item Price for the test and deletes it afterwards (before_tests deletes all Item Prices)"""
	item_price = frappe.get_doc({
		"doctype": "Item Price",
		"item_code": item_code,
		"price_list": price_list,
		"price_list_rate": rate,
	}).insert()
	test_case.addCleanup(frappe.delete_doc, "Item Price", item_price.name)
	return item_price
