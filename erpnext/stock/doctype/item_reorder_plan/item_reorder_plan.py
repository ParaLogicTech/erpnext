# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from erpnext.stock.doctype.item_reorder_plan.reorder_planning import BIN_FIELDS
from erpnext.stock.doctype.item_reorder_plan.reorder_status import (
	get_area_stock,
	get_class_colors,
	get_non_orderable_items,
	set_status,
)

# Filled only when the form opens
STOCK_FIELDS = (
	"actual_qty", "expired_qty", "total_ordered_qty", "indented_qty", "in_transit_qty", "total_reserved_qty", "projected_qty",
	"available_qty", "stock_value", "suggested_qty", "excess_qty", "excess_value", "stock_cover_months", "status",
)


class ItemReorderPlan(Document):
	def onload(self):
		self.update(get_live_values(self))
		self.set_onload("class_colors", get_class_colors())


def on_doctype_update():
	frappe.db.add_unique("Item Reorder Plan", ["item_code", "reorder_area"],
		constraint_name="unique_item_reorder_area")


def has_permission(doc, ptype=None, user=None, debug=False):
	return frappe.has_permission("Reorder Area", "read", doc.reorder_area, user=user)


def get_permission_query_conditions(user=None):
	areas = get_permitted_areas(user)
	if areas is None:
		return ""
	if not areas:
		return "1=0"

	return "`tabItem Reorder Plan`.reorder_area in ({})".format(", ".join(frappe.db.escape(d) for d in areas))


def get_permitted_areas(user=None):
	# None: every area
	user = user or frappe.session.user

	def generator():
		areas = frappe.get_list("Reorder Area", pluck="name", user=user, limit_page_length=0)
		return None if len(areas) == frappe.db.count("Reorder Area") else areas

	return frappe.local_cache("permitted_reorder_areas", user, generator)


def get_live_values(plan):
	row = frappe._dict({f: plan.get(f) for f in (
		"item_code", "reorder_area", "movement_class", "reorder_level", "max_level", "forecast", "valuation_rate",
		"excluded_from_reordering",
	)})
	row.update(get_area_stock([row]).get((row.reorder_area, row.item_code)) or {f: 0 for f in BIN_FIELDS})
	row.is_non_orderable = row.item_code in get_non_orderable_items([row.item_code])
	set_status(row)

	return {f: row.get(f) for f in STOCK_FIELDS}
