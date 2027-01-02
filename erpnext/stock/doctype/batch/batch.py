# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import datetime
import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.naming import make_autoname, revert_series_if_last
from frappe.utils import cint, cstr, flt, get_link_to_form, getdate, round_down
from frappe.utils.data import add_days

from erpnext.permissions import check_form_permission

BATCH_SELECTOR_DOCTYPES = ("Delivery Note", "Sales Invoice", "Stock Entry", "Packing Slip")


class UnableToSelectBatchError(frappe.ValidationError):
	pass


class Batch(Document):
	def autoname(self):
		"""Generate random ID for batch if not specified"""
		if not self.batch_id:
			create_new_batch = frappe.get_cached_value("Item", self.item, "create_new_batch")
			if create_new_batch:
				batch_no_series = get_batch_naming_series(self.item)
				if batch_no_series:
					self.batch_id = make_autoname(batch_no_series, self.doctype, self)
				else:
					self.batch_id = generate_batch_no_hash()
			else:
				frappe.throw(_("Batch ID is mandatory"), frappe.MandatoryError)

		self.name = self.batch_id

	def onload(self):
		self.image = frappe.db.get_value("Item", self.item, "image")

	def after_delete(self):
		series = get_batch_naming_series(self.item)
		if series:
			revert_series_if_last(series, self.name, self)

	def validate(self):
		self.item_has_batch_enabled()

	def item_has_batch_enabled(self):
		if frappe.db.get_value("Item", self.item, "has_batch_no", cache=1) == 0:
			frappe.throw(_("The selected item cannot have Batch"))

	def before_save(self):
		has_expiry_date, shelf_life_in_days = frappe.db.get_value("Item", self.item, ["has_expiry_date", "shelf_life_in_days"])
		if not self.expiry_date and has_expiry_date and shelf_life_in_days:
			self.expiry_date = add_days(self.manufacturing_date, shelf_life_in_days)

		if has_expiry_date and not self.expiry_date:
			frappe.throw(msg=_("Please set {0} for Batched Item {1}, which is used to set {2} on Submit.")
				.format(frappe.bold("Shelf Life in Days"),
					get_link_to_form("Item", self.item),
					frappe.bold("Batch Expiry Date")),
				title=_("Expiry Date Mandatory"))

	def on_update(self):
		from erpnext.stock.stock_balance import update_bin_expired_qty_for_batch

		if self.get_doc_before_save() and self.has_value_changed("expiry_date"):
			update_bin_expired_qty_for_batch(self.name)


def get_batch_naming_series(item_code):
	item_details = None
	if item_code:
		item_details = frappe.get_cached_value("Item", item_code, ["create_new_batch", "batch_number_series"], as_dict=True)

	if item_details and item_details.create_new_batch and item_details.batch_number_series:
		return format_batch_series(item_details.batch_number_series)
	elif batches_use_naming_series():
		return get_default_batch_series()


def get_default_batch_series():
	prefix = get_default_batch_prefix()
	return format_batch_series(prefix)


def get_default_batch_prefix():
	naming_series_prefix = frappe.db.get_single_value("Stock Settings", "naming_series_prefix")
	if not naming_series_prefix:
		naming_series_prefix = "BATCH-"

	return naming_series_prefix


def format_batch_series(prefix):
	"""
	Make naming series key for a Batch.

	Naming series key is in the format [prefix].[#####]
	:param prefix: Naming series prefix gotten from Stock Settings
	:return: The derived key. If no prefix is given, an empty string is returned
	"""
	prefix = cstr(prefix)
	if not prefix:
		return ""

	if not prefix.find("#"):
		prefix = prefix + ".#####"

	return prefix


def generate_batch_no_hash():
	hash_name = None
	while not hash_name:
		hash_name = frappe.generate_hash(length=7).upper()
		if frappe.db.exists("Batch", hash_name):
			hash_name = None

	return hash_name


def batches_use_naming_series():
	use_naming_series = cint(frappe.db.get_single_value("Stock Settings", "use_naming_series"))
	return bool(use_naming_series)


