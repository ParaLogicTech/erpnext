# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from collections import OrderedDict

import frappe
from frappe import _
from frappe.desk.reportview import get_match_cond
from frappe.model.document import Document
from frappe.model.mapper import map_child_doc
from frappe.utils import cint, cstr, floor, flt, today

import erpnext
from erpnext.manufacturing.doctype.work_order.work_order import get_stock_entry_for_work_order
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note as make_delivery_note_from_sales_order
from erpnext.selling.doctype.sales_order.sales_order import postprocess_delivery_note
from erpnext.stock.doctype.batch.batch import get_available_batches, get_preferred_batches
from erpnext.stock.doctype.material_request.material_request import (
	make_stock_entry as make_stock_entry_from_material_request,
)
from erpnext.stock.get_item_details import get_conversion_factor
from erpnext.stock.utils import (
	STOCK_TYPES_NOT_ALLOWED,
	InvalidWarehouseStockType,
	validate_warehouse_stock_type,
)
from erpnext.utilities.transaction_base import validate_uom_is_convertible

# TODO: Prioritize SO or WO group warehouse


class PickList(Document):
	def onload(self):
		if self.parent_warehouse:
			self.set_onload("parent_warehouse_stock_type",
				frappe.get_cached_value("Warehouse", self.parent_warehouse, "stock_type"))

	def validate(self):
		validate_uom_is_convertible(self, items_table_field="locations")
		self.validate_sales_orders()
		self.set_stock_qty()
		if self.pick_manually:
			self.validate_warehouse_stock_types()
			self.validate_picked_stock()

		self.set_title()

	def validate_sales_orders(self):
		sales_orders = list(dict.fromkeys(d.sales_order for d in self.get("locations") if d.sales_order))
		if not sales_orders:
			return

		orders = frappe.get_all("Sales Order", filters={"name": ["in", sales_orders]}, fields=["name", "customer", "project"])
		for fieldname in ("customer", "project"):
			label = _(self.meta.get_label(fieldname))
			orders_by_value = {}
			for order in orders:
				orders_by_value.setdefault(cstr(order.get(fieldname)), []).append(order.name)

			if len(orders_by_value) > 1:
				frappe.throw(_("All Sales Orders on a Pick List must have the same {0}: {1}").format(label, ", ".join(
					"{0} ({1})".format(frappe.bold(names[0]), value or _("none")) for value, names in orders_by_value.items())))

			value = next(iter(orders_by_value))
			if value != cstr(self.get(fieldname)):
				frappe.throw(_("The Sales Orders have {0} {1}, but the Pick List has {2}").format(
					label, frappe.bold(value or _("none")), frappe.bold(self.get(fieldname) or _("none"))))

	def set_title(self):
		self.title = get_pick_list_title(self)

	def before_save(self):
		# without a mandatory Parent Warehouse, the mandatory check stops the save
		if not self.pick_manually and not self.is_parent_warehouse_missing():
			self.set_item_locations()

	def is_parent_warehouse_missing(self):
		return not self.parent_warehouse and self.meta.get_field("parent_warehouse").reqd

	def set_stock_qty(self):
		for item in self.get("locations"):
			if not flt(item.conversion_factor):
				frappe.throw(_("Row {0}: UOM Conversion Factor is mandatory").format(item.idx))

			item.stock_qty = flt(flt(item.qty) * flt(item.conversion_factor), 6)
			item.stock_picked_qty = flt(flt(item.picked_qty) * flt(item.conversion_factor), 6)

	def validate_warehouse_stock_types(self):
		picks_rejected_stock = self.picks_rejected_stock()
		for warehouse in {d.warehouse for d in self.get("locations") if d.warehouse}:
			validate_warehouse_stock_type(warehouse, self.get_stock_type_purpose(), self.doctype)

			stock_type = frappe.get_cached_value("Warehouse", warehouse, "stock_type")
			if stock_type == "Rejected" and not picks_rejected_stock:
				frappe.throw(_("Warehouse {0} has Stock Type Rejected, which can only be picked under a Parent Warehouse "
					"with Stock Type Rejected").format(frappe.get_desk_link("Warehouse", warehouse)), InvalidWarehouseStockType)

	def get_stock_type_purpose(self):
		return "selling" if self.purpose == "Delivery" else "picking"

	def picks_rejected_stock(self):
		if not self.parent_warehouse:
			return False

		return frappe.get_cached_value("Warehouse", self.parent_warehouse, "stock_type") == "Rejected"

	def validate_picked_stock(self):
		picked_stock_qty = {}
		for row in self.get("locations"):
			if not row.stock_picked_qty:
				continue

			if not row.warehouse:
				frappe.throw(_("Row {0}: Warehouse is required").format(row.idx))

			key = (row.item_code, row.warehouse, row.batch_no)
			picked_stock_qty[key] = flt(picked_stock_qty.get(key, 0) + row.stock_picked_qty, 6)

		for (item_code, warehouse, batch_no), stock_qty in picked_stock_qty.items():
			if batch_no:
				available_qty = get_unpacked_batch_qty(item_code, batch_no, warehouse)
			else:
				bin_qty = frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse},
					["actual_qty", "packed_qty"], as_dict=True)
				available_qty = flt(flt(bin_qty.actual_qty) - flt(bin_qty.packed_qty), 6) if bin_qty else 0

			if stock_qty > available_qty:
				frappe.throw(_("Picked qty {0} of {1} is more than the {2} available in {3}").format(
					stock_qty, frappe.bold(batch_no or item_code), available_qty, frappe.bold(warehouse)))

	def before_submit(self):
		if not any(item.stock_picked_qty for item in self.locations):
			frappe.throw(_("Pick at least one item before submitting"))

		for item in self.locations:
			if not item.stock_picked_qty:
				continue
			if not frappe.get_cached_value("Item", item.item_code, "has_serial_no"):
				continue
			if not item.serial_no:
				frappe.throw(_("Row #{0}: {1} does not have any available serial numbers in {2}".format(
					frappe.bold(item.idx), frappe.bold(item.item_code), frappe.bold(item.warehouse))))
			if len(item.serial_no.split("\n")) == item.stock_picked_qty:
				continue
			frappe.throw(_("For item {0} at row {1}, count of serial numbers does not match with the picked quantity")
				.format(frappe.bold(item.item_code), frappe.bold(item.idx)))

	def before_print(self, print_settings=None):
		self.company_address_doc = erpnext.get_company_address_doc(self)

	def postprocess_after_mapping(self):
		self.validate_sales_orders()
		if not self.pick_manually:
			self.set_item_locations()

	@frappe.whitelist()
	def set_item_locations(self, save: bool = False):
		self.set_stock_qty()
		# submitted pick lists can predate a mandatory Parent Warehouse, and pick from all warehouses
		if self.docstatus == 0 and self.is_parent_warehouse_missing():
			# mapped rows can carry the source's warehouse: nothing is picked yet
			for row in self.get("locations"):
				if not row.stock_picked_qty:
					row.update({"warehouse": None, "batch_no": None, "serial_no": None})

			frappe.msgprint(_("Select a Parent Warehouse to pick the item locations"), alert=True, indicator="orange")
			return

		items = self.aggregate_item_qty()
		self.item_location_map = frappe._dict()

		from_warehouses = self.get_warehouses_to_pick_from()

		# reset
		self.set("locations", [])
		for item_row in items:
			item_code = item_row.item_code

			self.item_location_map.setdefault(item_code,
				get_available_item_locations(item_code, from_warehouses, self.item_count_map.get(item_code), self.company))

			locations = get_items_with_location_and_quantity(item_row, self.item_location_map,
				can_pick=self.get_location_check(item_row), priority=self.get_location_priority(item_row))

			item_row.idx = None
			item_row.name = None

			for row in locations:
				row.update({
					"picked_qty": row.qty,
					"stock_picked_qty": row.stock_qty,
				})

				location = item_row.as_dict()
				location.update(row)
				self.append("locations", location)

			# what couldn't be picked stays as an unpicked row, to be picked when stock arrives
			unpicked_stock_qty = flt(flt(item_row.stock_qty) - sum(flt(row.stock_qty) for row in locations), 6)
			if unpicked_stock_qty > 0:
				location = item_row.as_dict()
				location.update({
					"qty": unpicked_stock_qty / (flt(item_row.conversion_factor) or 1),
					"stock_qty": unpicked_stock_qty,
					"picked_qty": 0,
					"stock_picked_qty": 0,
					"warehouse": None,
					"batch_no": None,
					"serial_no": None,
				})
				self.append("locations", location)

		if save:
			if self.docstatus == 1:
				# only the locations change: fields made mandatory after the submit can't be filled in
				self.flags.ignore_mandatory = True
			self.save()

	def get_warehouses_to_pick_from(self):
		stock_types_not_allowed = STOCK_TYPES_NOT_ALLOWED[self.get_stock_type_purpose()]
		# rejected stock is picked only under a Rejected Parent Warehouse
		if not self.picks_rejected_stock():
			stock_types_not_allowed = stock_types_not_allowed + ["Rejected"]

		filters = {
			"company": self.company,
			"is_group": 0,
			"stock_type": ["not in", stock_types_not_allowed],
		}
		if self.parent_warehouse:
			lft, rgt = frappe.db.get_value("Warehouse", self.parent_warehouse, ["lft", "rgt"])
			filters.update({"lft": [">", lft], "rgt": ["<", rgt]})

		# a transfer can take stock from another branch
		if self.branch and self.purpose == "Delivery":
			filters["branch"] = ["in", [self.branch, ""]]

		return frappe.get_all("Warehouse", filters=filters, pluck="name")

	def get_location_check(self, row):
		target_warehouse = self.get_target_warehouse(row)

		def can_pick(location):
			if location.warehouse == target_warehouse:
				return False

			# reserved serial nos are delivered only to their customer and Sales Order
			if location.is_reserved and self.purpose == "Delivery":
				if not location.reserved_customer or location.reserved_customer != self.customer:
					return False
				if location.sales_order and location.sales_order != row.sales_order:
					return False

			return True

		return can_pick

	def get_location_priority(self, row):
		"""Delivery: the order's reserved serial nos, then the customer's, then the rest. Others: reserved last"""
		def priority(location):
			if self.purpose != "Delivery":
				return cint(location.is_reserved)
			if location.is_reserved and location.sales_order and location.sales_order == row.sales_order:
				return 0
			return 1 if location.is_reserved else 2

		return priority

	def get_target_warehouse(self, row):
		"""The warehouse a transfer moves the row's stock to, which it can't be picked from"""
		if row.material_request_item:
			return frappe.db.get_value("Material Request Item", row.material_request_item, "warehouse", cache=True)

		if self.work_order:
			skip_transfer, wip_warehouse = frappe.db.get_value("Work Order", self.work_order,
				["skip_transfer", "wip_warehouse"], cache=True)
			if not skip_transfer:
				return wip_warehouse

	def aggregate_item_qty(self):
		locations = self.get("locations")
		self.item_count_map = {}
		# aggregate qty for same item
		item_map = OrderedDict()
		for item in locations:
			if not item.item_code:
				frappe.throw("Row #{0}: Item Code is Mandatory".format(item.idx))
			item_code = item.item_code
			reference = item.product_bundle_item or item.sales_order_item or item.material_request_item
			key = (item_code, item.uom, reference)

			item.idx = None
			item.name = None

			if item_map.get(key):
				item_map[key].qty = flt(flt(item_map[key].qty) + flt(item.qty), 6)
				item_map[key].stock_qty = flt(flt(item_map[key].stock_qty) + flt(item.stock_qty), 6)
			else:
				item_map[key] = item

			# maintain count of each item (useful to limit get query)
			self.item_count_map[item_code] = flt(self.item_count_map.get(item_code, 0) + flt(item.stock_qty), 6)

		return item_map.values()


