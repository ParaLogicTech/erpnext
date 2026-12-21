import frappe


def execute():
	frappe.delete_doc("Report", "Requested Items To Be Transferred", ignore_missing=True, force=True)
