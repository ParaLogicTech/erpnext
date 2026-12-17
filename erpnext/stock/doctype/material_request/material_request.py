# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

# ERPNext - web based ERP (http://erpnext.com)
# For license information, please see license.txt

import frappe
from crm.crm.utils import get_primary_address
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.utils import ceil, cint, cstr, flt, getdate, new_line_sep, nowdate

from erpnext.accounts.party import render_address
from erpnext.buying.utils import check_on_hold_or_closed_status, validate_for_items
from erpnext.controllers.buying_controller import BuyingController
from erpnext.manufacturing.doctype.work_order.work_order import create_work_order
from erpnext.stock.get_item_details import get_default_bom
from erpnext.stock.stock_balance import get_indented_qty, update_bin_qty

form_grid_templates = {
	"items": "templates/form_grid/material_request_grid.html",
}


class MaterialRequest(BuyingController):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self.status_map = [
			["Draft", None],
			["Pending", "eval:self.order_status == 'To Order' and self.docstatus == 1"],
			["Partially Ordered", "eval:self.per_ordered > 0 and self.order_status == 'To Order' and self.docstatus == 1"],
			["Ordered", "eval:self.order_status == 'Ordered' and self.docstatus == 1"],
			["Partially Received", "eval:self.per_received > 0 and self.receipt_status == 'To Receive' and self.docstatus == 1"],
			["Received", "eval:self.receipt_status == 'Received' and self.docstatus == 1"],
			["Stopped", "eval:self.status == 'Stopped'"],
			["Cancelled", "eval:self.docstatus == 2"],
		]

	def get_feed(self):
		return _("{0}: {1}").format(self.status, self.material_request_type)

	def before_print(self, print_settings=None):
		super().before_print(print_settings)
		self.from_warehouse_name = frappe.get_cached_value("Warehouse", self.from_warehouse, "warehouse_name")

	def validate(self):
		super().validate()

		self.validate_schedule_date()
		self.validate_warehouse()
		self.validate_items_carton_type()
		self.check_for_on_hold_or_closed_status("Sales Order", "sales_order")

		validate_for_items(self)
		self.calculate_totals()

		self.set_completion_status()
		self.set_po_created()
		self.set_status()
		self.set_title()
		self.set_requested_items()
		# self.validate_qty_against_so()
		# NOTE: Since Item BOM and FG quantities are combined, using current data, it cannot be validated
		# Though the creation of Material Request from a Production Plan can be rethought to fix this

	def on_submit(self):
		self.update_requested_qty()
		self.update_requested_qty_in_production_plan()
		self.update_project()
		if self.material_request_type == "Purchase":
			self.validate_budget()

	def before_cancel(self):
		# if MRQ is already closed, no point saving the document
		check_on_hold_or_closed_status(self.doctype, self.name)

	def on_cancel(self):
		self.update_status_on_cancel()
		self.update_requested_qty()
		self.update_requested_qty_in_production_plan()
		self.update_project()

	def set_title(self):
		"""Set title as comma separated list of items"""
		self.title = _("{0} Request").format(self.material_request_type)

	def set_requested_items(self):
		self.requested_items = get_requested_items([d.item_name or d.item_code for d in self.items])

	def postprocess_after_mapping(self, reset_taxes=False):
		self.run_method("set_missing_values")
		self.run_method("sort_items")
		self.run_method("calculate_totals")

	def set_missing_values(self, for_validate=False):
		super().set_missing_values(for_validate)
		self.set_supplier_names()
		self.set_warehouse_address()

	def set_supplier_names(self):
		for d in self.items:
			d.supplier_name = frappe.get_cached_value("Supplier", d.supplier, "supplier_name") if d.supplier else None

	def set_warehouse_address(self):
		self.warehouse_address = (self.warehouse_address or get_primary_address("Warehouse", self.set_warehouse)) if self.set_warehouse else None
		self.address_display = render_address(self.warehouse_address)

		self.source_warehouse_address = (self.source_warehouse_address or get_primary_address("Warehouse", self.from_warehouse)) if self.from_warehouse else None
		self.source_address_display = render_address(self.source_warehouse_address)

	def validate_items(self):
		from erpnext.controllers.buying_controller import validate_item_type
		if self.material_request_type == "Purchase":
			validate_item_type(self, "is_purchase_item", "purchase")

		elif self.material_request_type:
			for d in self.items:
				is_stock_item = frappe.get_cached_value("Item", d.item_code, "is_stock_item")
				if not is_stock_item:
					frappe.throw(_("Row #{0}: Item {1} is not a Stock Item, please select only Stock Items for {2} Request").format(
						d.idx, frappe.bold(d.item_code), self.material_request_type,
					))

	def validate_warehouse(self):
		for d in self.items:
			d.warehouse = d.warehouse or self.set_warehouse

		if self.material_request_type == "Material Transfer":
			for d in self.items:
				if self.from_warehouse and d.warehouse and d.warehouse == self.from_warehouse:
					frappe.throw(_("Row #{0}: Source Warehouse and Target Warehouse cannot be same").format(d.idx))
		else:
			self.from_warehouse = None

		super().validate_warehouse()

	def set_completion_status(self, update=False, update_modified=True):
		data = self.get_completion_data()

		# update values in rows
		for d in self.items:
			d.ordered_qty = flt(data.ordered_qty_map.get(d.name))
			d.received_qty = flt(data.received_qty_map.get(d.name))

			if update:
				d.db_set({
					"ordered_qty": d.ordered_qty,
					"received_qty": d.received_qty,
				}, update_modified=update_modified)

		# update percentage in parent
		self.per_ordered = flt(self.calculate_status_percentage("ordered_qty", "stock_qty", self.items))
		self.per_received = flt(self.calculate_status_percentage("received_qty", "stock_qty", self.items))

		production_within_allowance = (
			self.material_request_type == "Manufacture"
			and self.per_ordered >= 100
			and self.per_received > 0
			and not data.has_work_order_to_produce
		)

		self.order_status = self.get_completion_status("per_ordered", "Order",
			not_applicable=self.status == "Stopped")
		self.receipt_status = self.get_completion_status("per_received", "Receive",
			not_applicable=self.status == "Stopped", within_allowance=production_within_allowance)

		if update:
			self.db_set({
				"per_ordered": self.per_ordered,
				"per_received": self.per_received,
				"order_status": self.order_status,
				"receipt_status": self.receipt_status,
			}, update_modified=update_modified)

	def get_completion_data(self):
		data = frappe._dict()
		data.ordered_qty_map = {}
		data.received_qty_map = {}
		data.has_work_order_to_produce = False

		if self.docstatus == 1:
			row_names = [d.name for d in self.items]

			if row_names:
				if self.material_request_type == "Purchase":
					po_data = frappe.db.sql("""
						select i.material_request_item,
							i.stock_qty as ordered_qty,
							i.received_qty * i.conversion_factor as received_qty
						from `tabPurchase Order Item` i
						inner join `tabPurchase Order` p on p.name = i.parent
						where p.docstatus = 1 and i.material_request_item in %s
					""", [row_names], as_dict=True)

					for d in po_data:
						data.ordered_qty_map.setdefault(d.material_request_item, 0)
						data.ordered_qty_map[d.material_request_item] += d.ordered_qty

						data.received_qty_map.setdefault(d.material_request_item, 0)
						data.received_qty_map[d.material_request_item] += d.received_qty

				elif self.material_request_type in ("Material Issue", "Customer Provided"):
					data.ordered_qty_map = dict(frappe.db.sql("""
						select i.material_request_item, sum(i.stock_qty)
						from `tabStock Entry Detail` i
						inner join `tabStock Entry` p on p.name = i.parent
						where p.docstatus = 1 and i.material_request = %s and i.material_request_item in %s
						group by i.material_request_item
					""", [self.name, row_names]))

					data.received_qty_map = data.ordered_qty_map

				elif self.material_request_type == "Material Transfer":
					ste_data = frappe.db.sql("""
						select
							i.material_request_item,
							sum(if(p.purpose in ('Material Transfer', 'Send to Warehouse'), i.stock_qty, 0)) as sent_qty,
							sum(if(p.purpose in ('Material Transfer', 'Receive at Warehouse'), i.stock_qty, 0)) as received_qty
						from `tabStock Entry Detail` i
						inner join `tabStock Entry` p on p.name = i.parent
						where p.docstatus = 1 and i.material_request = %s and i.material_request_item in %s
						group by i.material_request_item
					""", [self.name, row_names], as_dict=True)

					for d in ste_data:
						data.ordered_qty_map.setdefault(d.material_request_item, 0)
						data.received_qty_map.setdefault(d.material_request_item, 0)

						data.ordered_qty_map[d.material_request_item] += d.sent_qty
						data.received_qty_map[d.material_request_item] += d.received_qty

				elif self.material_request_type == "Manufacture":
					wo_data = frappe.db.sql("""
						select
							p.material_request_item,
							p.qty as ordered_qty,
							p.completed_qty as received_qty,
							p.production_status,
							p.subcontracting_status
						from `tabWork Order` p
						where p.docstatus = 1 and p.material_request_item in %s
					""", [row_names], as_dict=1)

					for d in wo_data:
						data.ordered_qty_map.setdefault(d.material_request_item, 0)
						data.ordered_qty_map[d.material_request_item] += d.ordered_qty

						data.received_qty_map.setdefault(d.material_request_item, 0)
						data.received_qty_map[d.material_request_item] += d.received_qty

						if d.production_status == "To Produce" or d.subcontracting_status == "To Receive":
							data.has_work_order_to_produce = True

		return data

	def validate_ordered_qty(self, from_doctype=None, row_names=None):
		self.validate_completed_qty("ordered_qty", "stock_qty", self.items,
			allowance_type=None, from_doctype=from_doctype, row_names=row_names)

	def set_po_created(self, update=False, update_modified=True):
		prev_po_created = cint(self.po_created)

		po_exists = frappe.db.exists("Purchase Order Item", {
			"material_request": self.name,
			"docstatus": ["<", 2],
		})

		self.po_created = 1 if po_exists else 0

		if update and self.po_created != prev_po_created:
			self.db_set("po_created", self.po_created, update_modified=update_modified)

	def check_modified_date(self):
		mod_db = frappe.db.sql("""select modified from `tabMaterial Request` where name = %s""",
			self.name)
		date_diff = frappe.db.sql("select TIMEDIFF(%s, %s)", (mod_db[0][0], cstr(self.modified)))

		if date_diff and date_diff[0][0]:
			frappe.throw(_("{0} {1} has been modified. Please refresh.").format(_(self.doctype), self.name))

	def update_status(self, status):
		self.check_modified_date()
		self.status_can_change(status)
		self.set_status(status=status)
		self.set_completion_status(update=True)
		self.set_status(update=True, status=status)
		self.update_requested_qty()
		self.update_project()

	def status_can_change(self, status):
		"""
		validates that `status` is acceptable for the present controller status
		and throws an Exception if otherwise.
		"""
		if self.status and self.status == "Cancelled":
			# cancelled documents cannot change
			if status != self.status:
				frappe.throw(
					_("{0} {1} is cancelled so the action cannot be completed").
						format(_(self.doctype), self.name),
					frappe.InvalidStatusError,
				)

		elif self.status and self.status == "Draft":
			# draft document to pending only
			if status != "Pending":
				frappe.throw(
					_("{0} {1} has not been submitted so the action cannot be completed").
						format(_(self.doctype), self.name),
					frappe.InvalidStatusError,
				)

	def has_stock_work_to_do(self):
		return self.order_status == "To Order"

	def update_requested_qty(self, mr_item_rows=None):
		"""update requested qty (before ordered_qty is updated)"""
		no_partial_indent = frappe.get_cached_value("Stock Settings", None, "no_partial_indent")

		item_wh_list = []
		for d in self.get("items"):
			is_stock_item = frappe.db.get_value("Item", d.item_code, "is_stock_item", cache=1)
			if not is_stock_item or (mr_item_rows and d.name not in mr_item_rows and not no_partial_indent):
				continue

			# a transfer request is also requested out of its source warehouse
			warehouses = [d.warehouse]
			if self.material_request_type == "Material Transfer":
				warehouses.append(self.from_warehouse)

			for warehouse in warehouses:
				if warehouse and [d.item_code, warehouse] not in item_wh_list:
					item_wh_list.append([d.item_code, warehouse])

		for item_code, warehouse in item_wh_list:
			update_bin_qty(item_code, warehouse, {
				"indented_qty": get_indented_qty(item_code, warehouse),
			})

	def update_requested_qty_in_production_plan(self):
		production_plans = []
		for d in self.get("items"):
			if d.production_plan and d.material_request_plan_item:
				qty = d.qty if self.docstatus == 1 else 0
				frappe.db.set_value("Material Request Plan Item",
					d.material_request_plan_item, "requested_qty", qty)

				if d.production_plan not in production_plans:
					production_plans.append(d.production_plan)

		for production_plan in production_plans:
			doc = frappe.get_doc("Production Plan", production_plan)
			doc.set_status()
			doc.db_set("status", doc.status)

	def update_project(self):
		if self.project and self.material_request_type in ("Material Issue", "Purchase", "Material Transfer", "Customer Provided"):
			doc = frappe.get_doc("Project", self.project)

			doc.validate_project_status_for_transaction(self)
			if self.docstatus == 1:
				doc.validate_for_transaction(self)

			has_service_template = [d for d in self.items if d.service_template_detail]
			if has_service_template:
				doc.set_service_template_has_transaction(update=True)

			if self.material_request_type == "Material Issue":
				doc.set_billing_and_delivery_status(update=True)
			elif self.material_request_type in ("Purchase", "Material Transfer", "Customer Provided"):
				doc.set_procurement_status(update=True)

			doc.set_status(update=True, from_doctype=self.doctype, action=self.get("_action"))
			doc.notify_update()

	def validate_qty_against_so(self):
		so_items = {}  # Format --> {'SO/00001': {'Item/001': 120, 'Item/002': 24}}
		for d in self.get("items"):
			if d.sales_order:
				if d.sales_order not in so_items:
					so_items[d.sales_order] = {d.item_code: flt(d.qty)}
				else:
					if d.item_code not in so_items[d.sales_order]:
						so_items[d.sales_order][d.item_code] = flt(d.qty)
					else:
						so_items[d.sales_order][d.item_code] += flt(d.qty)

		for so_no in so_items.keys():
			for item in so_items[so_no].keys():
				already_indented = frappe.db.sql("""select sum(qty)
					from `tabMaterial Request Item`
					where item_code = %s and sales_order = %s and
					docstatus = 1 and parent != %s""", (item, so_no, self.name))
				already_indented = (already_indented and flt(already_indented[0][0])) or 0

				actual_so_qty = frappe.db.sql("""select sum(stock_qty) from `tabSales Order Item`
					where parent = %s and item_code = %s and docstatus = 1""", (so_no, item))
				actual_so_qty = (actual_so_qty and flt(actual_so_qty[0][0])) or 0

				if actual_so_qty and (flt(so_items[so_no][item]) + already_indented > actual_so_qty):
					frappe.throw(_("Material Request of maximum {0} can be made for Item {1} against Sales Order {2}").format(actual_so_qty - already_indented, item, so_no))

	def calculate_totals(self):
		self.total_qty = 0
		self.total_alt_uom_qty = 0
		self.total_net_weight = 0
		if self.meta.has_field("total_stock_qty"):
			self.total_stock_qty = 0
		if self.meta.has_field("total_carton_qty"):
			self.total_carton_qty = 0
		if self.meta.has_field("total_pallet_qty"):
			self.total_pallet_qty = 0
		if self.meta.has_field("total_gross_weight"):
			self.total_gross_weight = 0.0

		for d in self.items:
			self.round_floats_in(d, excluding=["net_weight_per_unit", "gross_weight_per_unit"])

			d.stock_qty = flt(d.qty * flt(d.conversion_factor), 6)
			d.alt_uom_size = d.alt_uom_size if d.alt_uom else 1.0
			d.alt_uom_qty = flt(d.stock_qty * d.alt_uom_size, d.precision("alt_uom_qty"))
			d.net_weight = flt(flt(d.net_weight_per_unit) * flt(d.stock_qty), d.precision("net_weight"))

			d.amount = flt(d.rate * d.qty, d.precision("amount"))

			# Carton and Pallet
			if d.meta.has_field("carton_qty"):
				d.qty_per_carton = flt(d.qty_per_carton)
				d.carton_qty = ceil(d.stock_qty / d.qty_per_carton) if d.qty_per_carton else 0
				if d.meta.has_field("carton_tare_weight"):
					d.carton_tare_weight = flt(d.tare_weight_per_carton) * flt(d.carton_qty)

				if d.meta.has_field("pallet_qty"):
					d.carton_per_pallet = cint(d.carton_per_pallet)
					d.pallet_qty = d.carton_qty / d.carton_per_pallet if d.carton_per_pallet else 0
					if d.meta.has_field("pallet_tare_weight"):
						d.pallet_tare_weight = flt(d.tare_weight_per_pallet) * flt(d.pallet_qty)

			# Gross Weight
			if d.meta.has_field("gross_weight") and d.meta.has_field("gross_weight_per_unit"):
				d.gross_weight = flt(d.gross_weight_per_unit) * flt(d.stock_qty)
				if d.meta.has_field("carton_tare_weight"):
					d.gross_weight += flt(d.carton_tare_weight)
				if d.meta.has_field("pallet_tare_weight"):
					d.gross_weight += flt(d.pallet_tare_weight)

				d.gross_weight = flt(d.gross_weight, d.precision("gross_weight"))

			self.total_qty += d.qty
			self.total_alt_uom_qty += d.alt_uom_qty
			self.total_net_weight += d.net_weight

			if self.meta.has_field("total_stock_qty") and d.meta.has_field("stock_qty"):
				self.total_stock_qty += d.stock_qty
			if self.meta.has_field("total_carton_qty") and d.meta.has_field("carton_qty"):
				self.total_carton_qty += d.carton_qty
			if self.meta.has_field("total_pallet_qty") and d.meta.has_field("pallet_qty"):
				self.total_pallet_qty += d.pallet_qty
			if self.meta.has_field("total_gross_weight") and d.meta.has_field("gross_weight"):
				self.total_gross_weight += d.gross_weight

		self.round_floats_in(self, [
			"total_qty", "total_alt_uom_qty", "total_net_weight",
		])
		if self.meta.has_field("total_gross_weight"):
			self.round_floats_in(self, ["total_gross_weight"])
		if self.meta.has_field("total_pallet_qty"):
			self.round_floats_in(self, ["total_pallet_qty"])

	@frappe.whitelist()
	def get_bom_items(
		self,
		bom: str,
		company: str,
		qty: float = 1,
		fetch_exploded: bool = True,
		warehouse: str | None = None,
	):
		from erpnext.manufacturing.doctype.bom.bom import get_bom_items

		frappe.has_permission("BOM", "read", bom, throw=True)
		items = get_bom_items(bom, company, qty=qty, fetch_exploded=fetch_exploded)
		for d in items:
			d.warehouse = warehouse or self.set_warehouse or d.source_warehouse
			self.append("items", d)

		self.set_missing_item_details(for_validate=True)
		self.calculate_totals()

	@frappe.whitelist()
	def round_up_qty(self):
		for d in self.items:
			d.qty = ceil(flt(d.qty))

		self.set_missing_item_details(for_validate=True)
		self.calculate_totals()