def get_pick_list_title(pick_list):
	if pick_list.purpose == "Delivery" and pick_list.customer:
		return pick_list.customer_name or pick_list.customer

	if pick_list.material_request:
		target_warehouse = frappe.db.get_value("Material Request", pick_list.material_request, "set_warehouse")
		if target_warehouse:
			return _("{0} to {1}").format(_(pick_list.purpose), target_warehouse)

	if pick_list.work_order:
		item_name = frappe.db.get_value("Work Order", pick_list.work_order, "item_name")
		if item_name:
			return _("{0} for {1}").format(_(pick_list.purpose), item_name)

	return _(pick_list.purpose)


def validate_item_locations(pick_list):
	if not pick_list.locations:
		frappe.throw(_("Add items in the Item Locations table"))


def get_items_with_location_and_quantity(row, item_location_map, can_pick=None, priority=None):
	available_locations = item_location_map.get(row.item_code)
	locations = []
	skipped_locations = []

	# the order line's own batches first, other rows keep the usual order
	location_order = None
	preferred_batches = get_preferred_batches(row.item_code, sales_order_item=row.get("sales_order_item"))
	if preferred_batches:
		location_order = {(d.get("warehouse"), d.get("batch_no")): i for i, d in enumerate(available_locations)}
		preferred_index = {batch_no: i for i, batch_no in enumerate(preferred_batches)}
		available_locations = sorted(available_locations,
			key=lambda d: preferred_index.get(d.get("batch_no"), len(preferred_index)))

	if priority:
		available_locations = sorted(available_locations, key=lambda d: priority(frappe._dict(d)))

	# stock qty is rounded to 6 decimals, so float leftovers don't get picked from the next warehouse
	remaining_stock_qty = flt(row.stock_qty, 6)
	while remaining_stock_qty > 0 and available_locations:
		item_location = available_locations.pop(0)
		item_location = frappe._dict(item_location)

		if can_pick and not can_pick(item_location):
			# keep it for other rows
			skipped_locations.append(item_location)
			continue

		stock_qty = remaining_stock_qty if item_location.qty >= remaining_stock_qty else item_location.qty
		qty = stock_qty / (row.conversion_factor or 1)

		uom_must_be_whole_number = frappe.db.get_value("UOM", row.uom, "must_be_whole_number")
		if uom_must_be_whole_number:
			qty = floor(flt(qty, 6))
			stock_qty = flt(qty * (row.conversion_factor or 1), 6)
			if not stock_qty:
				if item_location.qty < remaining_stock_qty:
					# less than a whole unit in this warehouse: try the next one, and keep this one for other rows
					skipped_locations.append(item_location)
					continue

				# less than a whole unit left to pick
				available_locations = [item_location] + available_locations
				break

		serial_nos = None
		if item_location.serial_no:
			serial_nos = "\n".join(item_location.serial_no[0: cint(stock_qty)])

		auto_set_serial_no = frappe.db.get_single_value("Stock Settings", "automatically_set_serial_nos_based_on_fifo")

		locations.append(frappe._dict({
			"qty": qty,
			"stock_qty": stock_qty,
			"warehouse": item_location.warehouse,
			"serial_no": serial_nos if auto_set_serial_no else row.serial_no,
			"batch_no": item_location.batch_no,
		}))

		remaining_stock_qty = flt(remaining_stock_qty - stock_qty, 6)

		qty_diff = flt(item_location.qty - stock_qty, 6)
		# if extra quantity is available push current warehouse to available locations
		if qty_diff > 0:
			item_location.qty = qty_diff
			if item_location.serial_no:
				# set remaining serial numbers
				item_location.serial_no = item_location.serial_no[cint(stock_qty):]
			available_locations = [item_location] + available_locations

	# update available locations for the item
	available_locations = skipped_locations + available_locations
	if location_order:
		available_locations.sort(key=lambda d: location_order[d.get("warehouse"), d.get("batch_no")])

	item_location_map[row.item_code] = available_locations
	return locations


