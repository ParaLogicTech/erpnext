# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.desk.query_report import group_report_data
from frappe.utils import add_months, cint, cstr, flt, format_date, getdate
from frappe.utils.nestedset import get_descendants_of

from erpnext.permissions import has_valuation_read_permission
from erpnext.stock.reorder.planning import (
	FIXED_NEW,
	MONTHS,
	chunks,
	get_area_warehouses,
	get_item_details,
)

BIN_FIELDS = [
	"actual_qty", "ordered_qty", "indented_qty", "planned_qty", "reserved_qty", "reserved_qty_for_production",
	"reserved_qty_for_sub_contract", "projected_qty", "stock_value",
]


GROUP_FIELDS = {
	"Group by Reorder Area": "reorder_area",
	"Group by Class": "movement_class",
	"Group by Status": "status",
	"Group by Item": "item_code",
	"Group by Item Group": "item_group",
	"Group by Brand": "brand",
	"Group by Default Supplier": "default_supplier",
}

STATUS_ORDER = ["Backorder", "Out of Stock", "Low Stock", "OK", "Excess", "No Levels", "No Rate"]

# The DocType a group row's Reference links to: none for statuses
GROUP_DOCTYPES = {
	"reorder_area": "Reorder Area",
	"movement_class": "Item Movement Class",
	"item_code": "Item",
	"item_group": "Item Group",
	"brand": "Brand",
	"default_supplier": "Supplier",
}

# Copied onto an item's group row, so it reads like the item's own rows
ITEM_FIELDS = (
	"item_name", "stock_uom", "item_group", "brand", "default_supplier", "default_supplier_name",
	"disable_item_formatter",
)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	data = get_data(filters)
	show_value = has_valuation_read_permission()
	chart = get_chart(data, filters, show_value)
	show_item_name = frappe.defaults.get_global_default("item_naming_by") != "Item Name"
	columns = get_columns(filters, show_item_name)
	group_by = get_group_by(filters)
	if group_by:
		data = get_grouped_data(columns, data, group_by)
		# The Reference column holds the groups and, under them, the items
		columns = [c for c in columns if c["fieldname"] != "item_code"]
		columns.insert(0, {"label": _("Reference"), "fieldname": "reference", "fieldtype": "Dynamic Link",
			"options": "reference_type", "width": 160})

	# Cost data: drop the columns and the values themselves, so they never reach the browser
	if not show_value:
		value_fields = [c["fieldname"] for c in columns if c.get("is_value")]
		columns = [c for c in columns if not c.get("is_value")]
		for row in get_all_rows(data):
			for fieldname in value_fields:
				row.pop(fieldname, None)

	return columns, data, None, chart


def get_data(filters):
	plans = get_plans(filters)
	if not plans:
		return []

	items = get_item_details(list({d.item_code for d in plans}))
	show_item_name = frappe.defaults.get_global_default("item_naming_by") != "Item Name"
	item_groups = None
	if filters.item_group:
		item_groups = set(get_descendants_of("Item Group", filters.item_group) + [filters.item_group])

	plans = [
		d for d in plans
		if items.get(d.item_code)
		and (not item_groups or items[d.item_code].item_group in item_groups)
		and (not filters.brand or items[d.item_code].get("brand") == filters.brand)
	]
	stock = get_area_stock(plans)
	class_colors = dict(frappe.get_all("Item Movement Class", fields=["name", "indicator_color"], as_list=1))

	data = []
	for plan in plans:
		item = items[plan.item_code]
		row = frappe._dict(plan)
		row.disable_item_formatter = cint(show_item_name)
		row.movement_class_color = class_colors.get(plan.movement_class)
		row.item_group = item.item_group
		row.brand = item.get("brand")
		row.update(stock.get((plan.reorder_area, plan.item_code)) or {f: 0 for f in BIN_FIELDS})
		set_status(row)
		if filters.status and row.status != filters.status:
			continue
		if not matches_items_filter(row, filters.items_filter):
			continue

		data.append(row)

	set_supplier_names(data)
	return data


