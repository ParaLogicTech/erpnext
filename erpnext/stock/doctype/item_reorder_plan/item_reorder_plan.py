# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from erpnext.stock.reorder.planning import BIN_FIELDS
from erpnext.stock.reorder.status import get_area_stock, set_status

# Virtual fields: filled in by the form only, so loading plans elsewhere doesn't read stock
STOCK_FIELDS = (
	"actual_qty", "ordered_qty", "indented_qty", "reserved_qty", "projected_qty", "stock_value",
	"suggested_qty", "excess_qty", "excess_value", "stock_cover_months", "status",
)


class ItemReorderPlan(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique("Item Reorder Plan", ["item_code", "reorder_area"],
		constraint_name="unique_item_reorder_area")


@frappe.whitelist()
def get_live_values_for_form(name: str) -> dict:
	"""The plan's live stock and status, as in Item Reorder Status"""
	frappe.has_permission("Item Reorder Plan", "read", name, throw=True)
	plan = frappe.db.get_value("Item Reorder Plan", name,
		["item_code", "reorder_area", "movement_class", "reorder_level", "max_level", "forecast", "valuation_rate"],
		as_dict=1)

	row = frappe._dict(plan)
	row.update(get_area_stock([plan]).get((plan.reorder_area, plan.item_code)) or {f: 0 for f in BIN_FIELDS})
	set_status(row)

	return {f: row.get(f) for f in STOCK_FIELDS}