def get_available_item_locations(item_code, from_warehouses, required_qty, company):
	if not from_warehouses:
		locations = []
	elif frappe.get_cached_value("Item", item_code, "has_serial_no"):
		locations = get_available_item_locations_for_serialized_item(item_code, from_warehouses, company)
	elif frappe.get_cached_value("Item", item_code, "has_batch_no"):
		locations = get_available_item_locations_for_batched_item(item_code, from_warehouses, required_qty, company)
	else:
		locations = get_available_item_locations_for_other_item(item_code, from_warehouses)

	total_qty_available = sum(location.get("qty") for location in locations)

	remaining_qty = required_qty - total_qty_available

	if remaining_qty > 0:
		frappe.msgprint(_("{0} units of {1} is not available.")
			.format(remaining_qty, frappe.get_desk_link("Item", item_code)), alert=True, indicator="orange")

	return locations


def get_available_item_locations_for_serialized_item(item_code, from_warehouses, company):
	filters = {
		"item_code": item_code,
		"company": company,
		"warehouse": ["in", from_warehouses],
	}

	# all of them, since rows can skip some
	serial_nos = frappe.get_all("Serial No",
		fields=["name", "warehouse", "is_reserved", "reserved_customer", "sales_order"],
		filters=filters,
		order_by="purchase_date")

	locations = {}
	for d in serial_nos:
		reserved_customer = d.reserved_customer if d.is_reserved else None
		key = (d.warehouse, cint(d.is_reserved), reserved_customer, d.sales_order)
		if key not in locations:
			locations[key] = {
				"qty": 0,
				"warehouse": d.warehouse,
				"serial_no": [],
				"is_reserved": cint(d.is_reserved),
				"reserved_customer": reserved_customer,
				"sales_order": d.sales_order,
			}

		locations[key]["qty"] += 1
		locations[key]["serial_no"].append(d.name)

	return list(locations.values())


