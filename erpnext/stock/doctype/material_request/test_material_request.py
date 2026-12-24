# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

# ERPNext - web based ERP (http://erpnext.com)
# For license information, please see license.txt


import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import flt, today

import erpnext
from erpnext.stock.doctype.item.test_item import create_item
from erpnext.stock.doctype.material_request.material_request import (
	get_material_requests_to_order,
	get_requested_items,
	make_purchase_order,
	make_stock_entry,
	make_supplier_quotation,
	raise_work_orders,
)
from erpnext.stock.stock_balance import get_indented_qty, update_bin_qty
from erpnext.tests.utils import assert_raises_and_rollback, get_user_without_roles


class TestMaterialRequest(IntegrationTestCase):
	def setUp(self):
		erpnext.set_perpetual_inventory(0)

	def test_bom_items_permission(self):
		bom = frappe.db.get_value("BOM", {"docstatus": 1}, "name")
		mr = frappe.new_doc("Material Request")
		mr.get_bom_items(bom, "_Test Company")
		self.assertTrue(mr.items)

		mr.set("items", [])
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, mr.get_bom_items, bom, "_Test Company")

	def test_make_purchase_order(self):
		mr = frappe.copy_doc(test_records[0]).insert()

		self.assertRaises(frappe.ValidationError, make_purchase_order,
			mr.name)

		mr = frappe.get_doc("Material Request", mr.name)
		mr.submit()
		po = make_purchase_order(mr.name)

		self.assertEqual(po.doctype, "Purchase Order")
		self.assertEqual(len(po.get("items")), len(mr.get("items")))

	def test_purchase_order_by_supplier(self):
		mr = make_material_request_with_suppliers()
		rows = {d.item_code: d.name for d in mr.items}
		self.addCleanup(setattr, frappe.flags, "selected_children", None)

		def make(**args):
			po = make_purchase_order(mr.name, args=args)
			return po.supplier, sorted(d.item_code for d in po.items)

		# A supplier's rows, for that supplier
		self.assertEqual(make(supplier="_Test Supplier"), ("_Test Supplier", ["_Test Item"]))
		self.assertEqual(make(supplier="_Test Supplier", include_without_supplier=1),
			("_Test Supplier", ["_Test Item", "_Test Item Home Desktop 100"]))
		self.assertEqual(make(without_supplier=1)[1], ["_Test Item Home Desktop 100"])
		# Rows of several suppliers: none set, not even an item's default supplier
		self.assertEqual(make(), (None, ["_Test Item", "_Test Item 2", "_Test Item Home Desktop 100"]))

		# Rows ticked in the request: only those, and their supplier when they share one
		frappe.flags.selected_children = {"items": [rows["_Test Item 2"]]}
		self.assertEqual(make(), ("_Test Supplier 1", ["_Test Item 2"]))
		frappe.flags.selected_children = {"items": [rows["_Test Item"], rows["_Test Item 2"]]}
		self.assertEqual(make(), (None, ["_Test Item", "_Test Item 2"]))
		# A row without a supplier counts as another
		frappe.flags.selected_children = {"items": [rows["_Test Item"], rows["_Test Item Home Desktop 100"]]}
		self.assertEqual(make(), (None, ["_Test Item", "_Test Item Home Desktop 100"]))

	def test_purchase_order_for_ordered_rows(self):
		mr = make_material_request_with_suppliers()
		rows = {d.item_code: d.name for d in mr.items}
		self.addCleanup(setattr, frappe.flags, "selected_children", None)
		# _Test Item fully ordered, _Test Item 2 half
		frappe.db.set_value("Material Request Item", rows["_Test Item"], "ordered_qty", 2)
		frappe.db.set_value("Material Request Item", rows["_Test Item 2"], "ordered_qty", 1)

		def make(**args):
			po = make_purchase_order(mr.name, args=args)
			return {d.item_code: d.qty for d in po.items}

		# Only what's left
		self.assertEqual(make(), {"_Test Item 2": 1, "_Test Item Home Desktop 100": 2})
		self.assertRaisesRegex(frappe.ValidationError, "Nothing left to order", make, supplier="_Test Supplier")

		# Ticked rows come in even when fully ordered, at 0 for the buyer to enter
		frappe.flags.selected_children = {"items": [rows["_Test Item"], rows["_Test Item 2"]]}
		self.assertEqual(make(), {"_Test Item": 0, "_Test Item 2": 1})

		# Get Items From on an order: nothing to add, no error
		frappe.flags.selected_children = None
		po = frappe.new_doc("Purchase Order")
		po.company = mr.company
		po = make_purchase_order(mr.name, target_doc=po, args={"supplier": "_Test Supplier"})
		self.assertFalse(po.items)

	def test_row_supplier_from_item(self):
		item = frappe.get_doc("Item", "_Test Item")
		# Cleanups run in reverse: restore the value, then clear the cache
		self.addCleanup(frappe.clear_document_cache, "Item", item.name)
		self.addCleanup(frappe.db.set_value, "Item", item.name, "default_supplier", item.default_supplier)
		frappe.db.set_value("Item", item.name, "default_supplier", "_Test Supplier 2")
		frappe.clear_document_cache("Item", item.name)

		mr = make_material_request(do_not_submit=1)
		self.assertEqual(mr.items[0].supplier, "_Test Supplier 2")
		self.assertEqual(mr.items[0].supplier_name, frappe.db.get_value("Supplier", "_Test Supplier 2", "supplier_name"))

		# Changed after submit, the name follows
		mr.submit()
		mr.items[0].supplier = "_Test Supplier"
		mr.save()
		self.assertEqual(mr.items[0].supplier_name, frappe.db.get_value("Supplier", "_Test Supplier", "supplier_name"))

	def test_requested_items(self):
		mr = make_material_request_with_suppliers()
		self.assertEqual(mr.requested_items, get_requested_items([d.item_name for d in mr.items]))
		self.assertTrue(mr.requested_items)

		# Distinct, in row order, shortened to fit
		self.assertEqual(get_requested_items(["B", "A", "B", None]), "B, A")
		long_list = get_requested_items([f"Item {i:03}" for i in range(20)])
		self.assertEqual(len(long_list), 140)
		self.assertTrue(long_list.endswith("..."))

	def test_material_requests_to_order(self):
		mr = make_material_request_with_suppliers()

		def is_listed(**filters):
			names = get_material_requests_to_order("Material Request", mr.name, "name", 0, 20,
				{"company": mr.company, **filters})
			return mr.name in [d[0] for d in names]

		self.assertTrue(is_listed())
		self.assertTrue(is_listed(supplier="_Test Supplier"))
		self.assertFalse(is_listed(supplier="_Test Supplier 2"))
		# Its row without a supplier
		self.assertTrue(is_listed(supplier="_Test Supplier 2", include_without_supplier=1))

		# Only requests still to order, whatever the caller sends
		mr.update_status("Stopped")
		self.assertFalse(is_listed())
		self.assertFalse(is_listed(status="Stopped"))

	def test_make_supplier_quotation(self):
		mr = frappe.copy_doc(test_records[0]).insert()

		self.assertRaises(frappe.ValidationError, make_supplier_quotation, mr.name)

		mr = frappe.get_doc("Material Request", mr.name)
		mr.submit()
		sq = make_supplier_quotation(mr.name)

		self.assertEqual(sq.doctype, "Supplier Quotation")
		self.assertEqual(len(sq.get("items")), len(mr.get("items")))

	def test_make_stock_entry(self):
		mr = frappe.copy_doc(test_records[0]).insert()

		self.assertRaises(frappe.ValidationError, make_stock_entry, mr.name)

		mr = frappe.get_doc("Material Request", mr.name)
		mr.material_request_type = "Material Transfer"
		mr.submit()
		se = make_stock_entry(mr.name)

		self.assertEqual(se.doctype, "Stock Entry")
		self.assertEqual(len(se.get("items")), len(mr.get("items")))

	def update_requested_qty(self, item_codes, warehouse):
		"""Recalculates requested qty in Bins, e.g. after changing how it's calculated"""
		for item_code in item_codes:
			update_bin_qty(item_code, warehouse, {"indented_qty": get_indented_qty(item_code, warehouse)})

	def update_mr_status(self, mr, status):
		mr.load_from_db()
		mr.update_status(status)

	def _insert_stock_entry(self, qty1, qty2, warehouse=None):
		se = frappe.get_doc({
			"company": "_Test Company",
			"doctype": "Stock Entry",
			"posting_date": "2013-03-01",
			"posting_time": "00:00:00",
			"purpose": "Material Receipt",
			"items": [
				{
					"conversion_factor": 1.0,
					"doctype": "Stock Entry Detail",
					"item_code": "_Test Item Home Desktop 100",
					"parentfield": "items",
					"basic_rate": 100,
					"qty": qty1,
					"stock_uom": "_Test UOM 1",
					"stock_qty": qty1,
					"uom": "_Test UOM 1",
					"t_warehouse": warehouse or "_Test Warehouse 1 - _TC",
					"cost_center": "_Test Cost Center - _TC",
				},
				{
					"conversion_factor": 1.0,
					"doctype": "Stock Entry Detail",
					"item_code": "_Test Item Home Desktop 200",
					"parentfield": "items",
					"basic_rate": 100,
					"qty": qty2,
					"stock_uom": "_Test UOM 1",
					"stock_qty": qty2,
					"uom": "_Test UOM 1",
					"t_warehouse": warehouse or "_Test Warehouse 1 - _TC",
					"cost_center": "_Test Cost Center - _TC",
				},
			],
		})

		se.set_stock_entry_type()
		se.insert()
		se.submit()

	def test_cannot_stop_cancelled_material_request(self):
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		mr.submit()

		mr.load_from_db()
		mr.cancel()
		self.assertRaises(frappe.ValidationError, mr.update_status, "Stopped")

	def test_mr_changes_from_stopped_to_pending_after_reopen(self):
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		mr.submit()
		self.assertEqual("Pending", mr.status)

		mr.update_status("Stopped")
		self.assertEqual("Stopped", mr.status)

		mr.update_status("Submitted")
		self.assertEqual("Pending", mr.status)

	def test_cannot_submit_cancelled_mr(self):
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		mr.submit()
		mr.load_from_db()
		mr.cancel()
		self.assertRaises(frappe.ValidationError, mr.submit)

	def test_mr_changes_from_pending_to_cancelled_after_cancel(self):
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		mr.submit()
		mr.cancel()
		self.assertEqual("Cancelled", mr.status)

	def test_cannot_change_cancelled_mr(self):
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		mr.submit()
		mr.load_from_db()
		mr.cancel()

		self.assertRaises(frappe.InvalidStatusError, mr.update_status, "Draft")
		self.assertRaises(frappe.InvalidStatusError, mr.update_status, "Stopped")
		self.assertRaises(frappe.InvalidStatusError, mr.update_status, "Ordered")
		self.assertRaises(frappe.InvalidStatusError, mr.update_status, "Issued")
		self.assertRaises(frappe.InvalidStatusError, mr.update_status, "Transferred")
		self.assertRaises(frappe.InvalidStatusError, mr.update_status, "Pending")

	def test_cannot_submit_deleted_material_request(self):
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		mr.delete()

		self.assertRaises(frappe.ValidationError, mr.submit)

	def test_cannot_delete_submitted_mr(self):
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		mr.submit()

		self.assertRaises(frappe.ValidationError, mr.delete)

	def test_stopped_mr_changes_to_pending_after_reopen(self):
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		mr.submit()
		mr.load_from_db()

		mr.update_status("Stopped")
		mr.update_status("Submitted")
		self.assertEqual(mr.status, "Pending")

	def test_pending_mr_changes_to_stopped_after_stop(self):
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		mr.submit()
		mr.load_from_db()

		mr.update_status("Stopped")
		self.assertEqual(mr.status, "Stopped")

	def test_cannot_stop_unsubmitted_mr(self):
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		self.assertRaises(frappe.InvalidStatusError, mr.update_status, "Stopped")

	@change_settings("Stock Settings", {"no_partial_indent": 0})
	def test_completed_qty_for_purchase(self):
		self.update_requested_qty(["_Test Item Home Desktop 100", "_Test Item Home Desktop 200"], "_Test Warehouse - _TC")
		existing_requested_qty_item1 = self._get_requested_qty("_Test Item Home Desktop 100", "_Test Warehouse - _TC")
		existing_requested_qty_item2 = self._get_requested_qty("_Test Item Home Desktop 200", "_Test Warehouse - _TC")

		# submit material request of type Purchase
		mr = frappe.copy_doc(test_records[0])
		mr.insert()
		mr.submit()

		# map a purchase order
		po_doc = make_purchase_order(mr.name)
		po_doc.supplier = "_Test Supplier"
		po_doc.transaction_date = "2013-07-07"
		po_doc.schedule_date = "2013-07-09"
		po_doc.get("items")[0].qty = 27.0
		po_doc.get("items")[1].qty = 1.5
		po_doc.get("items")[0].schedule_date = "2013-07-09"
		po_doc.get("items")[1].schedule_date = "2013-07-09"

		# check for stopped status of Material Request
		# documents are reloaded after each step because ordering updates the Material Request, and a failed
		# submit or cancel is rolled back
		po = frappe.copy_doc(po_doc)
		po.insert()
		self.update_mr_status(mr, "Stopped")
		assert_raises_and_rollback(self, frappe.InvalidStatusError, po.submit)

		self.update_mr_status(mr, "Submitted")
		po.reload()
		po.submit()
		self.update_mr_status(mr, "Stopped")
		assert_raises_and_rollback(self, frappe.InvalidStatusError, po.cancel)

		# resubmit and check for per complete
		self.update_mr_status(mr, "Submitted")
		po.reload()
		po.cancel()
		po = frappe.copy_doc(po_doc)
		po.insert()
		po.submit()

		# check if per complete is as expected
		mr.load_from_db()
		self.assertEqual(mr.per_ordered, 50)
		self.assertEqual(mr.get("items")[0].ordered_qty, 27.0)
		self.assertEqual(mr.get("items")[1].ordered_qty, 1.5)

		current_requested_qty_item1 = self._get_requested_qty("_Test Item Home Desktop 100", "_Test Warehouse - _TC")
		current_requested_qty_item2 = self._get_requested_qty("_Test Item Home Desktop 200", "_Test Warehouse - _TC")

		self.assertEqual(current_requested_qty_item1, existing_requested_qty_item1 + 27.0)
		self.assertEqual(current_requested_qty_item2, existing_requested_qty_item2 + 1.5)

		po.cancel()
		# check if per complete is as expected
		mr.load_from_db()
		self.assertEqual(mr.per_ordered, 0)
		self.assertEqual(mr.get("items")[0].ordered_qty, 0)
		self.assertEqual(mr.get("items")[1].ordered_qty, 0)

		current_requested_qty_item1 = self._get_requested_qty("_Test Item Home Desktop 100", "_Test Warehouse - _TC")
		current_requested_qty_item2 = self._get_requested_qty("_Test Item Home Desktop 200", "_Test Warehouse - _TC")

		self.assertEqual(current_requested_qty_item1, existing_requested_qty_item1 + 54.0)
		self.assertEqual(current_requested_qty_item2, existing_requested_qty_item2 + 3.0)

	@change_settings("Stock Settings", {"no_partial_indent": 0})
	def test_completed_qty_for_transfer(self):
		self.update_requested_qty(["_Test Item Home Desktop 100", "_Test Item Home Desktop 200"], "_Test Warehouse - _TC")
		existing_requested_qty_item1 = self._get_requested_qty("_Test Item Home Desktop 100", "_Test Warehouse - _TC")
		existing_requested_qty_item2 = self._get_requested_qty("_Test Item Home Desktop 200", "_Test Warehouse - _TC")

		# submit material request of type Purchase
		mr = frappe.copy_doc(test_records[0])
		mr.material_request_type = "Material Transfer"
		mr.insert()
		mr.submit()

		# check if per complete is None
		mr.load_from_db()
		self.assertEqual(mr.per_ordered, 0)
		self.assertEqual(mr.get("items")[0].ordered_qty, 0)
		self.assertEqual(mr.get("items")[1].ordered_qty, 0)

		current_requested_qty_item1 = self._get_requested_qty("_Test Item Home Desktop 100", "_Test Warehouse - _TC")
		current_requested_qty_item2 = self._get_requested_qty("_Test Item Home Desktop 200", "_Test Warehouse - _TC")

		self.assertEqual(current_requested_qty_item1, existing_requested_qty_item1 + 54.0)
		self.assertEqual(current_requested_qty_item2, existing_requested_qty_item2 + 3.0)

		# map a stock entry
		se_doc = make_stock_entry(mr.name)
		se_doc.update({
			"posting_date": "2013-03-01",
			"posting_time": "01:00",
			"fiscal_year": "_Test Fiscal Year 2013",
		})
		se_doc.get("items")[0].update({
			"qty": 27.0,
			"stock_qty": 27.0,
			"s_warehouse": "_Test Warehouse 1 - _TC",
			"basic_rate": 1.0,
		})
		se_doc.get("items")[1].update({
			"qty": 1.5,
			"stock_qty": 1.5,
			"s_warehouse": "_Test Warehouse 1 - _TC",
			"basic_rate": 1.0,
		})

		# make available the qty in _Test Warehouse 1 before transfer
		self._insert_stock_entry(27.0, 1.5)

		# check for stopped status of Material Request
		# documents are reloaded after each step because a failed submit or cancel is rolled back
		se = frappe.copy_doc(se_doc)
		se.insert()
		self.update_mr_status(mr, "Stopped")
		assert_raises_and_rollback(self, frappe.InvalidStatusError, se.submit)

		self.update_mr_status(mr, "Submitted")
		se.reload()
		se.submit()
		self.update_mr_status(mr, "Stopped")
		assert_raises_and_rollback(self, frappe.InvalidStatusError, se.cancel)

		self.update_mr_status(mr, "Submitted")
		se.reload()
		se.cancel()
		se = frappe.copy_doc(se_doc)
		se.insert()
		se.submit()

		# check if per complete is as expected
		mr.load_from_db()
		self.assertEqual(mr.per_ordered, 50)
		self.assertEqual(mr.get("items")[0].ordered_qty, 27.0)
		self.assertEqual(mr.get("items")[1].ordered_qty, 1.5)

		current_requested_qty_item1 = self._get_requested_qty("_Test Item Home Desktop 100", "_Test Warehouse - _TC")
		current_requested_qty_item2 = self._get_requested_qty("_Test Item Home Desktop 200", "_Test Warehouse - _TC")

		self.assertEqual(current_requested_qty_item1, existing_requested_qty_item1 + 27.0)
		self.assertEqual(current_requested_qty_item2, existing_requested_qty_item2 + 1.5)

		# check if per complete is as expected for Stock Entry cancelled
		se.cancel()
		mr.load_from_db()
		self.assertEqual(mr.per_ordered, 0)
		self.assertEqual(mr.get("items")[0].ordered_qty, 0)
		self.assertEqual(mr.get("items")[1].ordered_qty, 0)

		current_requested_qty_item1 = self._get_requested_qty("_Test Item Home Desktop 100", "_Test Warehouse - _TC")
		current_requested_qty_item2 = self._get_requested_qty("_Test Item Home Desktop 200", "_Test Warehouse - _TC")

		self.assertEqual(current_requested_qty_item1, existing_requested_qty_item1 + 54.0)
		self.assertEqual(current_requested_qty_item2, existing_requested_qty_item2 + 3.0)

	@change_settings("Stock Settings", {"use_material_request_git": 1, "no_partial_indent": 0})
	def test_requested_qty_for_transfer_source(self):
		"""A transfer request is outgoing at its source and incoming at its target until the stock is sent"""
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry as make_test_stock_entry
		from erpnext.stock.doctype.stock_entry.test_stock_entry import set_test_transit_warehouse

		item_code = make_item("_Test Transfer Request Item", {"is_stock_item": 1}).name
		source, target, other = "_Test Warehouse 1 - _TC", "_Test Warehouse - _TC", "_Test Warehouse 2 - _TC"
		transit = set_test_transit_warehouse(self)
		make_test_stock_entry(item_code=item_code, target=source, qty=10, basic_rate=100)
		make_test_stock_entry(item_code=item_code, target=other, qty=10, basic_rate=100)

		def assert_bin_qty(warehouse, indented_qty, in_transit_qty, projected_qty):
			bin_qty = frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse},
				["indented_qty", "in_transit_qty", "projected_qty"], as_dict=True) or {}
			self.assertEqual(
				[flt(bin_qty.get("indented_qty")), flt(bin_qty.get("in_transit_qty")), flt(bin_qty.get("projected_qty"))],
				[indented_qty, in_transit_qty, projected_qty],
				warehouse,
			)

		mr = make_material_request(item_code=item_code, material_request_type="Material Transfer", warehouse=target,
			qty=10, do_not_submit=True)
		mr.from_warehouse = source
		mr.set_warehouse = target
		mr.submit()

		assert_bin_qty(source, -10, 0, 0)
		assert_bin_qty(target, 10, 0, 10)

		# partly sent from the source
		send1 = make_stock_entry(mr.name)
		self.assertEqual(send1.purpose, "Send to Warehouse")
		send1.items[0].qty = 4
		send1.insert()
		send1.submit()

		assert_bin_qty(source, -6, 0, 0)
		assert_bin_qty(transit, 0, -4, 0)
		assert_bin_qty(target, 6, 4, 10)

		# the rest sent from another warehouse: the source no longer gives it
		send2 = make_stock_entry(mr.name)
		send2.items[0].s_warehouse = other
		send2.insert()
		send2.submit()

		assert_bin_qty(source, 0, 0, 6)
		assert_bin_qty(other, 0, 0, 4)
		assert_bin_qty(transit, 0, -10, 0)
		assert_bin_qty(target, 0, 10, 10)

		send2.cancel()
		assert_bin_qty(source, -6, 0, 0)
		assert_bin_qty(target, 6, 4, 10)

		# a stopped request is no longer expected on either side
		self.update_mr_status(mr, "Stopped")
		assert_bin_qty(source, 0, 0, 6)
		assert_bin_qty(target, 0, 4, 4)

		self.update_mr_status(mr, "Submitted")
		send1.reload()
		send1.cancel()
		mr.load_from_db()
		mr.cancel()
		assert_bin_qty(source, 0, 0, 10)
		assert_bin_qty(transit, 0, 0, 0)
		assert_bin_qty(target, 0, 0, 0)

		# without a source, only the target counts it
		make_material_request(item_code=item_code, material_request_type="Material Transfer", warehouse=target, qty=3)
		assert_bin_qty(source, 0, 0, 10)
		assert_bin_qty(target, 3, 0, 3)

	def test_completed_qty_for_over_transfer(self):
		existing_requested_qty_item1 = self._get_requested_qty("_Test Item Home Desktop 100", "_Test Warehouse - _TC")
		existing_requested_qty_item2 = self._get_requested_qty("_Test Item Home Desktop 200", "_Test Warehouse - _TC")

		# submit material request of type Purchase
		mr = frappe.copy_doc(test_records[0])
		mr.material_request_type = "Material Transfer"
		mr.insert()
		mr.submit()

		# map a stock entry

		se_doc = make_stock_entry(mr.name)
		se_doc.update({
			"posting_date": "2013-03-01",
			"posting_time": "00:00",
			"fiscal_year": "_Test Fiscal Year 2013",
		})
		se_doc.get("items")[0].update({
			"qty": 54.0,
			"stock_qty": 54.0,
			"s_warehouse": "_Test Warehouse 1 - _TC",
			"basic_rate": 1.0,
		})
		se_doc.get("items")[1].update({
			"qty": 3.0,
			"stock_qty": 3.0,
			"s_warehouse": "_Test Warehouse 1 - _TC",
			"basic_rate": 1.0,
		})

		# make available the qty in _Test Warehouse 1 before transfer
		self._insert_stock_entry(60.0, 3.0)

		# check for stopped status of Material Request
		se = frappe.copy_doc(se_doc)
		se.set_stock_entry_type()
		se.insert()
		self.update_mr_status(mr, "Stopped")
		assert_raises_and_rollback(self, frappe.InvalidStatusError, se.submit)

		self.update_mr_status(mr, "Submitted")
		se = frappe.copy_doc(se_doc)
		se.set_stock_entry_type()
		se.insert()
		se.submit()

		# check if per complete is as expected
		mr.load_from_db()

		self.assertEqual(mr.per_ordered, 100)
		self.assertEqual(mr.get("items")[0].ordered_qty, 54.0)
		self.assertEqual(mr.get("items")[1].ordered_qty, 3.0)

		current_requested_qty_item1 = self._get_requested_qty("_Test Item Home Desktop 100", "_Test Warehouse - _TC")
		current_requested_qty_item2 = self._get_requested_qty("_Test Item Home Desktop 200", "_Test Warehouse - _TC")

		self.assertEqual(current_requested_qty_item1, existing_requested_qty_item1)
		self.assertEqual(current_requested_qty_item2, existing_requested_qty_item2)

		# check if per complete is as expected for Stock Entry cancelled
		se.cancel()
		mr.load_from_db()
		self.assertEqual(mr.per_ordered, 0)
		self.assertEqual(mr.get("items")[0].ordered_qty, 0)
		self.assertEqual(mr.get("items")[1].ordered_qty, 0)

		current_requested_qty_item1 = self._get_requested_qty("_Test Item Home Desktop 100", "_Test Warehouse - _TC")
		current_requested_qty_item2 = self._get_requested_qty("_Test Item Home Desktop 200", "_Test Warehouse - _TC")

		self.assertEqual(current_requested_qty_item1, existing_requested_qty_item1 + 54.0)
		self.assertEqual(current_requested_qty_item2, existing_requested_qty_item2 + 3.0)

	def test_incorrect_mapping_of_stock_entry(self):
		# submit material request of type Transfer
		mr = frappe.copy_doc(test_records[0])
		mr.material_request_type = "Material Transfer"
		mr.insert()
		mr.submit()

		se_doc = make_stock_entry(mr.name)
		se_doc.update({
			"posting_date": "2013-03-01",
			"posting_time": "00:00",
			"fiscal_year": "_Test Fiscal Year 2013",
		})
		se_doc.get("items")[0].update({
			"qty": 60.0,
			"stock_qty": 60.0,
			"s_warehouse": "_Test Warehouse - _TC",
			"t_warehouse": "_Test Warehouse 1 - _TC",
			"basic_rate": 1.0,
		})
		se_doc.get("items")[1].update({
			"qty": 3.0,
			"stock_qty": 3.0,
			"s_warehouse": "_Test Warehouse 1 - _TC",
			"basic_rate": 1.0,
		})

		# check for stopped status of Material Request
		se = frappe.copy_doc(se_doc)
		self.assertRaises(frappe.MappingMismatchError, se.insert)

		# submit material request of type Transfer
		mr = frappe.copy_doc(test_records[0])
		mr.material_request_type = "Material Issue"
		mr.insert()
		mr.submit()

		se_doc = make_stock_entry(mr.name)
		self.assertEqual(se_doc.get("items")[0].s_warehouse, "_Test Warehouse - _TC")

	def test_warehouse_company_validation(self):
		from erpnext.stock.utils import InvalidWarehouseCompany
		mr = frappe.copy_doc(test_records[0])
		mr.company = "_Test Company 1"
		self.assertRaises(InvalidWarehouseCompany, mr.insert)

	def _get_requested_qty(self, item_code, warehouse):
		return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "indented_qty"))

	@change_settings("Stock Settings", {"use_material_request_git": 1})
	def test_send_belongs_to_branch_of_source_warehouse(self):
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse

		for branch in ("_Test Branch", "_Test Branch 2"):
			if not frappe.db.exists("Branch", branch):
				frappe.get_doc({"doctype": "Branch", "branch": branch}).insert()

		target = create_warehouse("_Test Material Request Branch Warehouse", {"branch": "_Test Branch"})
		source = create_warehouse("_Test Material Request Other Branch Warehouse", {"branch": "_Test Branch 2"})

		mr = make_material_request(material_request_type="Material Transfer", warehouse=target, qty=1,
			do_not_submit=True)
		mr.branch = "_Test Branch"
		mr.from_warehouse = source
		mr.set_warehouse = target
		mr.submit()

		send = make_stock_entry(mr.name)
		self.assertEqual((send.purpose, send.branch), ("Send to Warehouse", "_Test Branch 2"))

	def test_make_stock_entry_for_material_issue(self):
		mr = frappe.copy_doc(test_records[0]).insert()

		self.assertRaises(frappe.ValidationError, make_stock_entry,
			mr.name)

		mr = frappe.get_doc("Material Request", mr.name)
		mr.material_request_type = "Material Issue"
		mr.submit()
		se = make_stock_entry(mr.name)

		self.assertEqual(se.doctype, "Stock Entry")
		self.assertEqual(len(se.get("items")), len(mr.get("items")))

	def test_completed_qty_for_issue(self):
		def _get_requested_qty():
			return flt(frappe.db.get_value("Bin", {"item_code": "_Test Item Home Desktop 100",
				"warehouse": "_Test Warehouse - _TC"}, "indented_qty"))

		existing_requested_qty = _get_requested_qty()

		mr = frappe.copy_doc(test_records[0])
		mr.material_request_type = "Material Issue"
		mr.submit()

		# testing bin value after material request is submitted
		self.assertEqual(_get_requested_qty(), existing_requested_qty - 54.0)

		# receive items to allow issue
		self._insert_stock_entry(60, 6, "_Test Warehouse - _TC")

		# make stock entry against MR

		se_doc = make_stock_entry(mr.name)
		se_doc.fiscal_year = "_Test Fiscal Year 2014"
		se_doc.get("items")[0].qty = 54.0
		se_doc.insert()
		se_doc.submit()

		# check if per complete is as expected
		mr.load_from_db()
		self.assertEqual(mr.get("items")[0].ordered_qty, 54.0)
		self.assertEqual(mr.get("items")[1].ordered_qty, 3.0)

		# testing bin requested qty after issuing stock against material request
		self.assertEqual(_get_requested_qty(), existing_requested_qty)

	def test_material_request_type_manufacture(self):
		mr = frappe.copy_doc(test_records[1]).insert()
		mr = frappe.get_doc("Material Request", mr.name)
		mr.submit()
		completed_qty = mr.items[0].ordered_qty
		requested_qty = frappe.db.sql("""select indented_qty from `tabBin` where \
			item_code= %s and warehouse= %s """, (mr.items[0].item_code, mr.items[0].warehouse))[0][0]

		prod_order = raise_work_orders(mr.name)
		po = frappe.get_doc("Work Order", prod_order[0])
		po.wip_warehouse = "_Test Warehouse 1 - _TC"
		po.submit()

		mr = frappe.get_doc("Material Request", mr.name)
		self.assertEqual(completed_qty + po.qty, mr.items[0].ordered_qty)

		new_requested_qty = frappe.db.sql("""select indented_qty from `tabBin` where \
			item_code= %s and warehouse= %s """, (mr.items[0].item_code, mr.items[0].warehouse))[0][0]

		self.assertEqual(requested_qty - po.qty, new_requested_qty)

		po.cancel()

		mr = frappe.get_doc("Material Request", mr.name)
		self.assertEqual(completed_qty, mr.items[0].ordered_qty)

		new_requested_qty = frappe.db.sql("""select indented_qty from `tabBin` where \
			item_code= %s and warehouse= %s """, (mr.items[0].item_code, mr.items[0].warehouse))[0][0]
		self.assertEqual(requested_qty, new_requested_qty)

	@change_settings("Stock Settings", {"no_partial_indent": 0})
	def test_requested_qty_multi_uom(self):
		self.update_requested_qty(["_Test FG Item"], "_Test Warehouse - _TC")
		if not frappe.db.get_value("UOM Conversion Detail", {"parent": "_Test FG Item", "uom": "_Test UOM 1"}):
			item_doc = frappe.get_doc("Item", "_Test FG Item")
			item_doc.append("uom_conversion_graph", {
				"from_qty": 1,
				"from_uom": "_Test UOM 1",
				"to_qty": 12,  # conversion factor
				"to_uom": item_doc.stock_uom,
			})
			item_doc.save(ignore_permissions=True)

		existing_requested_qty = self._get_requested_qty("_Test FG Item", "_Test Warehouse - _TC")

		mr = make_material_request(item_code="_Test FG Item", material_request_type="Manufacture",
			uom="_Test UOM 1", conversion_factor=12)

		requested_qty = self._get_requested_qty("_Test FG Item", "_Test Warehouse - _TC")

		self.assertEqual(requested_qty, existing_requested_qty + 120)

		work_order = raise_work_orders(mr.name)
		wo = frappe.get_doc("Work Order", work_order[0])
		wo.qty = 50
		wo.wip_warehouse = "_Test Warehouse 1 - _TC"
		wo.submit()

		requested_qty = self._get_requested_qty("_Test FG Item", "_Test Warehouse - _TC")
		self.assertEqual(requested_qty, existing_requested_qty + 70)

		wo.cancel()

		requested_qty = self._get_requested_qty("_Test FG Item", "_Test Warehouse - _TC")
		self.assertEqual(requested_qty, existing_requested_qty + 120)

		mr.reload()
		mr.cancel()
		requested_qty = self._get_requested_qty("_Test FG Item", "_Test Warehouse - _TC")
		self.assertEqual(requested_qty, existing_requested_qty)

	def test_multi_uom_for_purchase(self):
		mr = frappe.copy_doc(test_records[0])
		mr.material_request_type = "Purchase"
		item = mr.items[0]
		mr.schedule_date = today()

		if not frappe.db.get_value("UOM Conversion Detail", {"parent": item.item_code, "uom": "Kg"}):
			item_doc = frappe.get_doc("Item", item.item_code)
			item_doc.append("uom_conversion_graph", {
				"from_qty": 1,
				"from_uom": "Kg",
				"to_qty": 5,  # conversion factor
				"to_uom": item_doc.stock_uom,
			})
			item_doc.save(ignore_permissions=True)

		item.uom = "Kg"
		for item in mr.items:
			item.schedule_date = mr.schedule_date

		mr.insert()
		self.assertRaises(frappe.ValidationError, make_purchase_order,
			mr.name)

		mr = frappe.get_doc("Material Request", mr.name)
		mr.submit()
		item = mr.items[0]

		self.assertEqual(item.uom, "Kg")
		self.assertEqual(item.conversion_factor, 5.0)
		self.assertEqual(item.stock_qty, flt(item.qty * 5))

		po = make_purchase_order(mr.name)
		self.assertEqual(po.doctype, "Purchase Order")
		self.assertEqual(len(po.get("items")), len(mr.get("items")))

		po.supplier = "_Test Supplier"
		po.insert()
		po.submit()
		mr = frappe.get_doc("Material Request", mr.name)
		self.assertEqual(mr.per_ordered, 100)

	def test_customer_provided_parts_mr(self):
		create_item("CUST-0987", is_customer_provided_item=1, customer="_Test Customer", is_purchase_item=0)
		existing_requested_qty = self._get_requested_qty("_Test Customer", "_Test Warehouse - _TC")

		mr = make_material_request(item_code="CUST-0987", material_request_type="Customer Provided")
		se = make_stock_entry(mr.name)
		se.insert()
		se.submit()
		self.assertEqual(se.get("items")[0].amount, 0)
		self.assertEqual(se.get("items")[0].material_request, mr.name)
		mr = frappe.get_doc("Material Request", mr.name)
		mr.submit()
		current_requested_qty = self._get_requested_qty("_Test Customer", "_Test Warehouse - _TC")

		self.assertEqual(mr.per_ordered, 100)
		self.assertEqual(existing_requested_qty, current_requested_qty)

	def test_stock_qty_refreshed_on_load(self):
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry as make_test_stock_entry

		item_code = make_item(f"_Test MR Stock Item {frappe.generate_hash(length=8)}", {"is_stock_item": 1}).name
		make_test_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=100, basic_rate=100)
		mr = make_material_request(item_code=item_code, qty=5)
		make_test_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=10, basic_rate=100)

		mr = frappe.get_doc("Material Request", mr.name)
		mr.run_method("onload")
		self.assertEqual(mr.items[0].actual_qty, 110)
		self.assertEqual(mr.items[0].available_qty, 110)
		mr.save()

		mr.update_status("Stopped")
		make_test_stock_entry(item_code=item_code, target="_Test Warehouse - _TC", qty=10, basic_rate=100)
		mr = frappe.get_doc("Material Request", mr.name)
		mr.run_method("onload")
		self.assertEqual(mr.items[0].actual_qty, 110)
		self.assertEqual(mr.items[0].available_qty, 110)


