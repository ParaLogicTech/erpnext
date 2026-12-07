# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import copy
from collections import defaultdict

import frappe
from frappe import _
from frappe.desk.query_report import group_report_data
from frappe.desk.reportview import build_match_conditions
from frappe.utils import add_months, cint, flt, today
from frappe.utils.nestedset import get_descendants_of

GROUP_FIELDS = {"Group by Supplier": "supplier", "Group by Item": "item_code"}
GROUP_DOCTYPES = {"supplier": "Supplier", "item_code": "Item"}


def execute(filters=None):
	filters = frappe._dict(filters or {})
	group_by = get_group_by(filters)

	lines = get_receipt_lines(filters)
	data = group_report_data(lines, group_by, calculate_totals=calculate_group_totals, totals_only=True)
	data = remove_small_groups(data, cint(filters.min_orders))
	data = sort_by_receipts(data)
	set_current_lead_times(data)

	return get_columns(group_by), data


@frappe.whitelist()
def set_lead_times(doctype: str, lead_times: str | list) -> int:
	"""Set Lead Time (Days) on Suppliers or Items from the report's dialog"""
	if doctype not in ("Supplier", "Item"):
		frappe.throw(_("Lead times can only be set on Suppliers or Items"))

	lead_times = frappe.parse_json(lead_times)
	updated = 0
	for d in lead_times:
		lead_time_days = cint(d.get("lead_time_days"))
		if lead_time_days < 0:
			frappe.throw(_("Lead time for {0} can't be negative").format(frappe.bold(d.get("name"))))

		doc = frappe.get_doc(doctype, d.get("name"))
		doc.check_permission("write")
		if cint(doc.lead_time_days) == lead_time_days:
			continue

		set_value_with_version(doc, "lead_time_days", lead_time_days)
		updated += 1

	return updated


def set_value_with_version(doc, fieldname, value):
	"""Only this field, with a Version entry: a full save would fail on older records missing fields made
	mandatory later. The caller checks permission."""
	# A full copy, so the Version shows only this change (copy_doc leaves out no-copy fields)
	previous = copy.deepcopy(doc)
	doc.db_set(fieldname, value)

	version = frappe.new_doc("Version")
	if version.update_version_info(previous, doc):
		version.insert(ignore_permissions=True)


def get_group_by(filters):
	group_by = []
	for level in ("group_by_1", "group_by_2"):
		group_field = GROUP_FIELDS.get(filters.get(level))
		if group_field and group_field not in group_by:
			group_by.append(group_field)

	return group_by or ["supplier"]


def get_receipt_lines(filters):
	"""One row per received purchase line: days from the order to the receipt, weighted by stock qty.
	Also used by Default Supplier Suggestion, for who each item is bought from."""
	conditions = []
	values = {
		"company": filters.company,
		"from_date": filters.from_date or add_months(today(), -12),
		"to_date": filters.to_date or today(),
	}

	if filters.supplier:
		conditions.append("`tabPurchase Receipt`.supplier = %(supplier)s")
		values["supplier"] = filters.supplier
	if filters.item_code:
		conditions.append("pri.item_code = %(item_code)s")
		values["item_code"] = filters.item_code
	if filters.item_group:
		conditions.append("pri.item_group in %(item_groups)s")
		values["item_groups"] = get_descendants_of("Item Group", filters.item_group) + [filters.item_group]
	if filters.branch:
		conditions.append("`tabPurchase Receipt`.branch = %(branch)s")
		values["branch"] = filters.branch
	if filters.warehouse:
		bounds = frappe.db.get_value("Warehouse", filters.warehouse, ["lft", "rgt"], as_dict=1)
		conditions.append("""pri.warehouse in (
			select name from `tabWarehouse` where lft >= %(warehouse_lft)s and rgt <= %(warehouse_rgt)s)""")
		values.update({"warehouse_lft": bounds.lft, "warehouse_rgt": bounds.rgt})

	# Job-specific orders are bought against a repair order (Project) or a Sales Order
	is_job_order = "(ifnull(poi.project, '') != '' or ifnull(poi.sales_order, '') != '')"
	if filters.orders == "For Stock":
		conditions.append(f"not {is_job_order}")
	elif filters.orders == "For Sales Order or Project":
		conditions.append(is_job_order)

	match_conditions = build_match_conditions("Purchase Receipt")
	if match_conditions:
		conditions.append(match_conditions.replace("%", "%%"))

	extra_conditions = "".join(f" and {c}" for c in conditions)

	return frappe.db.sql(f"""
		select `tabPurchase Receipt`.supplier, `tabPurchase Receipt`.supplier_name,
			`tabPurchase Receipt`.posting_date, po.name as purchase_order, pri.item_code, pri.item_name, pri.item_group, pri.brand,
			pri.stock_qty as qty,
			datediff(`tabPurchase Receipt`.posting_date, po.transaction_date) as days
		from `tabPurchase Receipt Item` pri
		inner join `tabPurchase Receipt` on `tabPurchase Receipt`.name = pri.parent
		inner join `tabPurchase Order Item` poi on poi.name = pri.purchase_order_item
		inner join `tabPurchase Order` po on po.name = poi.parent
		where `tabPurchase Receipt`.docstatus = 1
			and `tabPurchase Receipt`.is_return = 0
			and `tabPurchase Receipt`.company = %(company)s
			and `tabPurchase Receipt`.posting_date between %(from_date)s and %(to_date)s
			and pri.stock_qty > 0
			and pri.is_stock_item = 1
			and `tabPurchase Receipt`.posting_date >= po.transaction_date
			{extra_conditions}
		order by `tabPurchase Receipt`.supplier, pri.item_code
	""", values, as_dict=1)