def get_available_item_locations_for_batched_item(item_code, from_warehouses, required_qty, company):
	available_batches = get_available_batches(item_code, from_warehouses, posting_date=today())
	return [
		frappe._dict({"warehouse": d.warehouse, "batch_no": d.batch_no, "qty": d.qty})
		for d in available_batches
	]


def get_available_item_locations_for_other_item(item_code, from_warehouses):
	filters = {
		"item_code": item_code,
		"warehouse": ["in", from_warehouses],
		"actual_qty": [">", 0],
	}

	bins = frappe.get_all("Bin",
		fields=["warehouse", "actual_qty", "packed_qty"],
		filters=filters,
		order_by="creation")

	# packed stock is delivered with its package, not picked
	item_locations = []
	for d in bins:
		loose_qty = flt(d.actual_qty - d.packed_qty, 6)
		if loose_qty > 0:
			item_locations.append(frappe._dict({"warehouse": d.warehouse, "qty": loose_qty}))

	return item_locations


def get_unpacked_batch_qty(item_code, batch_no, warehouse):
	"""Stock outside packages, future-dated entries included like get_available_batches"""
	qty = frappe.db.sql("""
		select sum(actual_qty)
		from `tabStock Ledger Entry`
		where batch_no = %s and item_code = %s and warehouse = %s and ifnull(packing_slip, '') = ''
	""", (batch_no, item_code, warehouse))

	return flt(qty[0][0]) if qty else 0


