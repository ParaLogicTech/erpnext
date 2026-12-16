# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# MIT License. See license.txt

# For license information, please see license.txt

from collections import Counter

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from erpnext.setup.doctype.item_group.item_group import get_item_group_subtree
from erpnext.stock.get_item_details import get_default_warehouse, get_item_details


class BundledItem(Document):
	pass


RETURN_AGAINST_ROW_FIELDS = {
	"Delivery Note": "delivery_note_item",
	"Sales Invoice": "sales_invoice_item",
}


def make_bundled_item_list(doc):
	"""Create packing list for Product Bundle items."""
	if doc.get("_action") == "update_after_submit":
		return

	for parent_row in doc.get("items", []):
		if not is_product_bundle(parent_row.item_code):
			continue

		source_bundled_items = get_source_bundled_items(doc, parent_row)
		if source_bundled_items is not None:
			for bundle_row in merge_split_bundled_items(source_bundled_items):
				update_child_item_row(doc, bundle_row, parent_row, previous_detail_docname=bundle_row.order_bundled_item)
		else:
			bundle_rows = get_product_bundle_items(parent_row.item_code)
			# with no order component to tell them apart, a component's rows are split rows only if the bundle lists it once
			component_count = Counter(get_component_key(d) for d in bundle_rows)
			for bundle_row in bundle_rows:
				split_unlinked = component_count[get_component_key(bundle_row)] == 1
				if bundle_row.type == "Item":
					update_child_item_row(doc, bundle_row, parent_row, split_unlinked=split_unlinked)
				elif bundle_row.type == "Item Group":
					update_child_item_group_row(doc, bundle_row, parent_row, split_unlinked=split_unlinked)

	cleanup_packing_list(doc)


def merge_split_bundled_items(bundled_items):
	"""One row for each component of the order, with the qty of the rows it's split into (one for each warehouse)"""
	merged = {}
	for row in bundled_items:
		key = row.order_bundled_item or row.name
		if key in merged:
			merged[key].qty = flt(flt(merged[key].qty) + flt(row.qty), 6)
		else:
			merged[key] = frappe._dict(row)

	return list(merged.values())


def get_component_key(bundle_row):
	return bundle_row.type, bundle_row.item_code if bundle_row.type == "Item" else bundle_row.item_group


def update_child_item_row(doc, bundle_row, parent_row, previous_detail_docname=None, split_unlinked=False):
	child_rows = get_child_rows(doc, parent_row, lambda d: d.item_code == bundle_row.item_code and (
		not previous_detail_docname or d.previous_detail_docname in (None, "", previous_detail_docname)),
		split_unlinked=split_unlinked)
	update_child_rows(doc, bundle_row, parent_row, child_rows, previous_detail_docname=previous_detail_docname)


def update_child_item_group_row(doc, bundle_row, parent_row, split_unlinked=False):
	child_rows = get_child_rows(doc, parent_row, lambda d: d.item_group == bundle_row.item_group,
		split_unlinked=split_unlinked)
	update_child_rows(doc, bundle_row, parent_row, child_rows)


def get_child_rows(doc, parent_row, is_component, split_unlinked=False):
	"""A component's rows for a bundle row: one, or a row for each warehouse it's delivered from"""
	source_row_names = get_source_row_names(doc, parent_row)
	other_source_row_names = set()
	if doc.is_new():
		for d in doc.get("items"):
			if d is not parent_row and d.item_code == parent_row.item_code:
				other_source_row_names |= get_source_row_names(doc, d)

	child_rows = []
	for d in doc.get("bundled_items"):
		if d.parent_item != parent_row.item_code or not is_component(d):
			continue

		# another row of the bundle lists the same component
		if d.flags.is_updated:
			continue

		if doc.is_new():
			# mapped from another document: the component of another row of the same bundle
			if d.parent_detail_docname in other_source_row_names - source_row_names:
				continue
		else:
			if d.parent_detail_docname != parent_row.name:
				continue

		# split rows share their bundle row and order component
		is_split = bool(d.parent_detail_docname and (d.previous_detail_docname or split_unlinked))
		if child_rows and not (is_split and (d.parent_detail_docname, d.previous_detail_docname or None)
			== (child_rows[0].parent_detail_docname, child_rows[0].previous_detail_docname or None)):
			continue

		child_rows.append(d)
		if not is_split:
			break

	return child_rows


