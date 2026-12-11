import frappe
import frappe.permissions
from frappe import _
from frappe.desk.reportview import build_match_conditions
from frappe.utils import cint, comma_or, cstr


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


# Valuation fields (rates, amounts, stock value) are on this permlevel. Its permission rows aren't stored: they're
# added to the meta by get_valuation_permissions, following Stock Settings' Restrict Valuation to Role.
# Levels above 9 aren't offered in Role Permissions Manager, so no rule can be added there by hand.
VALUATION_PERMLEVEL = 10


def get_valuation_permissions(meta):
	"""additional_doctype_permissions hook: with a valuation role set, only that role reads and writes valuation
	fields; without one, every role with access to the DocType does."""
	return _get_valuation_permissions(meta, fallback_permlevel=0)


def get_level_1_valuation_permissions(meta):
	# For DocTypes whose valuation fields were on level 1 (Item, Project): without a role they stay with the roles
	# that have level 1
	return _get_valuation_permissions(meta, fallback_permlevel=1)


def _get_valuation_permissions(meta, fallback_permlevel):
	# Reads the meta's own rows (the DocType's, or the site's Custom DocPerm): loading the meta here would loop
	role = frappe.db.get_single_value("Stock Settings", "restrict_stock_valuation_to_role")
	if role:
		return [{"role": role, "permlevel": VALUATION_PERMLEVEL, "read": 1, "write": 1}]

	return [
		{"role": d.role, "permlevel": VALUATION_PERMLEVEL, "read": d.read, "write": d.write}
		for d in meta.permissions
		if cint(d.permlevel) == fallback_permlevel and (d.read or d.write)
	]


def clear_valuation_permissions_cache():
	# The rows are cached with each DocType's meta
	valuation_hooks = ("erpnext.permissions.get_valuation_permissions", "erpnext.permissions.get_level_1_valuation_permissions")
	for doctype, hooks in frappe.get_hooks("additional_doctype_permissions", {}).items():
		if any(hook in valuation_hooks for hook in hooks):
			frappe.clear_cache(doctype=doctype)


def can_set_valuation(doc):
	# As frappe's reset of fields the user can't write: skipped with ignore_permissions and for Administrator
	if doc.flags.ignore_permissions or frappe.session.user == "Administrator":
		return True

	return VALUATION_PERMLEVEL in doc.get_permlevel_access("write")


def get_rows_to_refill(doc, table_fieldname, compare_fields):
	"""Rows of a document being saved that are new, or whose compare_fields changed since it was last saved: their
	valuation fields hold no stored value the user is allowed to keep."""
	doc_before_save = doc.get_doc_before_save()
	stored_rows = {d.name: d for d in doc_before_save.get(table_fieldname)} if doc_before_save else {}

	rows = []
	for d in doc.get(table_fieldname):
		stored_row = stored_rows.get(d.name)
		if not stored_row or any(cstr(d.get(f)) != cstr(stored_row.get(f)) for f in compare_fields):
			rows.append(d)

	return rows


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