def get_requested_items(item_names):
	"""The distinct item names in row order, shortened to fit a Data field, to show in lists"""
	requested_items = ", ".join(dict.fromkeys(d for d in item_names if d))
	if len(requested_items) > 140:
		requested_items = requested_items[:137] + "..."

	return requested_items


def set_missing_values(source_doc, target_doc):
	if target_doc.meta.has_field("schedule_date") and getdate(target_doc.schedule_date) < getdate(nowdate()):
		target_doc.schedule_date = None

	target_doc.run_method("postprocess_after_mapping")


def update_item(obj, target, source_parent, target_parent):
	target.conversion_factor = obj.conversion_factor
	# What's left; a ticked row that's fully ordered comes in as 0, for the buyer to enter
	remaining_qty = max(flt(obj.stock_qty) - flt(obj.ordered_qty), 0)
	target.qty = remaining_qty / target.conversion_factor if target.conversion_factor else 0
	target.stock_qty = flt(target.qty * target.conversion_factor, 6)
	if getdate(target.schedule_date) < getdate(nowdate()):
		target.schedule_date = None


@frappe.whitelist()
def update_status(name: str, status: str):
	material_request = frappe.get_doc("Material Request", name)
	material_request.check_permission("write")
	material_request.run_method("update_status", status)