def update_child_rows(doc, bundle_row, parent_row, child_rows, previous_detail_docname=None):
	if not child_rows:
		child_rows.append(doc.append("bundled_items"))

	split_qty = [flt(d.qty) for d in child_rows]
	for child_row in child_rows:
		update_packing_list_item(doc, bundle_row, parent_row, child_row, previous_detail_docname=previous_detail_docname)

	# where the qty is entered, each row keeps its own
	if len(child_rows) > 1 and not child_rows[0].allow_edit_qty:
		set_split_qty(doc, child_rows, split_qty)


def set_split_qty(doc, child_rows, split_qty):
	"""Fills the component's qty row by row: each row keeps its qty until the total is reached, the last row gets the
	rest, and rows past the total are removed"""
	total_qty = flt(child_rows[0].qty)
	remaining_qty = abs(total_qty)
	sign = -1 if total_qty < 0 else 1

	for i, child_row in enumerate(child_rows):
		is_last = i == len(child_rows) - 1
		qty = remaining_qty if is_last else min(abs(split_qty[i]), remaining_qty)
		remaining_qty = flt(remaining_qty - qty, 6)

		if not qty and i:
			doc.remove(child_row)
			continue

		set_child_row_qty(doc, child_row, sign * qty)


def update_packing_list_item(doc, bundle_row, parent_row, child_row, previous_detail_docname=None):
	from erpnext.stock.get_item_details import get_available_qty, get_bin_details

	child_row.type = bundle_row.type
	child_row.parent_item = parent_row.item_code
	child_row.parent_item_name = parent_row.item_name
	# rows are named on save: until then, a row mapped from another document keeps pointing at its source row
	child_row.parent_detail_docname = parent_row.name or child_row.parent_detail_docname
	child_row.previous_detail_docname = previous_detail_docname

	is_from_source = bundle_row.doctype == "Bundled Item"

	if bundle_row.type == "Item":
		child_row.item_code = bundle_row.item_code
		child_row.item_group = None
	elif bundle_row.type == "Item Group":
		child_row.item_group = bundle_row.item_group
		if is_from_source and bundle_row.item_code:
			child_row.item_code = bundle_row.item_code

	child_row.allow_edit_qty = 0 if is_from_source or bundle_row.qty else 1
	child_row.allow_select_item_code = 1 if bundle_row.type == "Item Group" and not is_from_source else 0

	item = frappe.get_cached_doc("Item", child_row.item_code) if child_row.item_code else frappe._dict()

	child_row.item_name = item.item_name
	child_row.uom = item.stock_uom

	child_row.is_stock_item = item.is_stock_item
	child_row.has_batch_no = item.has_batch_no
	child_row.has_serial_no = item.has_serial_no

	if is_from_source:
		qty_per_bundle = flt(bundle_row.qty) / flt(bundle_row.source_bundle_qty) if flt(bundle_row.source_bundle_qty) else 0
		child_row.qty = flt(qty_per_bundle * get_bundle_stock_qty(parent_row), 6)
	elif not child_row.allow_edit_qty:
		child_row.qty = flt(flt(bundle_row.qty) * get_bundle_stock_qty(parent_row), 6)

	set_child_row_qty(doc, child_row, child_row.qty)

	args = doc.get_item_details_child_args(parent_row, doc.get_item_details_parent_args())
	if not child_row.warehouse:
		if parent_row.warehouse:
			child_row.warehouse = parent_row.warehouse
		elif item.is_stock_item:
			child_row.warehouse = get_default_warehouse(item, args, overwrite_warehouse=False)

	if parent_row.get("target_warehouse"):
		child_row.target_warehouse = parent_row.get("target_warehouse")
	else:
		child_row.target_warehouse = None

	bin_details = get_bin_details(child_row.item_code, child_row.warehouse)
	child_row.actual_qty = flt(bin_details.get("actual_qty"))
	child_row.projected_qty = flt(bin_details.get("projected_qty"))
	child_row.available_qty = get_available_qty(child_row.item_code, child_row.warehouse, args)

	child_row.flags.is_updated = True
	child_row.flags.parent_row = parent_row


def set_child_row_qty(doc, child_row, qty):
	child_row.qty = flt(qty, 6)
	child_row.stock_qty = child_row.qty

	if doc.doctype == "Delivery Note" or ((doc.doctype == "Sales Invoice" and doc.update_stock) and doc.docstatus == 1):
		child_row.delivered_qty = child_row.qty


