import frappe


def execute():
	# Deleting the report also deletes its Custom Role
	frappe.delete_doc("Report", "Gross and Net Profit Report", ignore_missing=True, force=True)
	frappe.db.delete("Property Setter", {"doc_type": "Account", "field_name": "include_in_gross"})
