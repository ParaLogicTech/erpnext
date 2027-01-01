import frappe
from frappe import _
from frappe.model.db_query import DatabaseQuery
from frappe.utils import cstr, flt

# The quantities the dashboard shows; it shows no valuation
sort_fields = (
	"actual_qty",
	"projected_qty",
	"reserved_qty",
	"reserved_qty_for_production",
	"reserved_qty_for_sub_contract",
)


@frappe.whitelist()
def get_data(
	item_code: str | None = None,
	warehouse: str | None = None,
	item_group: str | None = None,
	start: int = 0,
	sort_by: str = "actual_qty",
	sort_order: str = "desc",
):
	"""Return data to render the item dashboard"""

	sort_order = cstr(sort_order).lower() or "desc"
	if sort_order not in ("asc", "desc"):
		frappe.throw(_("Invalid sort order: {0}").format(sort_order))

	if sort_by not in sort_fields:
		frappe.throw(_("Invalid sort field: {0}").format(sort_by))

	filters = []
	if item_code:
		filters.append(["item_code", "=", item_code])
	if warehouse:
		filters.append(["warehouse", "=", warehouse])
	if item_group:
		lft, rgt = frappe.db.get_value("Item Group", item_group, ["lft", "rgt"])
		items = frappe.db.sql_list("""
			select i.name from `tabItem` i
			where exists(select name from `tabItem Group`
				where name=i.item_group and lft >=%s and rgt<=%s)
		""", (lft, rgt))
		filters.append(["item_code", "in", items])

	try:
		# check if user has any restrictions based on user permissions on warehouse
		if DatabaseQuery("Warehouse", user=frappe.session.user).build_match_conditions():
			filters.append(["warehouse", "in", [w.name for w in frappe.get_list("Warehouse")]])
	except frappe.PermissionError:
		# user does not have access on warehouse
		return []

	items = frappe.db.get_all(
		"Bin",
		fields=[
			"item_code",
			"warehouse",
			"projected_qty",
			"reserved_qty",
			"reserved_qty_for_production",
			"reserved_qty_for_sub_contract",
			"actual_qty",
			"expired_qty",
		],
		or_filters={
			"projected_qty": ["!=", 0],
			"reserved_qty": ["!=", 0],
			"reserved_qty_for_production": ["!=", 0],
			"reserved_qty_for_sub_contract": ["!=", 0],
			"actual_qty": ["!=", 0],
		},
		filters=filters,
		order_by=sort_by + " " + sort_order,
		limit_start=start,
		limit_page_length="21",
	)

	for item in items:
		item.update({
			"item_name": frappe.get_cached_value("Item", item.item_code, "item_name"),
			"actual_qty": flt(item.actual_qty, 6),
			"expired_qty": flt(item.expired_qty, 6),
			"projected_qty": flt(item.projected_qty, 6),
			"reserved_qty": flt(item.reserved_qty, 6),
			"reserved_qty_for_production": flt(item.reserved_qty_for_production, 6),
			"reserved_qty_for_sub_contract": flt(item.reserved_qty_for_sub_contract, 6),
		})

	return items
