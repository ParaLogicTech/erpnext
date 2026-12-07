# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from collections import defaultdict

import frappe
from frappe import _
from frappe.desk.query_report import group_report_data
from frappe.utils import add_months, cint, flt, getdate, today
from frappe.utils.nestedset import get_ancestors_of

from erpnext.buying.report.supplier_lead_time.supplier_lead_time import get_receipt_lines, set_value_with_version
from erpnext.setup.doctype.item_default_rule.item_default_rule import get_filter_fields
from erpnext.stock.reorder.planning import get_default_supplier, get_item_details

GROUP_FIELDS = {"Group by Item": "item_code", "Group by Brand": "brand", "Group by Item Group": "item_group"}
STATUS_ORDER = ["Changed", "Suggest", "Mixed", "Matches"]
SUPPLIER_FIELDS = ("suggested_supplier", "current_supplier", "main_supplier", "recent_supplier", "last_supplier")
GROUP_DOCTYPES = {"item_code": "Item", "brand": "Brand", "item_group": "Item Group"}

# Fewer items than this are exceptions for the items themselves, not a rule
MIN_RULE_ITEMS = 5


def execute(filters=None):
	filters = frappe._dict(filters or {})
	filters.to_date = filters.to_date or today()
	filters.from_date = filters.from_date or add_months(filters.to_date, -12)
	group_by = get_group_by(filters)

	lines = get_receipt_lines(filters)
	recent_from = getdate(add_months(filters.to_date, -cint(filters.recent_months or 3)))
	threshold = flt(filters.threshold or 70)

	def calculate_totals(rows, group_field, group_value, grouped_by):
		return calculate_group_totals(rows, group_field, group_value, grouped_by, recent_from, threshold)

	data = group_report_data(lines, group_by, calculate_totals=calculate_totals, totals_only=True)
	data = remove_small_groups(data, cint(filters.min_receipts))
	set_current_defaults(data, filters.company)
	set_status(data)
	set_actions(data, filters.company, group_by)
	set_supplier_names(data)
	data = sort_rows(data)

	return get_columns(group_by), data


@frappe.whitelist()
def set_default_suppliers(company: str, rows: str | list) -> dict:
	"""From the report's dialog: an Item's own default supplier, or an Item Default Rule for a brand / item group"""
	rows = frappe.parse_json(rows)
	rules = get_supplier_rules(company)
	result = {"items": 0, "rules_created": 0, "rules_updated": 0}

	for d in rows:
		supplier = d.get("supplier")
		if not supplier or not frappe.db.exists("Supplier", supplier):
			frappe.throw(_("Supplier {0} not found").format(frappe.bold(supplier)))

		if d.get("item_code"):
			item = frappe.get_doc("Item", d["item_code"])
			item.check_permission("write")
			if item.default_supplier != supplier:
				set_value_with_version(item, "default_supplier", supplier)
				result["items"] += 1
			continue

		group_filters = {f: d.get(f) for f in ("brand", "item_group") if d.get(f)}
		if not group_filters:
			frappe.throw(_("A rule needs a brand or an item group"))

		exact = next((r for r in rules if r.group_filters == group_filters), None)
		if exact:
			rule = frappe.get_doc("Item Default Rule", exact.name)
			if rule.default_supplier != supplier:
				rule.default_supplier = supplier
				rule.save()
				result["rules_updated"] += 1
		else:
			rule = frappe.new_doc("Item Default Rule")
			rule.update({"company": company, "default_supplier": supplier, **group_filters})
			rule.item_default_rule_name = get_rule_name(company, group_filters)
			rule.insert()
			result["rules_created"] += 1

	return result


def get_rule_name(company, group_filters):
	abbr = frappe.get_cached_value("Company", company, "abbr")
	base = " ".join(group_filters.values()) + " - " + _("Default Supplier") + f" - {abbr}"
	name, i = base, 1
	while frappe.db.exists("Item Default Rule", name):
		i += 1
		name = f"{base} {i}"
	return name


def get_group_by(filters):
	group_by = []
	for level in ("group_by_1", "group_by_2"):
		group_field = GROUP_FIELDS.get(filters.get(level))
		if group_field and group_field not in group_by:
			group_by.append(group_field)

	return group_by or ["item_code"]


