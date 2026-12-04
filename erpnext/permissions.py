import frappe
import frappe.permissions
from frappe import _
from frappe.desk.reportview import build_match_conditions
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
	"""Reports built from GL Entry show accounting data only to users who can read GL Entry. Reports that read GL Entry
	but are meant for other roles don't call this, and their report roles decide: Accounts Receivable / Payable (+
	Summary), which list invoices' outstanding amounts, Employees Receivable (+ Summary), Employee Ledger Summary and
	Unpaid Expense Claim for HR, Sales Person Commission Summary, Budget Variance Report, and Sales Register (+ its
	regional variants), an invoice register. Stock and Account Value Comparison checks the valuation role instead."""
	frappe.has_permission("GL Entry", "read", throw=True)


def get_report_match_conditions(doctype, alias=None):
	"""The user's match conditions on `doctype` (User Permissions, owner-only roles, shares and permission query
	conditions), for a report's own query.

	frappe filters a report's rows only by the Link columns it shows, so totals, grouped rows and charts would still
	include other companies, cost centers, etc. Read on `doctype` isn't required: the report's roles decide who runs it
	(e.g. HR Users run Employees Receivable, which reads GL Entry).

	Returns "" or a condition to AND into the query, with % escaped for queries that take values.
	"""
	conditions = build_match_conditions(doctype, require_read=False)
	if alias:
		conditions = conditions.replace(f"`tab{doctype}`", alias)

	return conditions