def calculate_group_totals(lines, group_field, group_value, grouped_by):
	totals = frappe._dict(grouped_by)
	totals.reference_type = GROUP_DOCTYPES.get(group_field)
	totals.reference = group_value
	if group_field == "supplier":
		totals.reference_name = lines[0].supplier_name
	elif group_field == "item_code":
		totals.reference_name = lines[0].item_name

	totals.receipts = len(lines)
	totals.qty = sum(flt(d.qty) for d in lines)

	# Each purchase order counts once, at the days by which half its qty had arrived: one big order with
	# hundreds of lines would otherwise decide a supplier's lead time on its own
	order_lines = defaultdict(list)
	for d in lines:
		order_lines[d.purchase_order].append(d)
	orders = [frappe._dict(days=get_weighted_percentile(rows, 0.5), qty=1) for rows in order_lines.values()]

	totals.orders = len(orders)
	totals.median_days = get_weighted_percentile(orders, 0.5)
	totals.percentile_80_days = get_weighted_percentile(orders, 0.8)
	totals.average_days = flt(sum(d.days for d in orders) / len(orders), 1)
	totals.min_days = min(d.days for d in orders)
	totals.max_days = max(d.days for d in orders)
	# For comparison: every received line weighted by its qty
	totals.median_days_by_qty = get_weighted_percentile(lines, 0.5)
	# Its own column so the rule can change, e.g. to the 80th percentile for uneven suppliers
	totals.suggested_days = totals.median_days
	return totals


def get_weighted_percentile(lines, fraction):
	"""Days by which this fraction of the received qty had arrived"""
	lines = sorted(lines, key=lambda d: d.days)
	total_qty = sum(flt(d.qty) for d in lines)
	received = 0
	for d in lines:
		received += flt(d.qty)
		if received >= fraction * total_qty:
			return d.days
	return lines[-1].days if lines else 0


def remove_small_groups(data, min_orders):
	"""Groups with too few orders to trust, and parents left empty"""
	if not min_orders:
		return data

	out = []
	for d in data:
		if d.get("_isGroup"):
			d.rows = remove_small_groups(d.rows, min_orders)
			if d.totals.orders >= min_orders and d.rows:
				out.append(d)
		elif d.orders >= min_orders:
			out.append(d)
	return out


def sort_by_receipts(data):
	"""Busiest suppliers and items first"""
	for d in data:
		if d.get("_isGroup"):
			d.rows = sort_by_receipts(d.rows)

	return sorted(data, key=lambda d: -(d.totals.receipts if d.get("_isGroup") else d.receipts))


def set_current_lead_times(data):
	rows = list(get_all_rows(data))
	for doctype in ("Supplier", "Item"):
		names = list({d.reference for d in rows if d.reference_type == doctype})
		if not names:
			continue

		current = dict(frappe.get_all(doctype, filters={"name": ["in", names]}, fields=["name", "lead_time_days"],
			as_list=1))
		for d in rows:
			if d.reference_type == doctype:
				d.current_days = cint(current.get(d.reference))


def get_all_rows(data):
	for d in data:
		if d.get("_isGroup"):
			if d.get("totals"):
				yield d.totals
			yield from get_all_rows(d.get("rows") or [])
		else:
			yield d


def get_columns(group_by):
	labels = {"supplier": _("Supplier"), "item_code": _("Item")}

	# Codes need a short column and a name column beside them; names are shown in full
	named_by_code = {
		"supplier": frappe.defaults.get_global_default("supp_master_name") == "Naming Series",
		"item_code": frappe.defaults.get_global_default("item_naming_by") != "Item Name",
	}
	widths = {
		"supplier": 80 if named_by_code["supplier"] else 200,
		"item_code": 100 if named_by_code["item_code"] else 250,
	}
	show_name = any(named_by_code[f] for f in group_by)
	name_label = _("{0} Name").format(" / ".join(labels[f] for f in group_by))

	columns = [
		{"label": " / ".join(labels[f] for f in group_by), "fieldname": "reference", "fieldtype": "Dynamic Link",
			"options": "reference_type", "width": max(widths[f] for f in group_by)},
	]
	if show_name:
		columns.append({"label": name_label, "fieldname": "reference_name", "fieldtype": "Data", "width": 200})

	return columns + [
		{"label": _("Orders"), "fieldname": "orders", "fieldtype": "Int", "width": 70},
		{"label": _("Receipts"), "fieldname": "receipts", "fieldtype": "Int", "width": 80},
		{"label": _("Median Days"), "fieldname": "median_days", "fieldtype": "Int", "width": 95},
		{"label": _("Average Days"), "fieldname": "average_days", "fieldtype": "Float", "width": 95, "precision": 1},
		{"label": _("80th Percentile"), "fieldname": "percentile_80_days", "fieldtype": "Int", "width": 105},
		{"label": _("Min Days"), "fieldname": "min_days", "fieldtype": "Int", "width": 80},
		{"label": _("Max Days"), "fieldname": "max_days", "fieldtype": "Int", "width": 80},
		{"label": _("Median by Qty"), "fieldname": "median_days_by_qty", "fieldtype": "Int", "width": 100},
		{"label": _("Current Lead Time"), "fieldname": "current_days", "fieldtype": "Int", "width": 120},
		{"label": _("Suggested"), "fieldname": "suggested_days", "fieldtype": "Int", "width": 90},
	]