@frappe.whitelist()
def get_batch_qty(
	batch_no: str | None = None,
	warehouse: str | None = None,
	item_code: str | None = None,
	posting_date: str | None = None,
	posting_time: str | None = None,
):
	"""Returns batch actual qty if warehouse is passed,
		or returns dict of qty by warehouse if warehouse is None

	The user must pass either batch_no or batch_no + warehouse or item_code + warehouse

	:param batch_no: Optional - give qty for this batch no
	:param warehouse: Optional - give qty for this warehouse
	:param item_code: Optional - give qty for this item"""

	out = 0

	values = {
		"batch_no": batch_no,
		"warehouse": warehouse,
		"item_code": item_code,
		"posting_date": posting_date,
		"posting_time": posting_time,
	}

	date_cond = ""
	if posting_date and posting_time:
		date_cond = " and (posting_date, posting_time) <= (%(posting_date)s, %(posting_time)s)"

	if batch_no and warehouse:
		# A batch has one item: filtering by it lets the query use the whole index
		item_cond = " and item_code = %(item_code)s" if item_code else ""
		out = flt(frappe.db.sql("""
			select sum(actual_qty)
			from `tabStock Ledger Entry`
			where warehouse = %(warehouse)s and batch_no = %(batch_no)s {0} {1}
		""".format(item_cond, date_cond), values)[0][0] or 0)

	if batch_no and not warehouse:
		out = frappe.db.sql("""
			select warehouse, sum(actual_qty) as qty
			from `tabStock Ledger Entry`
			where batch_no = %(batch_no)s {0}
			group by warehouse
		""".format(date_cond), values, as_dict=1)

	if not batch_no and item_code and warehouse:
		out = frappe.db.sql("""
			select batch_no, sum(actual_qty) as qty
			from `tabStock Ledger Entry`
			where item_code = %(item_code)s and warehouse = %(warehouse)s {0}
			group by batch_no
		""".format(date_cond), values, as_dict=1)

	return out


def get_batch_qty_on(batch_no, warehouse, posting_date, posting_time):
	res = frappe.db.sql("""
		select sum(actual_qty)
		from `tabStock Ledger Entry`
		where (posting_date, posting_time) <= (%s, %s)
			and ifnull(is_cancelled, 'No') = 'No' and warehouse = %s and batch_no = %s
	""", (posting_date, posting_time, warehouse, batch_no))

	return flt(res[0][0]) if res else 0.0


@frappe.whitelist()
def split_batch(batch_no: str, item_code: str, warehouse: str, qty: float | None, new_batch_id: str | None = None):
	"""Split the batch into a new batch"""
	batch = frappe.get_doc(dict(doctype="Batch", item=item_code, batch_id=new_batch_id)).insert()

	company = frappe.db.get_value("Stock Ledger Entry", dict(
			item_code=item_code,
			batch_no=batch_no,
			warehouse=warehouse,
		), ["company"])

	stock_entry = frappe.get_doc(dict(
		doctype="Stock Entry",
		purpose="Repack",
		company=company,
		items=[
			dict(
				item_code=item_code,
				qty=float(qty or 0),
				s_warehouse=warehouse,
				batch_no=batch_no,
			),
			dict(
				item_code=item_code,
				qty=float(qty or 0),
				t_warehouse=warehouse,
				batch_no=batch.name,
			),
		],
	))
	stock_entry.set_stock_entry_type()
	stock_entry.insert()
	stock_entry.submit()

	return batch.name


