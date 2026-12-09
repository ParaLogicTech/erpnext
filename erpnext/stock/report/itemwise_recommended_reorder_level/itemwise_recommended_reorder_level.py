# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.utils import flt, getdate

from erpnext.permissions import get_report_match_conditions


def execute(filters=None):
	if not filters:
		filters = {}
	float_precision = frappe.db.get_default("float_precision")

	condition = get_condition(filters)

	avg_daily_outgoing = 0
	diff = ((getdate(filters.get("to_date")) - getdate(filters.get("from_date"))).days) + 1
	if diff <= 0:
		frappe.throw(_("'From Date' must be after 'To Date'"))

	columns = get_columns()
	items = get_item_info(filters)
	consumed_item_map = get_consumed_items(condition, filters)
	delivered_item_map = get_delivered_items(condition, filters)

	data = []
	for item in items:
		total_outgoing = flt(consumed_item_map.get(item.name, 0)) + flt(delivered_item_map.get(item.name, 0))
		avg_daily_outgoing = flt(total_outgoing / diff, float_precision)
		reorder_level = (avg_daily_outgoing * flt(item.lead_time_days)) + flt(item.safety_stock)

		data.append([item.name, item.item_name, item.item_group, item.brand, item.description,
			item.safety_stock, item.lead_time_days, consumed_item_map.get(item.name, 0),
			delivered_item_map.get(item.name, 0), total_outgoing, avg_daily_outgoing, reorder_level])

	return columns, data


def get_columns():
	return [
			_("Item") + ":Link/Item:120", _("Item Name") + ":Data:120", _("Item Group") + ":Link/Item Group:100",
			_("Brand") + ":Link/Brand:100", _("Description") + "::160",
			_("Safety Stock") + ":Float:160", _("Lead Time Days") + ":Float:120", _("Consumed") + ":Float:120",
			_("Delivered") + ":Float:120", _("Total Outgoing") + ":Float:120", _("Avg Daily Outgoing") + ":Float:160",
			_("Reorder Level") + ":Float:120",
	]


def get_item_info(filters):
	from erpnext.stock.report.stock_ledger.stock_ledger import get_item_group_condition
	conditions = []
	if filters.get("item_group"):
		conditions.append(get_item_group_condition(filters.get("item_group")))
	if filters.get("brand"):
		conditions.append("item.brand=%(brand)s")

	where = "where " + " and ".join(conditions) if conditions else ""
	return frappe.db.sql(f"""select name, item_name, description, brand, item_group,
		safety_stock, lead_time_days from `tabItem` item {where}""", filters, as_dict=1)


def get_consumed_items(condition, filters):
	condition += get_match_condition("Stock Ledger Entry")
	consumed_items = frappe.db.sql("""
		select item_code, abs(sum(actual_qty)) as consumed_qty
		from `tabStock Ledger Entry`
		where actual_qty < 0
			and voucher_type not in ('Delivery Note', 'Sales Invoice')
			{0}
		group by item_code
	""".format(condition), filters, as_dict=1)

	consumed_items_map = {}
	for item in consumed_items:
		consumed_items_map.setdefault(item.item_code, item.consumed_qty)

	return consumed_items_map


def get_delivered_items(condition, filters):
	dn_items = frappe.db.sql("""select dn_item.item_code, sum(dn_item.stock_qty) as dn_qty
		from `tabDelivery Note` dn, `tabDelivery Note Item` dn_item
		where dn.name = dn_item.parent and dn.docstatus = 1 {0}
		group by dn_item.item_code""".format(condition + get_match_condition("Delivery Note", "dn")), filters, as_dict=1)

	si_items = frappe.db.sql("""select si_item.item_code, sum(si_item.stock_qty) as si_qty
		from `tabSales Invoice` si, `tabSales Invoice Item` si_item
		where si.name = si_item.parent and si.docstatus = 1 and
		si.update_stock = 1 {0}
		group by si_item.item_code""".format(condition + get_match_condition("Sales Invoice", "si")), filters, as_dict=1)

	dn_item_map = {}
	for item in dn_items:
		dn_item_map.setdefault(item.item_code, item.dn_qty)

	for item in si_items:
		dn_item_map[item.item_code] = flt(dn_item_map.get(item.item_code)) + flt(item.si_qty)

	return dn_item_map


def get_condition(filters):
	conditions = ""
	if filters.get("from_date") and filters.get("to_date"):
		conditions += " and posting_date between %(from_date)s and %(to_date)s"
	else:
		frappe.throw(_("From and To dates required"))
	return conditions


def get_match_condition(doctype, alias=None):
	match_conditions = get_report_match_conditions(doctype, alias=alias)
	return f" and {match_conditions}" if match_conditions else ""
