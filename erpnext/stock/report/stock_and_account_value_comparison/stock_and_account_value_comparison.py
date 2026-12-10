# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.meta import get_field_precision
from frappe.utils import flt

import erpnext
from erpnext.accounts.utils import get_stock_accounts
from erpnext.permissions import check_valuation_read_permission, get_report_match_conditions
from erpnext.stock.doctype.warehouse.warehouse import get_warehouses_based_on_account


def execute(filters=None):
	# Stock values against the stock accounts: for users who may see valuation
	check_valuation_read_permission()

	if filters.company and not erpnext.is_perpetual_inventory_enabled(filters.company):
		frappe.throw(_("Perpetual inventory required for the company {0} to view this report.")
			.format(filters.company))

	data = get_data(filters)
	columns = get_columns(filters)

	return columns, data


def get_data(report_filters):
	report_filters = frappe._dict(report_filters)
	data = []

	conditions = []
	if report_filters.company:
		conditions.append("company = %(company)s")

	if report_filters.from_date:
		conditions.append("posting_date >= %(from_date)s")

	if report_filters.to_date:
		conditions.append("posting_date <= %(to_date)s")

	stock_ledger_entries = get_stock_ledger_data(report_filters, conditions)
	voucher_wise_gl_data = get_gl_data(report_filters, conditions)

	stock_precision = get_field_precision(frappe.get_meta("Stock Ledger Entry").get_field("stock_value"))
	gl_precision = get_field_precision(frappe.get_meta("GL Entry").get_field("debit"))
	precision = max(stock_precision, gl_precision)

	for d in stock_ledger_entries:
		key = (d.voucher_type, d.voucher_no)
		gl_data = voucher_wise_gl_data.get(key) or {}
		# Only whole vouchers: part of one would show a difference that isn't there
		if gl_data and not gl_data.visible:
			continue

		d.account_value = gl_data.get("account_value", 0)
		d.difference_value = (d.stock_value - d.account_value)
		if flt(d.difference_value, precision):
			data.append(d)

	return data


def get_stock_ledger_data(report_filters, conditions):
	conditions = list(conditions)
	values = dict(report_filters)
	if report_filters.account:
		values["warehouses"] = get_warehouses_based_on_account(report_filters.account)
		if not values["warehouses"]:
			return []

		conditions.append("warehouse in %(warehouses)s")

	# Vouchers whose entries the user can all see
	having = ""
	if match_conditions := get_report_match_conditions("Stock Ledger Entry"):
		having = f"having sum(case when {match_conditions} then 0 else 1 end) = 0"

	# Grouped in the voucher index's column order, so the database can read the index instead of sorting
	return frappe.db.sql(f"""
		select name, voucher_type, voucher_no, sum(stock_value_difference) as stock_value, posting_date, posting_time
		from `tabStock Ledger Entry`
		{get_where(conditions)}
		group by voucher_no, voucher_type
		{having}
		order by posting_date, posting_time
	""", values, as_dict=1)


def get_gl_data(report_filters, conditions):
	if report_filters.account:
		stock_accounts = [report_filters.account]
	else:
		stock_accounts = [k.name for k in get_stock_accounts(report_filters.company)]

	if not stock_accounts:
		return {}

	visible = "1"
	if match_conditions := get_report_match_conditions("GL Entry"):
		visible = f"sum(case when {match_conditions} then 0 else 1 end) = 0"

	gl_entries = frappe.db.sql(f"""
		select voucher_type, voucher_no,
			sum(debit_in_account_currency) - sum(credit_in_account_currency) as account_value,
			{visible} as visible
		from `tabGL Entry`
		{get_where([*conditions, "account in %(stock_accounts)s"])}
		group by voucher_no, voucher_type
	""", {**report_filters, "stock_accounts": stock_accounts}, as_dict=1)

	voucher_wise_gl_data = {}
	for d in gl_entries:
		key = (d.voucher_type, d.voucher_no)
		voucher_wise_gl_data[key] = d

	return voucher_wise_gl_data


def get_where(conditions):
	return "where " + " and ".join(conditions) if conditions else ""


def get_columns(filters):
	return [
		{
			"label": _("Stock Ledger ID"),
			"fieldname": "name",
			"fieldtype": "Link",
			"options": "Stock Ledger Entry",
			"width": "80",
		},
		{
			"label": _("Posting Date"),
			"fieldname": "posting_date",
			"fieldtype": "Date",
		},
		{
			"label": _("Posting Time"),
			"fieldname": "posting_time",
			"fieldtype": "Time",
		},
		{
			"label": _("Voucher Type"),
			"fieldname": "voucher_type",
			"width": "110",
		},
		{
			"label": _("Voucher No"),
			"fieldname": "voucher_no",
			"fieldtype": "Dynamic Link",
			"options": "voucher_type",
			"width": "110",
		},
		{
			"label": _("Stock Value"),
			"fieldname": "stock_value",
			"fieldtype": "Currency",
			"width": "120",
		},
		{
			"label": _("Account Value"),
			"fieldname": "account_value",
			"fieldtype": "Currency",
			"width": "120",
		},
		{
			"label": _("Difference Value"),
			"fieldname": "difference_value",
			"fieldtype": "Currency",
			"width": "120",
		},
	]
