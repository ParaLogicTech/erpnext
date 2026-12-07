# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.desk.query_report import group_report_data
from frappe.utils import cint, flt

from erpnext.permissions import has_valuation_read_permission
from erpnext.stock.report.item_reorder_status.item_reorder_status import (
	STATUS_ORDER,
)
from erpnext.stock.report.item_reorder_status.item_reorder_status import (
	get_data as get_reorder_status_data,
)

GROUP_FIELDS = {"Group by Class": "movement_class", "Group by Status": "status"}

# Columns that only read well with a class level
CLASS_ONLY_COLUMNS = ("stocked_items", "out_of_stock", "backorders", "months_cover")


def execute(filters=None):
	filters = frappe._dict(filters or {})
	filters.pop("status", None)
	filters.pop("movement_class", None)
	group_by = get_group_by(filters)

	columns = get_columns(group_by)
	data = get_data(filters, group_by)

	# Cost data: drop the columns and the values themselves, so they never reach the browser
	if not has_valuation_read_permission():
		value_fields = [c["fieldname"] for c in columns if c.get("is_value")]
		columns = [c for c in columns if not c.get("is_value")]
		for row in get_total_rows(data):
			for fieldname in value_fields:
				row.pop(fieldname, None)

	return columns, data


def get_group_by(filters):
	group_by = []
	for level in ("group_by_1", "group_by_2"):
		group_field = GROUP_FIELDS.get(filters.get(level))
		if group_field and group_field not in group_by:
			group_by.append(group_field)

	return group_by or ["movement_class"]


def get_data(filters, group_by):
	rows = get_reorder_status_data(filters)
	class_details = {
		d.name: d for d in frappe.get_all("Item Movement Class", fields=["name", "sort_order", "indicator_color"])
	}

	for d in rows:
		d.movement_class = d.movement_class or _("Not Set")

	# Groups keep the order rows are first seen in
	def sort_key(d):
		return [
			cint(class_details.get(d.movement_class, {}).get("sort_order", 999)) if f == "movement_class"
			else (STATUS_ORDER.index(d.status) if d.status in STATUS_ORDER else 99)
			for f in group_by
		]

	rows = sorted(rows, key=sort_key)
	grouped = group_report_data(rows, group_by, calculate_totals=calculate_group_totals, totals_only=True)

	top_rows = [g.totals if g.get("_isGroup") else g for g in grouped]
	total_picks = sum(d.picks for d in top_rows)
	total_value = sum(d.stock_value for d in top_rows)

	for d in get_total_rows(grouped):
		d.picks_percent = flt(d.picks / total_picks * 100, 2) if total_picks else 0
		d.stock_value_percent = flt(d.stock_value / total_value * 100, 2) if total_value else 0
		# How long the stock lasts at the forecast usage: blank when there is no usage
		d.months_cover = flt(d.stock_value / d.usage_value, 1) if d.usage_value else None
		if d.group_field == "movement_class":
			d.indicator_color = class_details.get(d.group_value, {}).get("indicator_color")

	return grouped


def get_total_rows(grouped):
	"""Every total row: the group rows of the first level and the rows under them"""
	for g in grouped:
		if g.get("_isGroup"):
			if g.get("totals"):
				yield g.totals
			yield from get_total_rows(g.get("rows") or [])
		else:
			yield g


def calculate_group_totals(rows, group_field, group_value, grouped_by):
	totals = frappe._dict(grouped_by)
	totals.update({
		"group_field": group_field,
		"group_value": group_value,
		"item_count": len(rows),
		"stocked_items": sum(1 for d in rows if flt(d.reorder_level) > 0),
		"items_with_stock": sum(1 for d in rows if flt(d.actual_qty) > 0),
		"out_of_stock": sum(1 for d in rows if d.status == "Out of Stock"),
		"backorders": sum(1 for d in rows if d.status == "Backorder"),
		"items_to_order": sum(1 for d in rows if flt(d.suggested_qty) > 0),
		"picks": sum(max(cint(d.picks_12m), 0) for d in rows),
		"stock_value": sum(flt(d.stock_value) for d in rows),
		"usage_value": sum(flt(d.forecast) * flt(d.valuation_rate) for d in rows),
		"excess_value": sum(flt(d.excess_value) for d in rows),
		"suggested_value": sum(flt(d.suggested_qty) * flt(d.valuation_rate) for d in rows),
	})
	return totals


def get_columns(group_by):
	labels = {"movement_class": _("Class"), "status": _("Status")}
	group_label = " / ".join(labels[f] for f in group_by)

	columns = [
		{"label": group_label, "fieldname": "group_value", "fieldtype": "Data", "width": 160 if len(group_by) > 1 else 110},
		{"label": _("Items"), "fieldname": "item_count", "fieldtype": "Int", "width": 65},
		{"label": _("Stocked Items"), "fieldname": "stocked_items", "fieldtype": "Int", "width": 100},
		{"label": _("Items with Stock"), "fieldname": "items_with_stock", "fieldtype": "Int", "width": 110},
		{"label": _("Out of Stock"), "fieldname": "out_of_stock", "fieldtype": "Int", "width": 90},
		{"label": _("Backorders"), "fieldname": "backorders", "fieldtype": "Int", "width": 85},
		{"label": _("Items to Order"), "fieldname": "items_to_order", "fieldtype": "Int", "width": 100},
		{"label": _("Picks (1Y)"), "fieldname": "picks", "fieldtype": "Int", "width": 85},
		{"label": _("% of Picks"), "fieldname": "picks_percent", "fieldtype": "Percent", "width": 85, "disable_total": True},
		{"label": _("Stock Value"), "fieldname": "stock_value", "fieldtype": "Currency", "width": 115, "is_value": True},
		{"label": _("% of Stock Value"), "fieldname": "stock_value_percent", "fieldtype": "Percent", "width": 115, "is_value": True, "disable_total": True},
		{"label": _("Monthly Usage Value"), "fieldname": "usage_value", "fieldtype": "Currency", "width": 140, "is_value": True},
		{"label": _("Months Cover"), "fieldname": "months_cover", "fieldtype": "Float", "width": 100, "precision": 1,
			"disable_total": True},
		{"label": _("Excess Value"), "fieldname": "excess_value", "fieldtype": "Currency", "width": 115, "is_value": True},
		{"label": _("Value to Order"), "fieldname": "suggested_value", "fieldtype": "Currency", "width": 115, "is_value": True},
	]

	if "movement_class" not in group_by:
		columns = [c for c in columns if c["fieldname"] not in CLASS_ONLY_COLUMNS]

	return columns
