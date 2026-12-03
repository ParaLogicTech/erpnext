import frappe


def check_form_permission(*doctypes):
	# Lookups that fill in a form: the user must be able to create or edit one of the forms that use them
	for doctype in doctypes:
		if frappe.has_permission(doctype, "create") or frappe.has_permission(doctype, "write"):
			return

	raise frappe.PermissionError


def check_page_permission(page):
	# Methods behind a desk page: the user must be allowed to open the page
	if not frappe.get_doc("Page", page).is_permitted():
		raise frappe.PermissionError
