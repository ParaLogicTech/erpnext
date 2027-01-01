import frappe
from frappe.utils import cint, create_batch, flt

from erpnext.stock.doctype.item_reorder_plan.reorder_planning import FIXED_NEW, get_area_warehouses, get_stock
from erpnext.stock.stock_availability import get_reservations_covered_by_production, set_availability

STATUS_ORDER = ["Backorder", "Out of Stock", "Low Stock", "On Order", "OK", "Excess", "No Levels"]


def get_area_stock(plans):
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
			covered_qty_map = get_reservations_covered_by_production(chunk, warehouses)
			covered_qty = {}
			for (item_code, _warehouse), qty_by_order in covered_qty_map.items():
				covered_qty[item_code] = covered_qty.get(item_code, 0) + sum(qty_by_order.values())

			for item_code, d in get_stock(warehouses, "item_code in %(item_codes)s", {"item_codes": chunk}).items():
				d.total_ordered_qty = flt(d.ordered_qty) + flt(d.planned_qty)
				d.total_reserved_qty = (flt(d.reserved_qty) + flt(d.packed_qty_for_customers)
					+ flt(d.reserved_qty_for_production) + flt(d.reserved_qty_for_sub_contract))
				d.reserved_qty_covered_by_production = covered_qty.get(item_code, 0)
				set_availability(d)
				stock[area_name, item_code] = d

	return stock


def get_non_orderable_items(item_codes):
	non_orderable = set()
	for chunk in create_batch(list(item_codes), 5000):
		non_orderable.update(frappe.get_all("Item", filters={"name": ["in", chunk]},
			or_filters={"default_material_request_type": "Customer Provided", "disabled": 1}, pluck="name"))
	return non_orderable


def get_class_colors():
	return dict(frappe.get_all("Item Movement Class", fields=["name", "indicator_color"], as_list=1))


def set_status(row):
	# Levels can be from before the item was disabled
	has_levels = not row.is_non_orderable and (flt(row.reorder_level) > 0 or flt(row.max_level) > 0)
	needs_order = not row.is_non_orderable and not cint(row.excluded_from_reordering) and (
		flt(row.projected_qty) < flt(row.reorder_level)
		or (has_levels and flt(row.projected_qty) <= flt(row.reorder_level))
	)

	# Float leftovers round to 0
	precision = frappe.get_precision("Item Reorder Plan", "suggested_qty")
	row.suggested_qty = 0
	if needs_order:
		shortfall = flt(row.max_level) - flt(row.projected_qty)
		row.suggested_qty = flt(max(shortfall, 0), precision)
	needs_order = needs_order and row.suggested_qty > 0

	usable_qty = flt(flt(row.actual_qty) - flt(row.expired_qty), precision)

	# Their stock isn't excess
	is_excess_possible = row.movement_class != FIXED_NEW and not cint(row.excluded_from_reordering)
	row.excess_qty = max(flt(row.available_qty) - flt(row.max_level), 0) if is_excess_possible else 0
	row.excess_value = flt(row.excess_qty * flt(row.valuation_rate), 2)
	row.stock_cover_months = flt(usable_qty / flt(row.forecast), 1) if flt(row.forecast) > 0 else None

	if needs_order and not has_levels:
		row.status = "Backorder"
	elif needs_order:
		row.status = "Out of Stock" if usable_qty <= 0 else "Low Stock"
	elif is_on_order(row, has_levels, usable_qty):
		row.status = "On Order"
	elif row.excess_qty > 0:
		row.status = "Excess"
	elif not has_levels:
		row.status = "No Levels"
	else:
		row.status = "OK"


def is_on_order(row, has_levels, usable_qty):
	if has_levels:
		return usable_qty <= flt(row.reorder_level) and flt(row.projected_qty) > usable_qty

	return flt(row.available_qty) <= 0 and flt(row.projected_qty) > flt(row.available_qty)
