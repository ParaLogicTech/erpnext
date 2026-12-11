# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from erpnext.stock.doctype.item_reorder_plan.reorder_planning import BIN_FIELDS
from erpnext.stock.doctype.item_reorder_plan.reorder_status import get_area_stock, get_class_colors, set_status

# Virtual fields: filled in when the form opens only, so loading plans elsewhere doesn't read stock
STOCK_FIELDS = (
	"actual_qty", "ordered_qty", "indented_qty", "reserved_qty", "projected_qty", "stock_value",
	"suggested_qty", "excess_qty", "excess_value", "stock_cover_months", "status",
)


class ItemReorderPlan(Document):
	def onload(self):
		self.update(get_live_values(self))
		self.set_onload("class_colors", get_class_colors())


def on_doctype_update():
	frappe.db.add_unique("Item Reorder Plan", ["item_code", "reorder_area"],
		constraint_name="unique_item_reorder_area")


def get_live_values(plan):
	"""The plan's live stock and status, as in Item Reorder Status"""
	row = frappe._dict({f: plan.get(f) for f in (
		"item_code", "reorder_area", "movement_class", "reorder_level", "max_level", "forecast", "valuation_rate",
	)})
	row.update(get_area_stock([row]).get((row.reorder_area, row.item_code)) or {f: 0 for f in BIN_FIELDS})
	set_status(row)

	return {f: row.get(f) for f in STOCK_FIELDS}
