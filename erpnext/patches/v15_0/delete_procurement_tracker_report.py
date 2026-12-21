import frappe


def execute():
	frappe.delete_doc("Report", "Procurement Tracker", ignore_missing=True, force=True)