def cleanup_packing_list(doc):
	def sorter(row):
		parent_row = get_parent_row_from_child_row(doc, row) or frappe._dict()
		bundle_row = get_bundle_row_from_child_row(doc, row) or frappe._dict()
		return parent_row.idx or 99999, bundle_row.idx or 99999

	delete_list = []
	for child_row in doc.get("bundled_items"):
		parent_row = get_parent_row_from_child_row(doc, child_row)
		bundle_row = get_bundle_row_from_child_row(doc, child_row)
		if not child_row.parent_item:
			delete_list.append(child_row)
		elif not parent_row or not bundle_row:
			delete_list.append(child_row)

	for child_row in delete_list:
		doc.remove(child_row)

	doc.bundled_items = sorted(doc.get("bundled_items"), key=lambda d: sorter(d))
	for i, child_row in enumerate(doc.get("bundled_items")):
		child_row.flags.is_updated = None
		child_row.idx = i + 1


def get_bundle_row_from_child_row(doc, child_row):
	if not child_row.parent_item:
		return None

	product_bundle = get_product_bundle_from_item_code(child_row.parent_item)
	if product_bundle:
		bundle_doc = frappe.get_cached_doc("Product Bundle", product_bundle)
		parent_row = get_parent_row_from_child_row(doc, child_row)

		bundled_items = get_source_bundled_items(doc, parent_row) if parent_row else None
		if bundled_items is None:
			bundled_items = bundle_doc.get("items")

		for bundle_row in bundled_items:
			if child_row.type == "Item" and bundle_row.item_code == child_row.item_code:
				return bundle_row
			if child_row.type == "Item Group" and bundle_row.item_group == child_row.item_group:
				return bundle_row


def get_parent_row_from_child_row(doc, child_row):
	if not child_row.parent_item:
		return None
	if doc.name and not child_row.parent_detail_docname:
		return None

	for parent_row in doc.get("items"):
		if parent_row.item_code != child_row.parent_item:
			continue

		if doc.name:
			if parent_row.name == child_row.parent_detail_docname:
				return parent_row
		elif child_row.flags.parent_row:
			return child_row.flags.parent_row


@frappe.whitelist()
def get_items_from_product_bundle(bundle_args: str | dict):
	args = frappe.parse_json(bundle_args)

	items = []
	bundled_items = get_product_bundle_items(args["item_code"])
	for item in bundled_items:
		if item.item_code:
			args.update({
				"item_code": item.item_code,
				"qty": flt(args["quantity"]) * flt(item.qty),
			})
			items.append(get_item_details(args))

	return items


def validate_bundled_item_list(doc):
	for parent_row in doc.get("items"):
		validate_bundled_items_for_parent_row(doc, parent_row)


def validate_bundled_items_for_parent_row(doc, parent_row):
	if not is_product_bundle(parent_row.item_code):
		return

	if flt(get_bundle_stock_qty(parent_row), 6) % 1:
		frappe.throw(_("Row #{0}: Qty of Product Bundle {1} must be a whole number").format(
			parent_row.idx, frappe.bold(parent_row.item_code),
		))

	child_rows = [d for d in doc.get("bundled_items")
		if d.parent_detail_docname == parent_row.name and d.parent_item == parent_row.item_code]

	for child_row in child_rows:
		if not child_row.item_code and doc.docstatus == 1:
			frappe.throw(_("Bundled Item Row #{0}: Please select Bundled Item for Parent Item {1} for Item Group {2}").format(
				child_row.idx, frappe.bold(parent_row.item_code), frappe.bold(child_row.item_group),
			))

		if child_row.type == "Item Group" and child_row.item_code and child_row.item_group:
			allowed_item_groups = get_item_group_subtree(child_row.item_group)
			child_item_group = frappe.get_cached_value("Item", child_row.item_code, "item_group")
			if child_item_group not in allowed_item_groups:
				frappe.throw(_("Bundled Item Row #{0}: Bundled Item {1} does not belong to Item Group {2}").format(
					child_row.idx, frappe.bold(child_row.item_code), frappe.bold(child_row.item_group),
				))

		if child_row.allow_edit_qty and child_row.item_code:
			if doc.get("is_return"):
				if flt(child_row.qty) > 0:
					frappe.throw(_("Bundled Item Row #{0}: Bundled Item {1} Qty must be negative for return").format(
						child_row.idx, frappe.bold(child_row.item_code),
					))
			else:
				if flt(child_row.qty) < 0:
					frappe.throw(_("Bundled Item Row #{0}: Bundled Item {1} Qty can not be negative").format(
						child_row.idx, frappe.bold(child_row.item_code),
					))


