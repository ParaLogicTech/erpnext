# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

# Assigned by the calculation, not by picks
FIXED_MOVEMENT_CLASSES = [
	{"movement_class": "New", "sort_order": 10, "is_system_generated": 1, "indicator_color": "cyan",
		"description": "First stocked recently, without enough months of demand to plan from"},
	{"movement_class": "Inactive", "sort_order": 90, "is_system_generated": 1, "indicator_color": "gray",
		"description": "No picks in the last 12 months once returns are taken off, and nothing in stock"},
]

DEFAULT_MOVEMENT_CLASSES = [
	{"movement_class": "Fast", "sort_order": 20, "indicator_color": "green"},
	{"movement_class": "Medium", "sort_order": 30, "indicator_color": "blue"},
	{"movement_class": "Slow", "sort_order": 40, "indicator_color": "orange"},
	{"movement_class": "On Demand", "sort_order": 50, "indicator_color": "purple",
		"description": "Used a few times a year: not kept in stock, ordered only against customer orders"},
	{"movement_class": "Dead", "sort_order": 60, "indicator_color": "red"},
]


class ItemMovementClass(Document):
	def on_update(self):
		# Colours are sent with boot
		frappe.cache.delete_key("bootinfo")

	def before_rename(self, old_name, new_name, merge=False):
		if self.is_system_generated:
			frappe.throw(_("Movement Class {0} is assigned by the system and can't be renamed")
				.format(frappe.bold(self.name)))

	def after_rename(self, old_name, new_name, merge=False):
		frappe.cache.delete_key("bootinfo")

	def on_trash(self):
		if self.is_system_generated:
			frappe.throw(_("Movement Class {0} is assigned by the system and can't be deleted")
				.format(frappe.bold(self.name)))

		frappe.cache.delete_key("bootinfo")


def create_default_movement_classes():
	for row in FIXED_MOVEMENT_CLASSES + DEFAULT_MOVEMENT_CLASSES:
		if frappe.db.exists("Item Movement Class", row["movement_class"]):
			continue

		doc = frappe.new_doc("Item Movement Class")
		doc.update(row)
		doc.description = doc.description or _("{0} moving items").format(row["movement_class"])
		doc.flags.ignore_permissions = True
		doc.insert()