def auto_select_and_split_batches(doc, warehouse_field, additional_group_fields=None, exclude_item_codes=None):
	def get_key(data):
		key_fieldnames = ["item_code", "uom", warehouse_field, "is_free_item"]
		if additional_group_fields:
			if isinstance(additional_group_fields, list):
				key_fieldnames += additional_group_fields
			else:
				key_fieldnames.append(additional_group_fields)

		return tuple(cint(data.get(f)) if f == "is_free_item" else cstr(data.get(f)) for f in key_fieldnames)

	def row_condtion(row):
		return (
			row.get("item_code")
			and (not exclude_item_codes or row.item_code not in exclude_item_codes)
			and row.get(warehouse_field)
			and not d.get("packing_slip")
			and not d.get("source_packing_slip")
			and frappe.get_cached_value("Item", row.item_code, "has_batch_no")
		)

	if exclude_item_codes and isinstance(exclude_item_codes, str):
		exclude_item_codes = [exclude_item_codes]

	# group applicable items
	group_qty_map = {}
	for d in doc.items:
		if not row_condtion(d):
			continue

		key = get_key(d)
		group_qty_map.setdefault(key, 0)
		group_qty_map[key] += flt(d.get("qty"))

	# no lines valid for batch no selection
	if not group_qty_map:
		return

	# merge rows, set qty and reset batch no
	visited = set()
	to_remove = []
	for d in doc.items:
		if not row_condtion(d):
			continue

		key = get_key(d)
		if key not in visited:
			visited.add(key)
			d.batch_no = None
			d.qty = flt(group_qty_map.get(key))
		else:
			to_remove.append(d)

	# remove duplicated lines
	for d in to_remove:
		doc.remove(d)

	# set and split batch lines
	updated_rows = []
	batches_used = {}
	for d in doc.get("items"):
		updated_rows.append(d)
		if not row_condtion(d):
			continue

		warehouse = d.get(warehouse_field)
		batches = get_sufficient_batches(
			d.item_code,
			warehouse,
			flt(d.qty),
			flt(d.conversion_factor),
			batches_used=batches_used,
			include_empty_batch=True,
			precision=d.precision("qty"),
			posting_date=doc.get("posting_date"),
			uom=d.get("uom"),
			sales_order_item=d.get("sales_order_item"),
			work_order=d.get("work_order"),
			voucher_type=doc.doctype,
		)

		batch_lines = [d]
		for _i in range(1, len(batches)):
			new_row = frappe.copy_doc(d)
			batch_lines.append(new_row)
			updated_rows.append(new_row)

		for batch_row, batch in zip(batch_lines, batches, strict=False):
			batch_row.qty = batch.selected_qty
			batch_row.batch_no = batch.batch_no

	# Replace with updated list
	for i, d in enumerate(updated_rows):
		d.idx = i + 1
	doc.items = updated_rows


@frappe.whitelist()
def get_sufficient_batches_for_form(
	item_code: str,
	warehouse: str | None,
	qty: float = 1.0,
	conversion_factor: float = 1.0,
	include_unselected_batches: bool = False,
	posting_date: str | None = None,
	uom: str | None = None,
	sales_order_item: str | None = None,
	work_order: str | None = None,
	voucher_type: str | None = None,
):
	check_form_permission(*BATCH_SELECTOR_DOCTYPES)
	return get_sufficient_batches(
		item_code,
		warehouse,
		qty=qty,
		conversion_factor=conversion_factor,
		include_unselected_batches=include_unselected_batches,
		posting_date=posting_date,
		uom=uom,
		sales_order_item=sales_order_item,
		work_order=work_order,
		voucher_type=voucher_type,
	)


def get_sufficient_batches(
	item_code,
	warehouse,
	qty=1.0,
	conversion_factor=1.0,
	batches_used=None,
	include_empty_batch=False,
	precision=None,
	include_unselected_batches=False,
	posting_date=None,
	uom=None,
	sales_order_item=None,
	work_order=None,
	voucher_type=None,
):
	"""Batches to issue qty from, in get_available_batches order, with whole units only in a whole-number UOM"""
	if not warehouse or (not qty and not cint(include_unselected_batches)):
		return []

	precision = cint(precision)
	if not precision:
		precision = cint(frappe.db.get_default("float_precision")) or 3
	if uom and frappe.get_cached_value("UOM", uom, "must_be_whole_number"):
		precision = 0

	preferred_batches = get_preferred_batches(item_code, sales_order_item=sales_order_item, work_order=work_order,
		voucher_type=voucher_type)
	batches = get_available_batches(item_code, [warehouse], posting_date=posting_date,
		preferred_batches=preferred_batches)

	if isinstance(batches_used, str):
		batches_used = json.loads(batches_used or "{}")

	if batches_used:
		for batch in batches:
			if batch.batch_no in batches_used:
				used_qty = flt(batches_used.get(batch.batch_no))
				batch.qty -= used_qty

		batches = [d for d in batches if d.qty > 0]

	selected_batches = []

	qty = flt(qty)
	conversion_factor = flt(conversion_factor or 1)
	stock_qty = qty * conversion_factor
	remaining_stock_qty = stock_qty

	for batch in batches:
		if remaining_stock_qty <= 0 and not cint(include_unselected_batches):
			break

		selected_stock_qty = min(remaining_stock_qty, batch.qty)
		selected_qty = round_down(selected_stock_qty / conversion_factor, precision)
		if not selected_qty and not cint(include_unselected_batches):
			continue

		selected_stock_qty = selected_qty * conversion_factor
		selected_batch = frappe._dict({
			"batch_no": batch.batch_no,
			"available_qty": batch.qty / conversion_factor,
			"selected_qty": selected_qty,
		})
		selected_batches.append(selected_batch)

		if isinstance(batches_used, dict):
			batches_used.setdefault(batch.batch_no, 0)
			batches_used[batch.batch_no] += selected_stock_qty

		remaining_stock_qty -= selected_stock_qty

	if flt(remaining_stock_qty, 6) > 0:
		if cint(include_empty_batch):
			selected_batches.append(frappe._dict({
				"batch_no": None,
				"available_qty": 0,
				"selected_qty": flt(remaining_stock_qty / conversion_factor, 6),
			}))

		total_selected_qty = stock_qty - remaining_stock_qty
		frappe.msgprint(_("Only {0} {1} of {2} found in {3}").format(
			frappe.format(total_selected_qty, df={"fieldtype": "Float", "precision": 6}),
			frappe.get_cached_value("Item", item_code, "stock_uom"),
			frappe.get_desk_link("Item", item_code),
			frappe.get_desk_link("Warehouse", warehouse),
		))

	return selected_batches