@frappe.whitelist()
def make_purchase_order(
	source_name: str,
	target_doc: str | Document | None = None,
	args: dict | str | None = None,
):
	"""A Purchase Order for the request's rows still to order, or for the rows ticked on the form even when they're
	fully ordered. The rows can be narrowed by their supplier, with args (from the form, the mapper's
	frappe.flags.args):
	- supplier: only that supplier's rows, plus the rows without a supplier when include_without_supplier is set
	- without_supplier: only the rows without a supplier"""
	args = frappe._dict((frappe.parse_json(args) if args is not None else frappe.flags.args) or {})
	ticked_rows = set((frappe.flags.selected_children or {}).get("items") or [])
	is_new_order = not target_doc

	def postprocess(source, target_doc):
		# The supplier the rows were picked for, else the one all mapped rows have (rows without one count as another),
		# else none: the rows carry their suppliers, so the first item's default supplier would be a guess
		if not target_doc.supplier:
			mapped_rows = {d.material_request_item for d in target_doc.items if d.material_request == source.name}
			mapped_suppliers = {cstr(d.supplier) for d in source.items if d.name in mapped_rows}
			if args.supplier:
				target_doc.supplier = args.supplier
			elif len(mapped_suppliers) == 1:
				target_doc.supplier = mapped_suppliers.pop() or None

		target_doc.flags.ignore_supplier_from_item_default = True
		set_missing_values(source, target_doc)

	def matches_supplier_filter(row):
		if cint(args.without_supplier):
			return not row.supplier
		if args.supplier:
			return row.supplier == args.supplier or bool(cint(args.include_without_supplier) and not row.supplier)
		return True

	def item_condition(source, source_parent, target_parent):
		if source.name in [d.material_request_item for d in target_parent.get("items") if d.material_request_item]:
			return False
		if not matches_supplier_filter(source):
			return False

		return source.name in ticked_rows or flt(source.ordered_qty) < flt(source.stock_qty)

	doclist = get_mapped_doc("Material Request", source_name, {
		"Material Request": {
			"doctype": "Purchase Order",
			"validation": {
				"docstatus": ["=", 1],
				"material_request_type": ["=", "Purchase"],
			},
			"field_map": [
				["schedule_date", "schedule_date"],
			],
		},
		"Material Request Item": {
			"doctype": "Purchase Order Item",
			"field_map": [
				["name", "material_request_item"],
				["parent", "material_request"],
				["stock_uom", "stock_uom"],
				["uom", "uom"],
				["sales_order", "sales_order"],
				["sales_order_item", "sales_order_item"],
				["schedule_date", "schedule_date"],
			],
			"postprocess": update_item,
			"condition": item_condition,
		},
	}, target_doc, postprocess)

	# Get Items From on an order says so by itself when nothing came in
	if is_new_order and not doclist.items:
		if args.supplier:
			frappe.throw(_("Nothing left to order for Supplier {0} in {1}").format(frappe.bold(args.supplier), source_name))
		frappe.throw(_("Nothing left to order in {0}").format(source_name))

	return doclist


