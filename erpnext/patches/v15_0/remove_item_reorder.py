import frappe


def execute():
	"""The old reorder system (Item reorder levels, the daily auto Material Request) is replaced by stock reordering
	by area (Reorder Area, Item Reorder Plan, Reorder Proposal)"""
	frappe.delete_doc("DocType", "Item Reorder", ignore_missing=True, force=True)

	# Deleting a DocType leaves its role permissions behind
	frappe.db.delete("Custom DocPerm", {"parent": "Item Reorder"})

	frappe.db.delete("Singles", {"doctype": "Stock Settings", "field": ("in", ["auto_indent", "reorder_email_notify"])})
