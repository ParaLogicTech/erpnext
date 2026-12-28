import frappe
import frappe.permissions
from frappe import _
from frappe.desk.doctype.dock.dock import get_app_entry_set
from frappe.desk.reportview import build_match_conditions
from frappe.utils import comma_or


def check_doctype_read_permission(doctype):
	# Stock lookups that many forms share: the asking form's DocType comes from the client, and reading it is enough
	if not doctype:
		frappe.throw(_("Form DocType is required"), exc=frappe.PermissionError)
	frappe.has_permission(doctype, "read", throw=True)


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


def check_report_permission(report):
	if not has_report_permission(report):
		frappe.throw(_("You are not permitted to run {0}").format(_(report)), exc=frappe.PermissionError)


def has_report_permission(report):
	# Allowed to run the report, as frappe checks before running it
	doc = frappe.get_doc("Report", report)
	return bool(doc.is_permitted() and frappe.has_permission(doc.ref_doctype, "report"))


def check_is_system_user(user=None):
	# e.g. desk form lookups that return stock or prices: portal (website) users have their own APIs
	if not is_system_user(user):
		frappe.throw(_("Not permitted"), exc=frappe.PermissionError)


def is_system_user(user=None):
	return frappe.permissions.is_system_user(user)


def has_app_permission():
	"""Whether the user sees ERPNext's icon on the home screen: when they can open any of its workspaces"""
	return is_system_user() and bool(get_app_entry_set("erpnext"))


def check_valuation_read_permission():
	if not has_valuation_read_permission():
		frappe.throw(_("You do not have permission to view valuation"), exc=frappe.PermissionError)


def has_valuation_read_permission():
	# Valuation is cost data: never for portal (website) users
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


def check_gl_report_permission():
	# Reports built from GL Entry. Those meant for other roles (e.g. Accounts Receivable, HR's ledgers) don't call this
	frappe.has_permission("GL Entry", "read", throw=True)


def get_report_match_conditions(doctype, alias=None):
	# For a report's own query: frappe filters only the Link columns a report shows, not its totals or charts.
	# No read check: the report's roles decide who runs it
	conditions = build_match_conditions(doctype, require_read=False)
	if alias:
		conditions = conditions.replace(f"`tab{doctype}`", alias)

	return conditions