@frappe.whitelist()
def create_delivery_note(source_name: str, target_doc: str | Document | None = None):
	pick_list = frappe.get_doc("Pick List", source_name)
	pick_list.check_permission("read")
	validate_item_locations(pick_list)

	# the order's own mapper, so the Delivery Note gets what one made from the order would
	delivery_note = None
	sales_orders = list(dict.fromkeys(d.sales_order for d in pick_list.locations if d.sales_order))
	for sales_order in sales_orders:
		delivery_note = make_delivery_note_from_sales_order(sales_order, delivery_note, skip_postprocess=True)

	component_locations = {}
	if delivery_note:
		bundle_locations, component_locations = get_picked_bundle_locations(pick_list)
		locations = [d for d in pick_list.locations if not d.product_bundle_item] + bundle_locations
		set_picked_locations(delivery_note, locations, "sales_order_item", "warehouse", "set_warehouse")
	else:
		delivery_note = frappe.new_doc("Delivery Note")
		delivery_note.company = pick_list.company
		delivery_note.branch = pick_list.branch
		delivery_note.customer = pick_list.customer
		delivery_note.project = pick_list.project

	for location in pick_list.locations:
		if location.sales_order_item or not location.picked_qty:
			continue

		dn_item = map_child_doc(location, delivery_note, {"doctype": "Delivery Note Item"})
		dn_item.warehouse = location.warehouse
		dn_item.qty = location.picked_qty
		dn_item.batch_no = location.batch_no
		dn_item.serial_no = location.serial_no

	delivery_note.pick_list = pick_list.name

	if sales_orders:
		postprocess_delivery_note(pick_list, delivery_note, skip_item_mapping=True)
		set_picked_component_locations(delivery_note, component_locations)
		set_header_warehouse(delivery_note, "warehouse", "set_warehouse")
	else:
		delivery_note.run_method("postprocess_after_mapping")

	return delivery_note