def calculate_group_totals(lines, group_field, group_value, grouped_by, recent_from, threshold):
	totals = frappe._dict(grouped_by)
	totals.reference_type = GROUP_DOCTYPES.get(group_field)
	totals.reference = group_value if group_value else "'{0}'".format(_("Not Set"))
	if group_field == "item_code":
		totals.reference_name = lines[0].item_name

	totals.receipts = len(lines)
	totals.items = len({d.item_code for d in lines})

	main, main_share, suppliers = get_main_supplier(lines)
	totals.main_supplier, totals.main_share = main, main_share
	totals.supplier_count = len(suppliers)
	totals.top_suppliers = suppliers[:3]

	recent_lines = [d for d in lines if getdate(d.posting_date) > recent_from]
	totals.recent_receipts = len(recent_lines)
	totals.recent_supplier, totals.recent_share, _recent = get_main_supplier(recent_lines)

	last = max(lines, key=lambda d: d.posting_date)
	totals.last_supplier, totals.last_receipt = last.supplier, last.posting_date

	# Recent purchases decide once there are enough of them, so a change of supplier shows up,
	# and recently split buying isn't hidden by an older single supplier
	totals.based_on_recent = totals.recent_receipts >= 3
	share = totals.recent_share if totals.based_on_recent else main_share
	if share >= threshold:
		totals.suggested_supplier = totals.recent_supplier if totals.based_on_recent else main

	return totals


def get_main_supplier(lines):
	"""The supplier with the most received qty, its share, and every supplier's share, largest first"""
	qty = defaultdict(float)
	for d in lines:
		qty[d.supplier] += flt(d.qty)

	total = sum(qty.values())
	if not total:
		return None, 0, []

	suppliers = sorted(((s, q / total * 100) for s, q in qty.items()), key=lambda d: -d[1])
	return suppliers[0][0], flt(suppliers[0][1], 1), suppliers


def remove_small_groups(data, min_receipts):
	if not min_receipts:
		return data

	out = []
	for d in data:
		if d.get("_isGroup"):
			d.rows = remove_small_groups(d.rows, min_receipts)
			if d.totals.receipts >= min_receipts and d.rows:
				out.append(d)
		elif d.receipts >= min_receipts:
			out.append(d)
	return out


def sort_rows(data):
	"""What needs action first (Changed, Suggest, Mixed, then Matches); within each, the clearest share first"""
	for d in data:
		if d.get("_isGroup"):
			d.rows = sort_rows(d.rows)

	def sort_key(d):
		row = d.totals if d.get("_isGroup") else d
		share = row.recent_share if row.based_on_recent else row.main_share
		return (STATUS_ORDER.index(row.status) if row.status in STATUS_ORDER else 99, -flt(share), -row.receipts)

	return sorted(data, key=sort_key)


def set_current_defaults(data, company):
	"""Items: the Item's own default supplier, else its rules'. Brands and item groups: a rule for exactly that group"""
	rows = list(get_all_rows(data))

	item_codes = [d.item_code for d in rows if d.reference_type == "Item"]
	items = get_item_details(item_codes) if item_codes else {}

	rules = frappe.get_all("Item Default Rule",
		filters={"company": company, "default_supplier": ["is", "set"]},
		fields=["default_supplier", "condition", *get_filter_fields()])
	other_filters = [f for f in get_filter_fields() if f not in ("company", "brand", "item_group")]

	for d in rows:
		if d.reference_type == "Item":
			item = items.get(d.item_code)
			d.current_supplier = get_default_supplier(item, company) if item else None
		else:
			for rule in rules:
				if (cstr_or_none(rule.brand) == cstr_or_none(d.get("brand"))
					and cstr_or_none(rule.item_group) == cstr_or_none(d.get("item_group"))
					and not any(rule.get(f) for f in other_filters)
					and not (rule.condition or "").strip()):
					d.current_supplier = rule.default_supplier
					break


def cstr_or_none(value):
	return value or None


def set_actions(data, company, group_by):
	"""What applying the suggestion would do. With two levels, only the inner rows act: the outer ones summarise"""
	rows = [r for d in data for r in d.rows] if len(group_by) > 1 else data
	rules = get_supplier_rules(company)

	for d in rows:
		if d.status not in ("Suggest", "Changed"):
			continue

		if d.get("item_code"):
			d.action = "Set on Item"
			continue

		group_filters = {f: d.get(f) for f in ("brand", "item_group") if f in group_by}
		if not all(group_filters.values()):
			d.action_note = _("No brand or item group")
			continue
		exact = next((r for r in rules if r.group_filters == group_filters), None)
		broader = next((
			r for r in rules
			if r.default_supplier == d.suggested_supplier and is_broader_rule(r.group_filters, group_filters)
		), None)

		if exact:
			d.action, d.action_rule = "Update Rule", exact.name
		elif broader:
			# Already gets the suggested supplier through the broader rule
			d.status, d.current_supplier = "Matches", broader.default_supplier
			d.action_note = _("Covered by {0}").format(broader.name)
		elif d.get("items", 0) < MIN_RULE_ITEMS:
			d.action_note = _("Too few items ({0})").format(d.get("items", 0))
		else:
			d.action = "Create Rule"


