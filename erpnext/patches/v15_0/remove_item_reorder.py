import frappe


def execute():
	frappe.delete_doc("DocType", "Item Reorder", ignore_missing=True, force=True)

	# Deleting a DocType leaves its role permissions behind
	frappe.db.delete("Custom DocPerm", {"parent": "Item Reorder"})

	frappe.db.delete("Singles", {"doctype": "Stock Settings", "field": ("in", ["auto_indent", "reorder_email_notify"])})