def get_product_bundle_items(item_code):
	product_bundle = get_product_bundle_from_item_code(item_code)
	if not product_bundle:
		return []

	bundle_doc = frappe.get_cached_doc("Product Bundle", product_bundle)
	return bundle_doc.items


def get_bundle_stock_qty(parent_row):
	return flt(parent_row.qty) * (flt(parent_row.conversion_factor) or 1)


def scale_entered_bundled_items(doc, parent_row, previous_bundle_qty):
	"""Keeps the qty per bundle of components whose qty is entered on the order when the bundle's qty changes"""
	if not flt(previous_bundle_qty):
		return

	for child_row in doc.get("bundled_items"):
		if child_row.parent_detail_docname == parent_row.name and child_row.allow_edit_qty:
			child_row.qty = flt(flt(child_row.qty) / flt(previous_bundle_qty) * get_bundle_stock_qty(parent_row), 6)
			child_row.stock_qty = child_row.qty


def get_source_bundled_items(doc, parent_row):
	"""Bundled Items of the row a bundle row comes from, which set its components' qty per bundle: the row it returns,
	else its Sales Order row. None when there is no such row, and the Product Bundle sets them"""
	if doc.doctype not in RETURN_AGAINST_ROW_FIELDS:
		return None

	return_against_row = parent_row.get(RETURN_AGAINST_ROW_FIELDS[doc.doctype])
	if doc.get("is_return") and doc.get("return_against") and return_against_row:
		# an invoice without Update Stock has no components: a credit note that updates stock takes the order's
		returned_items = get_bundled_items_of_row(doc.doctype, doc.return_against, return_against_row)
		if returned_items:
			return returned_items

	if parent_row.get("sales_order") and parent_row.get("sales_order_item"):
		return get_bundled_items_of_row("Sales Order", parent_row.sales_order, parent_row.sales_order_item)

	return None


def get_source_row_names(doc, parent_row):
	"""Rows a bundle row's components can point at: its own, and on a new document, the row it returns or its Sales
	Order row"""
	names = {parent_row.name, parent_row.get("sales_order_item")}
	if doc.get("is_return") and doc.doctype in RETURN_AGAINST_ROW_FIELDS:
		names.add(parent_row.get(RETURN_AGAINST_ROW_FIELDS[doc.doctype]))

	return names - {None, ""}


def get_bundled_items_of_row(doctype, parent, row_name):
	def generator():
		bundled_item = frappe.qb.DocType("Bundled Item")
		bundle_row = frappe.qb.DocType(f"{doctype} Item")
		rows = (
			frappe.qb.from_(bundled_item)
			.inner_join(bundle_row).on(bundle_row.name == bundled_item.parent_detail_docname)
			.select(bundled_item.star, bundle_row.stock_qty.as_("source_bundle_qty"))
			.where(bundled_item.parenttype == doctype)
			.where(bundled_item.parent == parent)
			.where(bundled_item.parent_detail_docname == row_name)
			.orderby(bundled_item.idx)
		).run(as_dict=True)

		for row in rows:
			row.doctype = "Bundled Item"
			row.order_bundled_item = row.name if doctype == "Sales Order" else row.previous_detail_docname

		return rows

	return frappe.local_cache("get_bundled_items_of_row", (doctype, parent, row_name), generator)


def is_product_bundle(item_code, cache=True):
	return 1 if get_product_bundle_from_item_code(item_code, cache=cache) else 0


def get_product_bundle_from_item_code(item_code, cache=True):
	if not item_code:
		return None

	def generator():
		return frappe.db.get_value("Product Bundle", {"new_item_code": item_code})

	if cache:
		return frappe.local_cache("get_product_bundle_from_item_code", item_code, generator)
	else:
		return generator()


def on_doctype_update():
	frappe.db.add_index("Bundled Item", ["item_code", "warehouse"])