def get_supplier_rules(company):
	"""The company's plain rules (no other filters or condition), with the brand and item group they apply to"""
	group_fields = ("brand", "item_group")
	other_filters = [f for f in get_filter_fields() if f not in ("company", *group_fields)]
	rules = frappe.get_all("Item Default Rule", filters={"company": company},
		fields=["name", "default_supplier", "condition", *get_filter_fields()])

	out = []
	for r in rules:
		if any(r.get(f) for f in other_filters) or (r.condition or "").strip():
			continue
		r.group_filters = {f: r.get(f) for f in group_fields if r.get(f)}
		out.append(r)
	return out


def is_broader_rule(rule_filters, group_filters):
	"""The rule applies to the whole group and more: fewer filters, and an item group at or above the group's"""
	if rule_filters == group_filters:
		return False
	if rule_filters.get("brand") and rule_filters.get("brand") != group_filters.get("brand"):
		return False
	if rule_filters.get("item_group"):
		group_item_group = group_filters.get("item_group")
		if not group_item_group:
			return False
		ancestors = get_ancestors_of("Item Group", group_item_group) + [group_item_group]
		if rule_filters.get("item_group") not in ancestors:
			return False
	return True


def set_supplier_names(data):
	"""Names for the supplier columns, shown in place of the codes, and names in the shares"""
	rows = list(get_all_rows(data))
	codes = {s for d in rows for f in SUPPLIER_FIELDS if (s := d.get(f))}
	codes.update(s for d in rows for s, _share in d.top_suppliers)
	names = dict(frappe.get_all("Supplier", filters={"name": ["in", list(codes)]}, fields=["name", "supplier_name"],
		as_list=1)) if codes else {}

	for d in rows:
		d.supplier_names = {s: names.get(s) for f in SUPPLIER_FIELDS if (s := d.get(f))}
		d.supplier_shares = ", ".join(f"{names.get(s) or s} {flt(share, 0):g}%" for s, share in d.pop("top_suppliers"))


def set_status(data):
	for d in get_all_rows(data):
		if not d.suggested_supplier:
			d.status = "Mixed"
		elif d.current_supplier == d.suggested_supplier:
			d.status = "Matches"
		elif d.suggested_supplier != d.main_supplier:
			d.status = "Changed"
		else:
			d.status = "Suggest"


def get_all_rows(data):
	for d in data:
		if d.get("_isGroup"):
			if d.get("totals"):
				yield d.totals
			yield from get_all_rows(d.get("rows") or [])
		else:
			yield d


def get_columns(group_by):
	labels = {"item_code": _("Item"), "brand": _("Brand"), "item_group": _("Item Group")}
	item_by_code = frappe.defaults.get_global_default("item_naming_by") != "Item Name"

	columns = [
		{"label": " / ".join(labels[f] for f in group_by), "fieldname": "reference", "fieldtype": "Dynamic Link",
			"options": "reference_type", "width": 100 if group_by == ["item_code"] and item_by_code else 160},
	]
	if "item_code" in group_by and item_by_code:
		columns.append({"label": _("Item Name"), "fieldname": "reference_name", "fieldtype": "Data", "width": 200})
	if "item_code" not in group_by[-1:]:
		columns.append({"label": _("Items"), "fieldname": "items", "fieldtype": "Int", "width": 70})

	def supplier_columns(fieldname, label):
		# The name is shown in place of the code (link title), still linking to the supplier
		return [{"label": label, "fieldname": fieldname, "fieldtype": "Link", "options": "Supplier", "width": 180}]

	return columns + [
		{"label": _("Receipts"), "fieldname": "receipts", "fieldtype": "Int", "width": 75},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 85},
		{"label": _("Action"), "fieldname": "action", "fieldtype": "Data", "width": 100},
		{"label": _("Action Note"), "fieldname": "action_note", "fieldtype": "Data", "width": 160},
		*supplier_columns("suggested_supplier", _("Suggested")),
		*supplier_columns("current_supplier", _("Current Default")),
		*supplier_columns("main_supplier", _("Main Supplier")),
		{"label": _("Share"), "fieldname": "main_share", "fieldtype": "Percent", "width": 70},
		*supplier_columns("recent_supplier", _("Recent Supplier")),
		{"label": _("Recent Share"), "fieldname": "recent_share", "fieldtype": "Percent", "width": 95},
		{"label": _("Recent Receipts"), "fieldname": "recent_receipts", "fieldtype": "Int", "width": 105},
		*supplier_columns("last_supplier", _("Last Supplier")),
		{"label": _("Last Receipt"), "fieldname": "last_receipt", "fieldtype": "Date", "width": 95},
		{"label": _("Suppliers"), "fieldname": "supplier_count", "fieldtype": "Int", "width": 75},
		{"label": _("Supplier Shares"), "fieldname": "supplier_shares", "fieldtype": "Data", "width": 320},
	]