@frappe.whitelist()
def create_stock_entry(pick_list: str):
	pick_list = frappe.get_doc("Pick List", pick_list)
	pick_list.check_permission("read")
	validate_item_locations(pick_list)

	if stock_entry_exists(pick_list.name):
		return frappe.msgprint(_("Stock Entry has been already created against this Pick List"))

	# the source's own mapper, so the Stock Entry gets what one made from the source would
	if pick_list.work_order:
		work_order = frappe.get_doc("Work Order", pick_list.work_order)
		stock_entry = get_stock_entry_for_work_order(work_order, "Material Transfer for Manufacture", pick_list.for_qty)
		set_picked_locations(stock_entry, pick_list.locations, "item_code", "s_warehouse", "from_warehouse")
	elif pick_list.material_request:
		stock_entry = make_stock_entry_from_material_request(pick_list.material_request)
		set_picked_locations(stock_entry, pick_list.locations, "material_request_item", "s_warehouse", "from_warehouse")
		update_stock_entry_items_with_no_reference(pick_list, stock_entry)
	else:
		stock_entry = frappe.new_doc("Stock Entry")
		stock_entry.purpose = pick_list.purpose
		stock_entry.company = pick_list.company
		stock_entry.branch = pick_list.branch
		stock_entry.project = pick_list.project
		stock_entry.set_stock_entry_type()
		update_stock_entry_items_with_no_reference(pick_list, stock_entry)

	stock_entry.pick_list = pick_list.name
	stock_entry.run_method("postprocess_after_mapping")
	return stock_entry.as_dict()


@frappe.whitelist()
def get_pending_work_orders(
	doctype: str,
	txt: str,
	searchfield: str,
	start: int,
	page_length: int,
	filters: dict | None,
	as_dict: bool,
):
	return frappe.db.sql("""
		SELECT
			`name`, `company`, `planned_start_date`
		FROM
			`tabWork Order`
		WHERE
			`docstatus` = 1
			AND `status` != 'Stopped'
			AND `skip_transfer` = 0
			AND ifnull(`transfer_material_against`, '') != 'Job Card'
			AND `material_transferred_for_manufacturing` < `producible_qty`
			AND `company` = %(company)s
			AND `name` like %(txt)s
			{mcond}
		ORDER BY
			if(locate(%(_txt)s, name), locate(%(_txt)s, name), 99999), name
		LIMIT
			%(start)s, %(page_length)s""".format(mcond=get_match_cond("Work Order").replace("%", "%%")),
		{
			"txt": "%%%s%%" % txt,
			"_txt": txt.replace("%", ""),
			"start": start,
			"page_length": frappe.utils.cint(page_length),
			"company": filters.get("company"),
		}, as_dict=as_dict)


@frappe.whitelist()
def target_document_exists(pick_list_name: str, purpose: str):
	if purpose == "Delivery":
		return frappe.db.exists("Delivery Note", {
			"pick_list": pick_list_name,
			"docstatus": ["<", 2],
		})

	return stock_entry_exists(pick_list_name)


@frappe.whitelist()
def get_item_details(item_code: str, uom: str | None = None):
	details = frappe.db.get_value("Item", item_code, ["stock_uom", "name"], as_dict=1)
	details.uom = uom or details.stock_uom
	if uom:
		details.update(get_conversion_factor(item_code, uom))

	return details


def stock_entry_exists(pick_list_name):
	return frappe.db.exists("Stock Entry", {
		"pick_list": pick_list_name,
		"docstatus": ["<", 2],
	})


def set_picked_locations(target, locations, link_field, warehouse_field, header_warehouse_field):
	"""Replaces the mapped rows with one row per picked location, up to the qty the source's mapper left pending.
	Mapped rows that weren't picked are dropped"""
	locations_by_link = {}
	for location in locations:
		if location.get(link_field) and location.stock_picked_qty:
			locations_by_link.setdefault(location.get(link_field), []).append(location)

	pending_stock_qty = {}
	for row in target.get("items"):
		link = row.get(link_field)
		pending_stock_qty[link] = pending_stock_qty.get(link, 0) + flt(row.qty) * (flt(row.conversion_factor) or 1)

	mapped_rows = target.get("items")
	target.set("items", [])
	for row in mapped_rows:
		link = row.get(link_field)
		for location in locations_by_link.pop(link, []):
			stock_qty = min(flt(location.stock_picked_qty), pending_stock_qty[link])
			if stock_qty <= 0:
				break

			pending_stock_qty[link] -= stock_qty

			new_row = row.as_dict()
			new_row.update({"name": None, "idx": None})
			new_row = target.append("items", new_row)
			new_row.set(warehouse_field, location.warehouse)
			# unrounded: the stock qty worked out from it must match the picked qty, or the source counts it as more
			new_row.qty = stock_qty / (flt(row.conversion_factor) or 1)
			new_row.batch_no = location.batch_no
			new_row.serial_no = "\n".join((location.serial_no or "").split("\n")[:cint(stock_qty)]) \
				if location.serial_no else None

	set_header_warehouse(target, warehouse_field, header_warehouse_field)


