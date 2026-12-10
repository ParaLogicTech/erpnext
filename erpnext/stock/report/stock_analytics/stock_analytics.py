# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from bisect import bisect_left

import frappe
from frappe import _
from frappe.utils import flt, getdate

from erpnext.accounts.utils import get_fiscal_year
from erpnext.stock.report.stock_balance.stock_balance import (
	get_items_for_stock_report,
	get_stock_ledger_entries_for_stock_report,
)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	columns = get_columns(filters)
	data = get_data(filters)
	chart = get_chart_data(columns, filters)

	return columns, data, None, chart


def get_columns(filters):
	columns = [
		{
			"label": _("Item Code"),
			"options": "Item",
			"fieldname": "name",
			"fieldtype": "Link",
			"width": 100,
		},
		{
			"label": _("Item Name"),
			"fieldname": "item_name",
			"fieldtype": "Data",
			"width": 150,
		},
		{
			"label": _("Item Group"),
			"options": "Item Group",
			"fieldname": "item_group",
			"fieldtype": "Link",
			"width": 120,
		},
		{
			"label": _("UOM"),
			"fieldname": "uom",
			"fieldtype": "Data",
			"width": 50,
		}]

	ranges = get_period_date_ranges(filters)

	# by position: periods cut short by the dates can share a name
	for period_idx, (_start_date, end_date) in enumerate(ranges):
		period = get_period(end_date, filters)

		columns.append({
			"label": _(period),
			"fieldname": get_period_fieldname(period_idx),
			"fieldtype": "Float",
			"width": 120,
		})

	return columns


def get_period_fieldname(period_idx):
	return f"period_{period_idx}"


def get_period_date_ranges(filters):
		from dateutil.relativedelta import relativedelta
		from_date, to_date = getdate(filters.from_date), getdate(filters.to_date)

		increment = {
			"Monthly": 1,
			"Quarterly": 3,
			"Half-Yearly": 6,
			"Yearly": 12,
		}.get(filters.range, 1)

		periodic_daterange = []
		for _dummy in range(1, 53, increment):
			if filters.range == "Weekly":
				period_end_date = from_date + relativedelta(days=6)
			else:
				period_end_date = from_date + relativedelta(months=increment, days=-1)

			if period_end_date > to_date:
				period_end_date = to_date
			periodic_daterange.append([from_date, period_end_date])

			from_date = period_end_date + relativedelta(days=1)
			if period_end_date == to_date:
				break

		return periodic_daterange


def get_period(posting_date, filters):
	months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

	if filters.range == "Weekly":
		period = "Week " + str(posting_date.isocalendar().week) + " " + str(posting_date.isocalendar().year)
	elif filters.range == "Monthly":
		period = str(months[posting_date.month - 1]) + " " + str(posting_date.year)
	elif filters.range == "Quarterly":
		period = "Quarter " + str(((posting_date.month - 1) // 3) + 1) + " " + str(posting_date.year)
	else:
		year = get_fiscal_year(posting_date, company=filters.company)
		period = str(year[2])

	return period


def get_periodic_data(sles, filters, ranges):
	"""Each item's balance after its last entry in each period, by the period's index"""
	end_dates = [end_date for _start_date, end_date in ranges]
	periodic_data = {}
	warehouse_qty = {}

	for d in sles:
		# a reconciliation sets its warehouse's qty
		warehouse_key = (d.item_code, d.warehouse)
		if d.voucher_type == "Stock Reconciliation":
			qty_diff = flt(d.qty_after_transaction) - warehouse_qty.get(warehouse_key, 0)
		else:
			qty_diff = flt(d.actual_qty)
		warehouse_qty[warehouse_key] = warehouse_qty.get(warehouse_key, 0) + qty_diff

		if filters["value_quantity"] == "Quantity":
			value = qty_diff
		else:
			value = flt(d.stock_value_difference)

		item_data = periodic_data.setdefault(d.item_code, {"balance": 0.0})
		item_data["balance"] += value

		# entries before the first period are its opening
		period_idx = bisect_left(end_dates, getdate(d.posting_date))
		item_data[period_idx] = item_data["balance"]

	return periodic_data


def get_data(filters):
	data = []
	items = get_items_for_stock_report(filters)
	# an item filter that no item matches
	if items is not None and not items:
		return data

	sles = get_stock_ledger_entries_for_stock_report(filters, items)
	item_details = get_item_details(items, sles)
	ranges = get_period_date_ranges(filters)
	periodic_data = get_periodic_data(sles, filters, ranges)

	for _dummy, item_data in item_details.items():
		row = {
			"name": item_data.name,
			"item_name": item_data.item_name,
			"item_group": item_data.item_group,
			"brand": item_data.brand,
			"uom": item_data.stock_uom,
			"disable_item_formatter": 1,
		}
		# a period without entries keeps the balance
		item_periods = periodic_data.get(item_data.name, {})
		balance = 0.0
		for period_idx in range(len(ranges)):
			balance = item_periods.get(period_idx, balance)
			row[get_period_fieldname(period_idx)] = balance

		data.append(row)

	return data


def get_item_details(items, sles):
	item_map = {}

	if not items:
		items = list(set([d.item_code for d in sles]))
	if not items:
		return item_map

	item_data = frappe.db.sql("""
		select
			item.name, item.item_name, item.description, item.item_group, item.brand,
			item.stock_uom, item.alt_uom, item.alt_uom_size, item.disabled
		from `tabItem` item
		where item.name in %s
	""", [items], as_dict=1)

	for item in item_data:
		item_map[item.name] = item

	return item_map


def get_chart_data(columns, filters):
	labels = [d.get("label") for d in columns[4:]]
	chart = {
		"data": {
			"labels": labels,
			"datasets": [],
		},
		"type": "line",
	}

	if filters.get("value_quantity") == "Value":
		chart["fieldtype"] = "Currency"
	else:
		chart["fieldtype"] = "Float"

	return chart