def set_supplier_names(data):
	suppliers = list({d.default_supplier for d in data if d.default_supplier})
	if not suppliers:
		return

	names = dict(frappe.get_all("Supplier", filters={"name": ["in", suppliers]}, fields=["name", "supplier_name"],
		as_list=1))
	for d in data:
		d.default_supplier_name = names.get(d.default_supplier)


def get_chart(data, filters, show_value):
	"""Monthly demand of the items shown: in qty when they share a unit, else in value at today's valuation rates"""
	if not data:
		return None

	if len({d.stock_uom for d in data}) == 1:
		title = _("Monthly Demand ({0})").format(_(data[0].stock_uom))
		fieldtype, currency = "Float", None

		def get_factor(d):
			return 1
	elif show_value:
		title = _("Monthly Demand Value")
		fieldtype, currency = "Currency", frappe.get_cached_value("Company", filters.company, "default_currency")

		def get_factor(d):
			return flt(d.valuation_rate)
	else:
		return None

	# Month names when every plan was calculated in the same month, so their months line up
	calculation_months = {getdate(d.calculated_on).replace(day=1) for d in data if d.calculated_on}
	if len(calculation_months) == 1:
		calculation_month = calculation_months.pop()
		labels = [format_date(add_months(calculation_month, -i), "MMM yy") for i in range(MONTHS, 0, -1)]
	else:
		labels = [_("M-{0}").format(i) for i in range(MONTHS, 0, -1)]

	values = [flt(sum(flt(d.get(f"m{i:02}")) * get_factor(d) for d in data), 2) for i in range(MONTHS, 0, -1)]
	forecast = flt(sum(flt(d.forecast) * get_factor(d) for d in data), 2)

	return {
		"title": title,
		# A bar chart, with the forecast drawn as a line: "axis-mixed" is a line chart, whose axis doesn't start at 0
		"type": "bar",
		"fieldtype": fieldtype,
		"options": currency,
		"colors": ["blue", "orange"],
		"lineOptions": {"hideDots": 1},
		"data": {
			"labels": labels,
			"datasets": [
				{"name": _("Demand"), "values": values, "chartType": "bar"},
				{"name": _("Forecast (Monthly)"), "values": [forecast] * MONTHS, "chartType": "line"},
			],
		},
	}


def get_group_by(filters):
	group_by = []
	for level in ("group_by_1", "group_by_2"):
		group_field = GROUP_FIELDS.get(filters.get(level))
		if group_field and group_field not in group_by:
			group_by.append(group_field)

	return group_by


def get_grouped_data(columns, data, group_by):
	# The same columns as the bottom total row
	total_fields = [
		c["fieldname"] for c in columns
		if c["fieldtype"] in ("Float", "Int", "Currency") and not c.get("disable_total")
	]

	def calculate_group_totals(rows, group_field, group_value, grouped_by):
		totals = frappe._dict(grouped_by)
		for f in total_fields:
			totals[f] = sum(flt(d.get(f)) for d in rows)

		# Cover from values, so it reads across items with different units
		usage_value = sum(flt(d.forecast) * flt(d.valuation_rate) for d in rows)
		totals.months_cover = flt(totals.get("stock_value") / usage_value, 1) if usage_value else None

		totals.reference_type = GROUP_DOCTYPES.get(group_field)
		if group_value and totals.reference_type:
			totals.reference = group_value
		else:
			# Plain text: statuses and empty groups. Statuses are fixed keys, shown translated
			totals.reference = "'{0}'".format(_(group_value) if group_value else _("Not Set"))

		if group_field == "item_code":
			for f in ITEM_FIELDS:
				totals[f] = rows[0].get(f)
		if group_field == "movement_class":
			totals.movement_class_color = rows[0].get("movement_class_color")
		return totals

	# Groups keep the order their rows are first seen in
	class_order = dict(frappe.get_all("Item Movement Class", fields=["name", "sort_order"], as_list=1))

	def sort_key(d):
		key = []
		for f in group_by:
			if f == "status":
				key.append((STATUS_ORDER.index(d.status) if d.status in STATUS_ORDER else 99, ""))
			elif f == "movement_class":
				key.append((cint(class_order.get(d.movement_class, 999)), ""))
			else:
				key.append((0, cstr(d.get(f)).lower()))
		return key

	data = sorted(data, key=sort_key)

	# Rows under the groups reference their item
	for d in data:
		d.reference_type = "Item"
		d.reference = d.item_code

	return group_report_data(data, group_by, calculate_totals=calculate_group_totals)