def set_header_warehouse(target, warehouse_field, header_warehouse_field):
	"""Sets the header warehouse when every row, stock components included, is from the same one"""
	warehouses = {row.get(warehouse_field) for row in target.get("items")}
	warehouses |= {d.warehouse for d in target.get("bundled_items") or [] if d.is_stock_item}
	target.set(header_warehouse_field, warehouses.pop() if len(warehouses) == 1 else None)


def get_picked_bundle_locations(pick_list):
	"""A location for each bundle, with the whole bundles its picked components make up, and the locations each
	component is picked from, by the order's Bundled Item row"""
	from erpnext.stock.doctype.bundled_item.bundled_item import get_bundled_items_of_row

	component_locations = {}
	bundle_rows = {}
	for location in pick_list.locations:
		if not location.product_bundle_item or not location.stock_picked_qty:
			continue

		bundle_rows[location.sales_order_item] = location.sales_order
		component_locations.setdefault(location.product_bundle_item, []).append(location)

	bundle_locations = []
	for bundle_row, sales_order in bundle_rows.items():
		bundles = None
		first_location = None
		for bundled_item in get_bundled_items_of_row("Sales Order", sales_order, bundle_row):
			qty_per_bundle = flt(bundled_item.qty) / flt(bundled_item.source_bundle_qty) \
				if flt(bundled_item.source_bundle_qty) else 0
			if not bundled_item.is_stock_item or not qty_per_bundle:
				continue

			locations = component_locations.get(bundled_item.name) or []
			picked_qty = sum(flt(d.stock_picked_qty) for d in locations)
			picked_bundles = floor(flt(picked_qty / qty_per_bundle, 6))
			bundles = picked_bundles if bundles is None else min(bundles, picked_bundles)
			first_location = first_location or next(iter(locations), None)

		if bundles:
			bundle_locations.append(frappe._dict({
				"sales_order_item": bundle_row,
				"stock_picked_qty": bundles,
				"warehouse": first_location.warehouse,
			}))

	return bundle_locations, component_locations


def set_picked_component_locations(delivery_note, component_locations):
	"""Splits each picked component into a row for each location it's picked from, in the order they're picked"""
	from erpnext.stock.doctype.bundled_item.bundled_item import set_child_row_qty
	from erpnext.stock.get_item_details import get_bin_details

	bundled_items = []
	for row in list(delivery_note.get("bundled_items")):
		locations = component_locations.get(row.previous_detail_docname)
		if not locations:
			bundled_items.append(row)
			continue

		pending_qty = flt(row.qty)
		split_row = row
		for location in locations:
			qty = min(flt(location.stock_picked_qty), pending_qty)
			if qty <= 0:
				break

			pending_qty = flt(pending_qty - qty, 6)
			if split_row is None:
				split_row = delivery_note.append("bundled_items", row.as_dict(no_default_fields=True))
			split_row.warehouse = location.warehouse
			split_row.batch_no = location.batch_no
			split_row.serial_no = "\n".join(location.serial_no.split("\n")[:cint(qty)]) if location.serial_no else None
			set_child_row_qty(delivery_note, split_row, qty)

			bin_details = get_bin_details(split_row.item_code, split_row.warehouse)
			split_row.actual_qty = flt(bin_details.get("actual_qty"))
			split_row.projected_qty = flt(bin_details.get("projected_qty"))
			bundled_items.append(split_row)
			split_row = None

	delivery_note.set("bundled_items", bundled_items)
	for i, row in enumerate(bundled_items):
		row.idx = i + 1


def update_stock_entry_items_with_no_reference(pick_list, stock_entry):
	for location in pick_list.locations:
		if location.material_request_item or not location.stock_picked_qty:
			continue

		item = frappe._dict()
		update_common_item_properties(item, location)

		stock_entry.append("items", item)

	return stock_entry


def update_common_item_properties(item, location):
	item.item_code = location.item_code
	item.s_warehouse = location.warehouse
	item.qty = location.picked_qty
	item.stock_qty = location.stock_picked_qty
	item.uom = location.uom
	item.conversion_factor = location.conversion_factor
	item.stock_uom = location.stock_uom
	item.material_request = location.material_request
	item.serial_no = location.serial_no
	item.batch_no = location.batch_no
	item.material_request_item = location.material_request_item
