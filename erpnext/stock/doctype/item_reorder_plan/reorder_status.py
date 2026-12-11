import frappe
from frappe.utils import create_batch, flt

from erpnext.stock.doctype.item_reorder_plan.reorder_planning import FIXED_NEW, get_area_warehouses, get_stock

STATUS_ORDER = ["Backorder", "Out of Stock", "Low Stock", "On Order", "OK", "Excess", "No Levels"]


def get_area_stock(plans):
	"""Bin quantities summed over each area's warehouses, keyed by (area, item_code)"""
	items_by_area = {}
	for plan in plans:
		items_by_area.setdefault(plan.reorder_area, set()).add(plan.item_code)

	stock = {}
	for area_name, item_codes in items_by_area.items():
		area = frappe.get_cached_doc("Reorder Area", area_name)
		warehouses = get_area_warehouses(area)
		if not warehouses:
			continue

		for chunk in create_batch(sorted(item_codes), 5000):
			for item_code, d in get_stock(warehouses, "item_code in %(item_codes)s", {"item_codes": chunk}).items():
				stock[area_name, item_code] = d

	return stock


def get_class_colors():
	return dict(frappe.get_all("Item Movement Class", fields=["name", "indicator_color"], as_list=1))


def set_status(row):
	"""Status, suggested qty and excess, from the plan's levels and live projected qty"""
	has_levels = flt(row.reorder_level) > 0 or flt(row.max_level) > 0
	needs_order = flt(row.projected_qty) < flt(row.reorder_level) or (
		has_levels and flt(row.projected_qty) <= flt(row.reorder_level)
	)

	# As shown: a shortfall that rounds to 0 (float leftovers in stock quantities) is nothing to order
	precision = frappe.get_precision("Item Reorder Plan", "suggested_qty")
	row.suggested_qty = flt(max(flt(row.max_level) - flt(row.projected_qty), 0), precision) if needs_order else 0
	needs_order = needs_order and row.suggested_qty > 0

	# Excess is free stock above the max level: stock reserved for customers is theirs, e.g. an item ordered for a
	# customer and waiting for delivery. New items have no levels yet, so their stock isn't excess.
	free_qty = flt(row.actual_qty) - flt(row.reserved_qty)
	row.excess_qty = max(free_qty - flt(row.max_level), 0) if row.movement_class != FIXED_NEW else 0
	row.excess_value = flt(row.excess_qty * flt(row.valuation_rate), 2)
	row.stock_cover_months = flt(flt(row.actual_qty) / flt(row.forecast), 1) if flt(row.forecast) > 0 else None

	if needs_order and not has_levels:
		# Reserved for customers but not covered by stock or open orders: ordered only against these
		row.status = "Backorder"
	elif needs_order:
		row.status = "Out of Stock" if flt(row.actual_qty) <= 0 else "Low Stock"
	elif is_on_order(row, has_levels):
		row.status = "On Order"
	elif row.excess_qty > 0:
		row.status = "Excess"
	elif not has_levels:
		row.status = "No Levels"
	else:
		row.status = "OK"


def is_on_order(row, has_levels):
	"""Nothing more to order, but only because open orders and requests cover the shelf: stock in hand is at or
	below the reorder level; without levels, nothing is free on hand (stock at or below what's reserved for
	customers) and something is coming"""
	if has_levels:
		return flt(row.actual_qty) <= flt(row.reorder_level) and flt(row.projected_qty) > flt(row.actual_qty)

	free_qty = flt(row.actual_qty) - flt(row.reserved_qty)
	return free_qty <= 0 and flt(row.projected_qty) > free_qty