def get_all_rows(data):
	for d in data:
		if d.get("_isGroup"):
			if d.get("totals"):
				yield d.totals
			yield from get_all_rows(d.get("rows") or [])
		else:
			yield d


def set_status(row):
	"""Status, suggested qty and excess, from the plan's levels and live projected qty"""
	has_levels = flt(row.reorder_level) > 0 or flt(row.max_level) > 0
	needs_order = flt(row.projected_qty) < flt(row.reorder_level) or (
		has_levels and flt(row.projected_qty) <= flt(row.reorder_level)
	)

	row.suggested_qty = max(flt(row.max_level) - flt(row.projected_qty), 0) if needs_order else 0

	# New items have no levels yet, so their stock isn't excess
	row.excess_qty = max(flt(row.actual_qty) - flt(row.max_level), 0) if row.movement_class != FIXED_NEW else 0
	row.excess_value = flt(row.excess_qty * flt(row.valuation_rate), 2)
	row.months_cover = flt(flt(row.actual_qty) / flt(row.forecast), 1) if flt(row.forecast) > 0 else None

	if flt(row.valuation_rate) <= 0:
		row.status = "No Rate"
	elif needs_order and not has_levels:
		# Reserved for customers but not covered by stock or open orders: ordered only against these
		row.status = "Backorder"
	elif needs_order:
		row.status = "Out of Stock" if flt(row.actual_qty) <= 0 else "Low Stock"
	elif row.excess_qty > 0:
		row.status = "Excess"
	elif not has_levels:
		row.status = "No Levels"
	else:
		row.status = "OK"


def matches_items_filter(row, items_filter):
	if items_filter == "Stocked":
		return flt(row.reorder_level) > 0
	if items_filter == "With Stock":
		return flt(row.actual_qty) > 0
	if items_filter == "To Order":
		return flt(row.suggested_qty) > 0
	if items_filter == "With Excess":
		return flt(row.excess_qty) > 0
	return True


def get_plans(filters):
	plan_filters = {}
	for f in ("company", "branch", "reorder_area", "item_code", "movement_class", "default_supplier"):
		if filters.get(f):
			plan_filters[f] = filters.get(f)

	fields = [
		"name", "item_code", "item_name", "stock_uom", "reorder_area", "company", "movement_class",
		"picks_12m", "qty_12m", "forecast", "lead_time_days", "lead_time_source", "default_supplier", "valuation_rate",
		"coverage_months", "safety_stock", "reorder_level", "max_level", "dismissed_until_movement",
		"calculated_on",
	] + [f"m{i:02}" for i in range(1, MONTHS + 1)]

	return frappe.get_list("Item Reorder Plan", filters=plan_filters, fields=fields,
		order_by="reorder_area, item_code")


def get_area_stock(plans):
	"""Bin quantities summed over each area's warehouses, keyed by (area, item_code)"""
	items_by_area = {}
	for plan in plans:
		items_by_area.setdefault(plan.reorder_area, set()).add(plan.item_code)

	sum_fields = ", ".join(f"sum({f}) as {f}" for f in BIN_FIELDS)

	stock = {}
	for area_name, item_codes in items_by_area.items():
		area = frappe.get_cached_doc("Reorder Area", area_name)
		warehouses = get_area_warehouses(area)
		if not warehouses:
			continue

		for chunk in chunks(sorted(item_codes), 5000):
			for d in frappe.db.sql(f"""
				select item_code, {sum_fields}
				from `tabBin`
				where warehouse in %s and item_code in %s
				group by item_code
			""", (warehouses, chunk), as_dict=1):
				stock[area_name, d.item_code] = d

	return stock