@frappe.whitelist()
def make_request_for_quotation(source_name: str, target_doc: str | Document | None = None):
	doclist = get_mapped_doc("Material Request", source_name, {
		"Material Request": {
			"doctype": "Request for Quotation",
			"validation": {
				"docstatus": ["=", 1],
				"material_request_type": ["=", "Purchase"],
			},
		},
		"Material Request Item": {
			"doctype": "Request for Quotation Item",
			"field_map": [
				["name", "material_request_item"],
				["parent", "material_request"],
				["uom", "uom"],
			],
		},
	}, target_doc)

	return doclist


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_material_requests_to_order(
	doctype: str,
	txt: str,
	searchfield: str,
	start: int,
	page_len: int,
	filters: dict | None,
	as_dict: bool = False,
	**kwargs,
):
	"""Submitted Material Requests still to order, for a Purchase Order's Get Items From. The caller adds filters such
	as company and type. With a supplier, only the requests with rows for that supplier, or without a supplier when
	include_without_supplier is set"""
	filters = frappe._dict(filters or {})
	supplier = filters.pop("supplier", None)
	include_without_supplier = cint(filters.pop("include_without_supplier", 0))

	filters.update({
		"docstatus": 1,
		"status": ["!=", "Stopped"],
		"order_status": "To Order",
	})

	or_filters = []
	if supplier:
		or_filters.append(["Material Request Item", "supplier", "=", supplier])
		if include_without_supplier:
			or_filters.append(["Material Request Item", "supplier", "is", "not set"])
	if txt:
		filters["name"] = ["like", f"%{txt}%"]

	return frappe.get_list("Material Request", filters=filters, or_filters=or_filters,
		fields=["name", "project", "transaction_date", "requested_items"], distinct=True,
		order_by="`tabMaterial Request`.transaction_date desc, `tabMaterial Request`.creation desc",
		limit_start=start, limit_page_length=page_len, as_list=not as_dict)