def get_available_batches(item_code, warehouses, posting_date=None, preferred_batches=None):
	"""Batches that can be issued, per warehouse: preferred ones first, then by expiry, then by receipt"""
	if not warehouses:
		return []

	batches = frappe.db.sql("""
		select sle.batch_no, sle.warehouse, sum(sle.actual_qty) as qty, b.expiry_date,
			min(timestamp(sle.posting_date, sle.posting_time)) as received_date
		from `tabStock Ledger Entry` sle
		inner join `tabBatch` b on b.name = sle.batch_no
		where sle.item_code = %(item_code)s and sle.warehouse in %(warehouses)s
			and ifnull(sle.packing_slip, '') = ''
			and b.disabled = 0
			and (b.expiry_date is null or b.expiry_date >= %(posting_date)s)
		group by sle.batch_no, sle.warehouse
		having qty > 0
	""", {
		"item_code": item_code,
		"warehouses": warehouses,
		"posting_date": getdate(posting_date),
	}, as_dict=True)

	preferred_index = {batch_no: i for i, batch_no in enumerate(preferred_batches or [])}
	return sorted(batches, key=lambda d: (
		preferred_index.get(d.batch_no, len(preferred_index)),
		d.expiry_date or datetime.date.max,
		d.received_date,
	))


def get_preferred_batches(item_code, sales_order_item=None, work_order=None, voucher_type=None):
	"""Batches bought or produced for the order line or Work Order"""
	if not frappe.get_cached_value("Item", item_code, "has_batch_no"):
		return []

	return [d.batch_no for d in get_order_line_batches_and_serial_nos(item_code, sales_order_item=sales_order_item,
		work_order=work_order, voucher_type=voucher_type) if d.batch_no]


