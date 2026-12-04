import frappe
import frappe.permissions
from frappe import _
from frappe.utils import comma_or


def check_form_permission(*doctypes):
	if not has_form_permission(*doctypes):
		frappe.throw(_("You need permission to create or edit {0}").format(
			comma_or([_(doctype) for doctype in doctypes], add_quotes=False),
		), exc=frappe.PermissionError)


def has_form_permission(*doctypes):
	# Lookups that fill in a form: the user must be able to create or edit one of the forms that use them
	return any(
		frappe.has_permission(doctype, "create") or frappe.has_permission(doctype, "write")
		for doctype in doctypes
	)


def check_page_permission(page):
	if not has_page_permission(page):
		page_title = frappe.db.get_value("Page", page, "title") or page
		frappe.throw(_("You are not permitted to open {0}").format(_(page_title)), exc=frappe.PermissionError)


def has_page_permission(page):
	# Methods behind a desk page: the user must be allowed to open the page
	return bool(frappe.get_doc("Page", page).is_permitted())


def check_is_system_user(user=None):
	# e.g. desk form lookups that return stock or prices: portal (website) users have their own APIs
	if not is_system_user(user):
		frappe.throw(_("Not permitted"), exc=frappe.PermissionError)


def is_system_user(user=None):
	return frappe.permissions.is_system_user(user)


def check_valuation_read_permission():
	if not has_valuation_read_permission():
		frappe.throw(_("You do not have permission to view stock valuation"), exc=frappe.PermissionError)


def has_valuation_read_permission():
	# Stock valuation is cost data: never for portal (website) users
	if not is_system_user():
		return False

	show_amounts_role = frappe.db.get_single_value("Stock Settings", "restrict_stock_valuation_to_role")
	show_amounts = not show_amounts_role or show_amounts_role in frappe.get_roles()
	return show_amounts


def check_website_user_fields(values, allowed_fields, user=None):
	"""Methods that copy values from the request into a document: website users may only set the fields
	listed for them; desk users and integrations may set any."""
	if is_system_user(user):
		return

	not_allowed = sorted(set(values or {}) - set(allowed_fields))
	if not_allowed:
		frappe.throw(_("You are not permitted to set {0}").format(", ".join(not_allowed)), exc=frappe.PermissionError)