@frappe.whitelist()
def make_supplier_quotation(source_name: str, target_doc: str | Document | None = None):
	def postprocess(source, target_doc):
		set_missing_values(source, target_doc)

	doclist = get_mapped_doc("Material Request", source_name, {
		"Material Request": {
			"doctype": "Supplier Quotation",
			"validation": {
				"docstatus": ["=", 1],
				"material_request_type": ["=", "Purchase"],
			},
		},
		"Material Request Item": {
			"doctype": "Supplier Quotation Item",
			"field_map": {
				"name": "material_request_item",
				"parent": "material_request",
				"sales_order": "sales_order",
			},
		},
	}, target_doc, postprocess)

	return doclist


@frappe.whitelist()
def make_stock_entry(source_name: str, target_doc: str | Document | None = None):
	def item_condition(source, source_parent, target_parent):
		if source.name in [d.material_request_item for d in target_parent.get("items") if d.material_request_item]:
			return False

		return get_pending_stock_qty(source) > 0

	def update_item(source, target, source_parent, target_parent):
		target.qty = get_pending_stock_qty(source) / (flt(source.conversion_factor) or 1)

		if source_parent.material_request_type == "Material Transfer":
			target.t_warehouse = source.warehouse
			target.s_warehouse = source_parent.from_warehouse
		elif source_parent.material_request_type == "Customer Provided":
			target.t_warehouse = source.warehouse
		else:
			target.s_warehouse = source.warehouse

		if source_parent.material_request_type == "Customer Provided":
			target.allow_zero_valuation_rate = 1

	def postprocess(source, target):
		if source.job_card:
			target.purpose = "Material Transfer for Manufacture"
		elif source.material_request_type == "Customer Provided":
			target.purpose = "Material Receipt"
		elif source.material_request_type == "Material Transfer":
			use_material_request_git = frappe.get_cached_value("Stock Settings", None, "use_material_request_git")
			target.purpose = "Send to Warehouse" if use_material_request_git else "Material Transfer"
		else:
			target.purpose = source.material_request_type

		if source.material_request_type == "Material Transfer":
			target.to_warehouse = source.set_warehouse
			target.from_warehouse = source.from_warehouse
		elif source.material_request_type == "Customer Provided":
			target.to_warehouse = source.set_warehouse
		else:
			target.from_warehouse = source.set_warehouse

		# A send belongs to the branch the stock leaves, not the requesting branch
		if target.purpose == "Send to Warehouse" and target.from_warehouse:
			target.branch = frappe.db.get_value("Warehouse", target.from_warehouse, "branch") or target.branch

		target.set_stock_entry_type()
		target.set_job_card_data()
		target.run_method("postprocess_after_mapping")

	doclist = get_mapped_doc("Material Request", source_name, {
		"Material Request": {
			"doctype": "Stock Entry",
			"validation": {
				"docstatus": ["=", 1],
				"material_request_type": ["in", ["Material Transfer", "Material Issue", "Customer Provided"]],
			},
		},
		"Material Request Item": {
			"doctype": "Stock Entry Detail",
			"field_map": {
				"name": "material_request_item",
				"parent": "material_request",
				"stock_uom": "stock_uom",
				"uom": "uom",
			},
			"field_no_map": ["expense_account"],
			"postprocess": update_item,
			"condition": item_condition,
		},
	}, target_doc, postprocess)

	return doclist