def make_material_request(**args):
	args = frappe._dict(args)
	mr = frappe.new_doc("Material Request")
	mr.material_request_type = args.material_request_type or "Purchase"
	mr.company = args.company or "_Test Company"
	mr.customer = args.customer or "_Test Customer"
	item_code = args.item_code or "_Test Item"
	mr.append("items", {
		"item_code": item_code,
		"qty": args.qty or 10,
		"uom": args.uom or frappe.get_cached_value("Item", item_code, "stock_uom"),
		"conversion_factor": args.conversion_factor or 1,
		"schedule_date": args.schedule_date or today(),
		"warehouse": args.warehouse or "_Test Warehouse - _TC",
		"cost_center": args.cost_center or "_Test Cost Center - _TC",
	})
	mr.insert()
	if not args.do_not_submit:
		mr.submit()
	return mr


def make_material_request_with_suppliers():
	"""A submitted purchase request: _Test Item for _Test Supplier, _Test Item 2 for _Test Supplier 1, and
	_Test Item Home Desktop 100 without a supplier"""
	mr = frappe.new_doc("Material Request")
	mr.material_request_type = "Purchase"
	mr.company = "_Test Company"
	for item_code, supplier in (
		("_Test Item", "_Test Supplier"),
		("_Test Item 2", "_Test Supplier 1"),
		("_Test Item Home Desktop 100", ""),
	):
		mr.append("items", {
			"item_code": item_code,
			"qty": 2,
			"uom": frappe.get_cached_value("Item", item_code, "stock_uom"),
			"conversion_factor": 1,
			"schedule_date": today(),
			"warehouse": "_Test Warehouse - _TC",
			"supplier": supplier,
		})
	mr.insert()
	mr.submit()
	return mr


test_dependencies = ["Currency Exchange", "BOM"]
test_records = frappe.get_test_records("Material Request")