def get_order_line_batches_and_serial_nos(item_code, sales_order_item=None, work_order=None, voucher_type=None):
	"""Batches and serial nos bought or produced for the order line or Work Order, with the stock qty still to issue"""
	if not sales_order_item and not work_order:
		return []

	if sales_order_item:
		purchase_condition = "po_item.sales_order_item = %(sales_order_item)s"
		production_condition = "wo.sales_order_item = %(sales_order_item)s"
	else:
		purchase_condition = "po_item.work_order = %(work_order)s"
		production_condition = "wo.name = %(work_order)s"

	values = {"item_code": item_code, "sales_order_item": sales_order_item, "work_order": work_order}

	purchase_receipt_items = frappe.db.sql(f"""
		select i.batch_no, i.serial_no, i.stock_qty as qty
		from `tabPurchase Receipt Item` i
		inner join `tabPurchase Receipt` prec on prec.name = i.parent
		inner join `tabPurchase Order Item` po_item on po_item.name = i.purchase_order_item
		where i.docstatus = 1 and (prec.is_return = 0 or prec.reopen_order = 1) and {purchase_condition}
		order by prec.posting_date, prec.posting_time, prec.creation, i.idx
	""", values, as_dict=1)

	purchase_invoice_items = frappe.db.sql(f"""
		select i.batch_no, i.serial_no, i.stock_qty as qty
		from `tabPurchase Invoice Item` i
		inner join `tabPurchase Invoice` pinv on pinv.name = i.parent
		inner join `tabPurchase Order Item` po_item on po_item.name = i.purchase_order_item
		where pinv.docstatus = 1 and pinv.update_stock = 1 and (pinv.is_return = 0 or pinv.reopen_order = 1)
			and {purchase_condition}
		order by pinv.posting_date, pinv.posting_time, pinv.creation, i.idx
	""", values, as_dict=1)

	produced_items = frappe.db.sql(f"""
		select i.batch_no, i.serial_no, i.stock_qty as qty
		from `tabStock Entry Detail` i
		inner join `tabStock Entry` ste on ste.name = i.parent
		inner join `tabWork Order` wo on wo.name = ste.work_order
		where ste.docstatus = 1
			and ste.purpose = 'Manufacture'
			and ifnull(i.s_warehouse, '') = ''
			and ifnull(i.t_warehouse, '') != ''
			and {production_condition}
			and i.item_code = %(item_code)s
		order by ste.posting_date, ste.posting_time, ste.creation, i.idx
	""", values, as_dict=1)

	# the Packing Slip already counts what it packed
	unpacked_delivery_condition = ""
	if voucher_type == "Packing Slip":
		unpacked_delivery_condition = " and ifnull(i.packing_slip, '') = ''"

	delivery_note_items = []
	sales_invoice_items = []
	if sales_order_item:
		delivery_note_items = frappe.db.sql(f"""
			select i.batch_no, i.serial_no, i.stock_qty as qty
			from `tabDelivery Note Item` i
			inner join `tabDelivery Note` dn on dn.name = i.parent
			where i.docstatus = 1 and (dn.is_return = 0 or dn.reopen_order = 1)
				and i.sales_order_item = %(sales_order_item)s
				{unpacked_delivery_condition}
			order by dn.posting_date, dn.posting_time, dn.creation, i.idx
		""", values, as_dict=1)

		sales_invoice_items = frappe.db.sql(f"""
			select i.batch_no, i.serial_no, i.stock_qty as qty
			from `tabSales Invoice Item` i
			inner join `tabSales Invoice` sinv on sinv.name = i.parent
			where sinv.docstatus = 1 and sinv.update_stock = 1 and (sinv.is_return = 0 or sinv.reopen_order = 1)
				and i.sales_order_item = %(sales_order_item)s
				{unpacked_delivery_condition}
			order by sinv.posting_date, sinv.posting_time, sinv.creation, i.idx
		""", values, as_dict=1)

	packed_items = []
	if voucher_type == "Packing Slip":
		if sales_order_item:
			packed_condition = "i.sales_order_item = %(sales_order_item)s"
		else:
			packed_condition = "i.work_order = %(work_order)s"

		packed_items = frappe.db.sql(f"""
			select i.batch_no, i.serial_no, i.stock_qty as qty
			from `tabPacking Slip Item` i
			inner join `tabPacking Slip` ps on ps.name = i.parent
			where i.docstatus = 1 and ifnull(i.source_packing_slip, '') = '' and {packed_condition}
			order by ps.posting_date, ps.posting_time, ps.creation, i.idx
		""", values, as_dict=1)

	from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

	incoming_items = (
		[d for d in purchase_receipt_items if d.qty > 0]
		+ [d for d in purchase_invoice_items if d.qty > 0]
		+ [d for d in delivery_note_items if d.qty < 0]
		+ [d for d in sales_invoice_items if d.qty < 0]
		+ [d for d in packed_items if d.qty < 0]
		+ produced_items
	)

	outgoing_items = (
		[d for d in delivery_note_items if d.qty > 0]
		+ [d for d in sales_invoice_items if d.qty > 0]
		+ [d for d in purchase_receipt_items if d.qty < 0]
		+ [d for d in purchase_invoice_items if d.qty < 0]
		+ [d for d in packed_items if d.qty > 0]
	)

	batches = {}
	for in_item in incoming_items:
		batch_key = cstr(in_item.batch_no)
		if batch_key not in batches:
			batches[batch_key] = frappe._dict({"batch_no": in_item.batch_no, "serial_nos": [], "qty": 0})

		in_qty = abs(flt(in_item.qty))
		serial_nos_in = get_serial_nos(in_item.serial_no)

		batch = batches[batch_key]
		batch.qty += in_qty
		batch.serial_nos += serial_nos_in

	for out_item in outgoing_items:
		batch_key = cstr(out_item.batch_no)
		batch = batches.get(batch_key)
		if not batch:
			continue

		out_qty = abs(flt(out_item.qty))
		serial_nos_out = get_serial_nos(out_item.serial_no)

		batch.qty -= out_qty
		batch.serial_nos = [d for d in batch.serial_nos if d and d not in serial_nos_out]

	return [d for d in batches.values() if flt(d.qty, 6) > 0]