@frappe.whitelist()
def raise_work_orders(material_request: str):
	mreq = frappe.get_doc("Material Request", material_request)
	mreq.check_permission("read")
	errors = []
	work_orders = []

	for d in mreq.items:
		balance_qty = flt(flt(d.stock_qty) - flt(d.ordered_qty), d.precision("stock_qty"))
		if balance_qty <= 0:
			continue

		default_bom = get_default_bom(d.item_code, project=mreq.project)
		if not default_bom:
			errors.append(_("Row {0}: Bill of Materials not found for the Item {1}").format(
				d.idx, frappe.bold(d.item_code),
			))
			continue

		wo_args = frappe._dict({
			"item_code": d.item_code,
			"item_name": d.item_name,
			"bom_no": default_bom,
			"carton_type": d.get("carton_type"),
			"warehouse": d.warehouse,
			"production_qty": balance_qty,

			"company": mreq.get("company"),
			"project": mreq.get("project"),
			"cost_center": mreq.get("cost_center"),
			"customer": mreq.customer,
			"customer_name": mreq.customer_name,
			"schedule_date": d.schedule_date,

			"material_request": mreq.name,
			"material_request_item": d.name,
			"order_line_no": d.idx,
			"sales_order": d.sales_order,
			"sales_order_item": d.sales_order_item,
		})

		work_order = create_work_order(wo_args, company=mreq.company)
		work_orders.append(work_order.name)

	if errors:
		frappe.throw(_("The following Work Order could not be created:") + "\n" + new_line_sep(errors))

	if work_orders:
		message = [frappe.utils.get_link_to_form("Work Order", wo, target="_blank") for wo in work_orders]
		frappe.msgprint(_("The following Work Orders were created:") + "\n" + new_line_sep(message))

	return work_orders