def get_columns(filters, show_item_name=True):
	# Supplier codes need a short column and a name column beside them, as in other reports
	supplier_by_code = frappe.defaults.get_global_default("supp_master_name") == "Naming Series"

	columns = [
		{"label": _("Item Code"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item",
			"width": 100 if show_item_name else 250},
		{"label": _("Item Name"), "fieldname": "item_name", "fieldtype": "Data", "width": 200},
		{"label": _("Reorder Area"), "fieldname": "reorder_area", "fieldtype": "Link", "options": "Reorder Area",
			"width": 120},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 100},
		{"label": _("Class"), "fieldname": "movement_class", "fieldtype": "Link", "options": "Item Movement Class",
			"width": 100},
		{"label": _("Picks (1Y)"), "fieldname": "picks_12m", "fieldtype": "Int", "width": 70},
		{"label": _("Qty (1Y)"), "fieldname": "qty_12m", "fieldtype": "Float", "width": 80},
		{"label": _("UOM"), "fieldname": "stock_uom", "fieldtype": "Link", "options": "UOM", "width": 50},
	]

	if cint(filters.show_monthly):
		columns += [
			{"label": _("M-{0}").format(i), "fieldname": f"m{i:02}", "fieldtype": "Float", "width": 60}
			for i in range(1, MONTHS + 1)
		]

	columns += [
		{"label": _("Forecast (Monthly)"), "fieldname": "forecast", "fieldtype": "Float", "width": 80},
		{"label": _("Lead Time"), "fieldname": "lead_time_days", "fieldtype": "Int", "width": 70, "disable_total": True},
		{"label": _("Safety Stock"), "fieldname": "safety_stock", "fieldtype": "Float", "width": 90, "disable_total": True},
		{"label": _("Reorder Level"), "fieldname": "reorder_level", "fieldtype": "Float", "width": 95, "disable_total": True},
		{"label": _("Max Level"), "fieldname": "max_level", "fieldtype": "Float", "width": 80, "disable_total": True},
		{"label": _("In Stock"), "fieldname": "actual_qty", "fieldtype": "Float", "width": 80},
		{"label": _("Months Cover"), "fieldname": "months_cover", "fieldtype": "Float", "width": 75, "precision": 1,
			"disable_total": True},
		{"label": _("Ordered Qty"), "fieldname": "ordered_qty", "fieldtype": "Float", "width": 95},
		{"label": _("Requested Qty"), "fieldname": "indented_qty", "fieldtype": "Float", "width": 105},
		{"label": _("Reserved Qty"), "fieldname": "reserved_qty", "fieldtype": "Float", "width": 95},
		{"label": _("Projected Qty"), "fieldname": "projected_qty", "fieldtype": "Float", "width": 95},
		{"label": _("Suggested Qty"), "fieldname": "suggested_qty", "fieldtype": "Float", "width": 95},
		{"label": _("Excess Qty"), "fieldname": "excess_qty", "fieldtype": "Float", "width": 90},
		{"label": _("Valuation Rate"), "fieldname": "valuation_rate", "fieldtype": "Currency", "width": 100, "is_value": True, "disable_total": True},
		{"label": _("Stock Value"), "fieldname": "stock_value", "fieldtype": "Currency", "width": 110, "is_value": True},
		{"label": _("Excess Value"), "fieldname": "excess_value", "fieldtype": "Currency", "width": 110, "is_value": True},
		{"label": _("Default Supplier"), "fieldname": "default_supplier", "fieldtype": "Link", "options": "Supplier",
			"width": 80 if supplier_by_code else 180},
		*([{"label": _("Default Supplier Name"), "fieldname": "default_supplier_name", "fieldtype": "Data",
			"width": 180}] if supplier_by_code else []),
		{"label": _("Lead Time From"), "fieldname": "lead_time_source", "fieldtype": "Data", "width": 110},
		{"label": _("Item Group"), "fieldname": "item_group", "fieldtype": "Link", "options": "Item Group",
			"width": 100},
		{"label": _("Brand"), "fieldname": "brand", "fieldtype": "Link", "options": "Brand", "width": 100},
		{"label": _("Dismissed"), "fieldname": "dismissed_until_movement", "fieldtype": "Check", "width": 70},
	]

	return columns
