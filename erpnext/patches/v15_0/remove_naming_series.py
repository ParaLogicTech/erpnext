import frappe


def execute():
	# Naming series are managed in frappe's Document Naming Settings
	frappe.delete_doc("DocType", "Naming Series", ignore_missing=True, force=True)

	frappe.db.delete("Has Role", {"role": "Naming Series Editor"})
	frappe.delete_doc("Role", "Naming Series Editor", ignore_missing=True, force=True)