@frappe.whitelist()
def make_purchase_request(source_name: str, target_doc: str | Document | None = None):
	return make_procurement_request(source_name, target_doc, material_request_type="Purchase")


@frappe.whitelist()
def make_transfer_request(source_name: str, target_doc: str | Document | None = None):
	return make_procurement_request(source_name, target_doc, material_request_type="Material Transfer")


@frappe.whitelist()
def make_procurement_request(
	source_name: str,
	target_doc: str | Document | None = None,
	material_request_type: str | None = None,
):
	def item_condition(source, source_parent, target_parent):
		if source.name in [d.material_request_item for d in target_parent.get("items") if d.material_request_item]:
			return False

		return True

	def update_item(source, target, source_parent, target_parent):
		pass

	def postprocess(source, target):
		target.material_request_type = material_request_type
		set_missing_values(source, target)

	doc = get_mapped_doc("Material Request", source_name, {
		"Material Request": {
			"doctype": "Material Request",
			"validation": {
				"docstatus": ["=", 1],
			},
		},
		"Material Request Item": {
			"doctype": "Material Request Item",
			"field_map": {
				"name": "material_request_item",
				"parent": "material_request",
			},
			"condition": item_condition,
			"postprocess": update_item,
		},
	}, target_doc, postprocess)

	return doc


@frappe.whitelist()
def create_pick_list(source_name: str, target_doc: str | Document | None = None):
	def item_condition(source, source_parent, target_parent):
		if source.name in [d.material_request_item for d in target_parent.get("locations") or [] if d.material_request_item]:
			return False

		return get_pending_stock_qty(source) > 0

	def update_item(source, target, source_parent, target_parent):
		target.qty = get_pending_stock_qty(source) / (flt(source.conversion_factor) or 1)

	doc = get_mapped_doc("Material Request", source_name, {
		"Material Request": {
			"doctype": "Pick List",
			"field_map": {
				"name": "material_request",
				"material_request_type": "purpose",
			},
			"validation": {
				"docstatus": ["=", 1],
			},
		},
		"Material Request Item": {
			"doctype": "Pick List Item",
			"field_map": {
				"name": "material_request_item",
				"parent": "material_request",
			},
			"postprocess": update_item,
			"condition": item_condition,
		},
	}, target_doc)

	doc.run_method("postprocess_after_mapping")

	return doc


def get_pending_stock_qty(mr_item):
	return max(flt(mr_item.stock_qty) - flt(mr_item.ordered_qty), 0)
