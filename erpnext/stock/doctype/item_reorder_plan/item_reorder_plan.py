# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class ItemReorderPlan(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique("Item Reorder Plan", ["item_code", "reorder_area"],
		constraint_name="unique_item_reorder_area")
