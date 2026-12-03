import frappe


def execute():
	for name in ("pos", "point-of-sale"):
		frappe.delete_doc("Page", name, ignore_missing=True, delete_permanently=True)