def get_batch_received_date(batch_no, warehouse):
	date = frappe.db.sql("""
		select timestamp(posting_date, posting_time)
		from `tabStock Ledger Entry`
		where batch_no = %s and warehouse = %s
		order by posting_date, posting_time, creation
		limit 1
	""", [batch_no, warehouse])

	return date[0][0] if date else None


def get_batches(item_code, warehouse, posting_date=None, posting_time=None, qty_condition="positive"):
	if qty_condition == "both":
		having = "having qty != 0"
	elif qty_condition == "negative":
		having = "having qty < 0"
	elif qty_condition == "fractional":
		having = "having qty > 0 and qty < 1"
	else:
		having = "having qty > 0"

	date_cond = ""
	if posting_date:
		if posting_time:
			date_cond = "and (sle.posting_date, sle.posting_time) <= (%(posting_date)s, %(posting_time)s)"
		else:
			date_cond = "and sle.posting_date <= %(posting_date)s"

	args = {
		"item_code": item_code,
		"warehouse": warehouse,
		"posting_date": posting_date,
		"posting_time": posting_time,
	}

	batches = frappe.db.sql("""
		select b.name, sum(sle.actual_qty) as qty, b.expiry_date,
			min(timestamp(sle.posting_date, sle.posting_time)) received_date
		from `tabStock Ledger Entry` sle
		join `tabBatch` b on b.name = sle.batch_no
		where sle.item_code = %(item_code)s and sle.warehouse = %(warehouse)s
			and (sle.packing_slip = '' or sle.packing_slip is null)
			{0}
		group by b.name
		{1}
	""".format(date_cond, having), args, as_dict=True)

	return sorted(batches, key=lambda d: (d.expiry_date or datetime.date.max, d.received_date))


def validate_serial_no_with_batch(serial_nos, item_code):
	if frappe.get_cached_value("Serial No", serial_nos[0], "item_code") != item_code:
		frappe.throw(_("The serial no {0} does not belong to item {1}")
			.format(get_link_to_form("Serial No", serial_nos[0]), get_link_to_form("Item", item_code)))

	serial_no_link = ",".join([get_link_to_form("Serial No", sn) for sn in serial_nos])

	message = "Serial Nos" if len(serial_nos) > 1 else "Serial No"
	frappe.throw(_("There is no batch found against the {0}: {1}")
		.format(message, serial_no_link))


def validate_batches(doc, tables, transaction_date=None, allow_expired=False):
	for table in tables:
		table_label = _(doc.meta.get_label(table))
		for d in doc.get(table) or []:
			if not d.get("batch_no") or flt(d.get("qty")) <= 0:
				continue

			row_label = _("{0} Row #{1}").format(table_label, d.idx)
			validate_batch_no(
				d.batch_no,
				d.item_code,
				transaction_date=transaction_date,
				row_label=row_label,
				allow_expired=allow_expired,
			)


def validate_batch_no(batch_no, item_code, transaction_date=None, row_label=None, allow_expired=False):
	if not batch_no:
		return

	prefix = f"{row_label}: " if row_label else ""
	batch_link = frappe.get_desk_link("Batch", batch_no)
	item_link = frappe.get_desk_link("Item", item_code)

	batch_details = frappe.db.get_value("Batch", batch_no, ["item", "disabled", "expiry_date"], as_dict=1, cache=True)
	if not batch_details:
		frappe.throw(prefix + _("Batch {0} does not exist").format(frappe.bold(batch_no)))

	if batch_details.item != item_code:
		frappe.throw(prefix + _("{0} is not a valid Batch No for Item {1}").format(batch_link, item_link))

	if batch_details.disabled:
		frappe.throw(prefix + _("{0} of {1} is disabled").format(batch_link, item_link))

	if allow_expired:
		return

	transaction_date = getdate(transaction_date)
	if batch_details.expiry_date and transaction_date > getdate(batch_details.expiry_date):
		frappe.throw(prefix + _("{0} of {1} has expired").format(batch_link, item_link))
