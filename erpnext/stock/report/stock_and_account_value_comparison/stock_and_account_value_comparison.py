# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import datetime
import json

import frappe
from frappe import _
from frappe.model.meta import get_field_precision
from frappe.utils import cint, create_batch, flt, getdate, now

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_all_dimension_fields
from erpnext.accounts.stock_accounting_adjustment import (
	ADJUSTABLE_VOUCHER_TYPES,
	get_dimensions,
	is_stock_accounting_adjustment_allowed,
)
from erpnext.accounts.utils import get_stock_accounts
from erpnext.permissions import check_report_permission, check_valuation_read_permission, get_report_match_conditions
from erpnext.stock import get_warehouse_account_map

REPORT = "Stock and Account Value Comparison"
STOCK_ACCOUNT = "Stock Account"
UNBILLED_STOCK_ACCOUNT = "Unbilled Stock Account"
MAX_VOUCHERS_IN_REQUEST = 50


def execute(filters=None):
	# Stock values against the stock accounts: for users who may see valuation
	check_valuation_read_permission()

	if filters.company and not erpnext.is_perpetual_inventory_enabled(filters.company):
		frappe.throw(_("Perpetual inventory required for the company {0} to view this report.")
			.format(filters.company))

	data = get_data(filters)
	columns = get_columns(data)

	report_summary = get_report_summary(data, filters)

	# the two differences are on unrelated accounts
	skip_total_row = len({d.compared_with for d in data}) > 1
	return columns, data, None, None, report_summary, skip_total_row


def get_report_summary(data, filters):
	currency = frappe.get_cached_value("Company", filters.company, "default_currency") if filters.company else None
	cards = []

	def add_card(label, rows, title=None):
		if rows:
			cards.append({
				"label": label,
				"title": title,
				"value": sum(d.difference_value for d in rows),
				"datatype": "Currency",
				"currency": currency,
			})

	for compared_with, total_label, manual_label in (
		(STOCK_ACCOUNT, _("Total Stock Account Difference"), _("Manual Entries on Stock Accounts")),
		(UNBILLED_STOCK_ACCOUNT, _("Total Unbilled Stock Account Difference"), _("Manual Entries on Unbilled Stock Accounts")),
	):
		rows = [d for d in data if d.compared_with == compared_with]
		accounts = sorted({d.account for d in rows})
		for account in accounts:
			account_name = frappe.get_cached_value("Account", account, "account_name")
			add_card(_("{0} Difference").format(account_name), [d for d in rows if d.account == account])
		if len(accounts) > 1:
			add_card(total_label, rows)
		add_card(manual_label, [d for d in rows if d.voucher_type == "Journal Entry"], _("Included in the difference"))

	return cards


def get_data(report_filters):
	report_filters = frappe._dict(report_filters)
	adjustments = get_adjustments(report_filters)

	rows = []
	if report_filters.compared_with != UNBILLED_STOCK_ACCOUNT:
		rows += get_stock_account_rows(report_filters, adjustments)
	if report_filters.compared_with != STOCK_ACCOUNT and not report_filters.account:
		rows += get_unbilled_stock_account_rows(report_filters, adjustments)

	stock_precision = get_field_precision(frappe.get_meta("Stock Ledger Entry").get_field("stock_value"))
	gl_precision = get_field_precision(frappe.get_meta("GL Entry").get_field("debit"))
	precision = max(stock_precision, gl_precision)
	show_journal_entries = frappe.has_permission("Journal Entry", "read")

	data = []
	for d in rows:
		d.difference_value = flt(d.stock_value - d.account_value - d.adjusted_value, precision)
		journal_entries = d.pop("journal_entries")
		if d.difference_value or (cint(report_filters.show_adjusted) and journal_entries):
			if show_journal_entries:
				d.update({f"journal_entry_{i}": name for i, name in enumerate(journal_entries, 1)})
			elif d.voucher_type == "Journal Entry":
				d.voucher_no = None
			data.append(d)

	return sorted(data, key=lambda d: (d.posting_date, d.posting_time or datetime.timedelta()))


def get_account_rows(compared_with, vouchers, gl_data, adjustments, accounts):
	"""One for each account of a voucher"""
	rows = []

	def add_row(voucher_type, voucher_no, voucher, account, gl_entries, adjustment=None):
		rows.append(frappe._dict({
			"name": voucher.name,
			"posting_date": voucher.posting_date,
			"posting_time": voucher.posting_time,
			"voucher_type": voucher_type,
			"voucher_no": voucher_no,
			"account": account,
			"account_doctype": "Account",
			"compared_with": compared_with,
			"stock_value": flt(voucher.stock_values.get(account)) if voucher.stock_values else 0,
			"account_value": flt(gl_entries.get(account)),
			"adjusted_value": adjustment.value if adjustment else 0,
			"journal_entries": list(adjustment.journal_entries) if adjustment else [],
		}))

	for key, voucher in vouchers.items():
		gl_entries = gl_data.get(key)
		# Only whole vouchers: part of one would show a difference that isn't there
		if gl_entries and not gl_entries.visible:
			continue

		account_values = gl_entries.account_values if gl_entries else {}
		voucher_adjustments = {k: v for k, v in adjustments.get(key, {}).items() if k in accounts}
		for account in dict.fromkeys([*voucher.stock_values, *account_values, *voucher_adjustments]):
			add_row(*key, voucher, account, account_values, voucher_adjustments.get(account))

	# manual ones have no stock value, but change the account's balance
	adjustment_names = {name for d in adjustments.values() for adjustment in d.values() for name in adjustment.journal_entries}
	for (voucher_type, voucher_no), gl_entries in gl_data.items():
		if voucher_type == "Journal Entry" and voucher_no not in adjustment_names and gl_entries.visible:
			for account in gl_entries.account_values:
				add_row(voucher_type, voucher_no, gl_entries, account, gl_entries.account_values)

	return rows


def get_adjustments(report_filters):
	conditions = ["jea.docstatus = 1", "jea.adjusted_stock_voucher != '' and jea.adjusted_stock_voucher is not null"]
	if report_filters.company:
		conditions.append("je.company = %(company)s")
	if report_filters.to_date:
		conditions.append("je.posting_date <= %(to_date)s")

	adjustments = {}
	for d in frappe.db.sql(f"""
		select jea.adjusted_stock_voucher_type, jea.adjusted_stock_voucher, jea.account, jea.debit, jea.credit, jea.parent
		from `tabJournal Entry Account` jea
		inner join `tabJournal Entry` je on je.name = jea.parent
		{get_where(conditions)}
		order by je.creation
	""", report_filters, as_dict=1):
		key = (d.adjusted_stock_voucher_type, d.adjusted_stock_voucher)
		adjustment = adjustments.setdefault(key, {}).setdefault(d.account, frappe._dict({"value": 0, "journal_entries": {}}))
		adjustment.value += flt(d.debit) - flt(d.credit)
		adjustment.journal_entries[d.parent] = True

	return adjustments


def get_stock_account_rows(report_filters, adjustments):
	warehouse_accounts = get_warehouse_accounts(report_filters)
	accounts = {*get_compared_stock_accounts(report_filters), *warehouse_accounts.values()}
	conditions = get_conditions(report_filters)
	vouchers = get_stock_ledger_data(report_filters, conditions, warehouse_accounts)
	gl_data = get_gl_data(report_filters, conditions, accounts)
	return get_account_rows(STOCK_ACCOUNT, vouchers, gl_data, adjustments, accounts)


def get_unbilled_stock_account_rows(report_filters, adjustments):
	invoices = get_billed_stock_data(report_filters)
	accounts = {account for d in invoices.values() for account in d.stock_values}
	if report_filters.company:
		accounts.add(frappe.get_cached_value("Company", report_filters.company, "stock_delivered_but_not_billed"))
	accounts.discard(None)

	conditions = [*get_conditions(report_filters), "voucher_type in ('Sales Invoice', 'Journal Entry')"]
	gl_data = get_gl_data(report_filters, conditions, accounts)
	return get_account_rows(UNBILLED_STOCK_ACCOUNT, invoices, gl_data, adjustments, accounts)


def get_billed_stock_data(report_filters):
	from erpnext.stock.doctype.delivery_note.delivery_note import get_delivered_stock_rates

	conditions = ["si.docstatus = 1", "i.unbilled_stock_account != '' and i.unbilled_stock_account is not null"]
	conditions += [f"si.{d}" for d in get_conditions(report_filters)]
	if match_conditions := get_report_match_conditions("Sales Invoice", alias="si"):
		conditions.append(match_conditions)

	dimensions = get_all_dimension_fields()
	dimension_columns = ", ".join(f"coalesce(nullif(i.{d}, ''), si.{d}) as {d}" for d in dimensions)
	items = frappe.db.sql(f"""
		select si.name as voucher_no, si.posting_date, si.posting_time,
			i.delivery_note_item, i.stock_qty, i.unbilled_stock_account, {dimension_columns}
		from `tabSales Invoice Item` i
		inner join `tabSales Invoice` si on si.name = i.parent
		{get_where(conditions)}
	""", report_filters, as_dict=1)

	# the invoice rows' own value can be outdated
	delivered_rates = {}
	for batch in create_batch(sorted({d.delivery_note_item for d in items if d.delivery_note_item}), 1000):
		delivered_rates.update(get_delivered_stock_rates(batch, lock=False))

	invoices = {}
	for d in items:
		invoice = invoices.setdefault(("Sales Invoice", d.voucher_no), frappe._dict({
			"posting_date": d.posting_date,
			"posting_time": d.posting_time,
			"stock_values": {},
			"values_by_dimensions": {},
		}))
		d.account = d.unbilled_stock_account
		key = (d.account, get_dimensions(d))
		value = flt(delivered_rates.get(d.delivery_note_item)) * flt(d.stock_qty)
		invoice.values_by_dimensions[key] = invoice.values_by_dimensions.get(key, 0) - value

	# each entry is rounded on its own
	precision = frappe.get_precision("GL Entry", "debit")
	for d in invoices.values():
		for (account, _dimensions), value in d.values_by_dimensions.items():
			d.stock_values[account] = d.stock_values.get(account, 0) + flt(value, precision)

	return invoices


def get_conditions(report_filters):
	conditions = []
	if report_filters.company:
		conditions.append("company = %(company)s")

	if report_filters.from_date:
		conditions.append("posting_date >= %(from_date)s")

	if report_filters.to_date:
		conditions.append("posting_date <= %(to_date)s")

	return conditions


def get_compared_stock_accounts(report_filters):
	if report_filters.account:
		return [report_filters.account]
	return [k.name for k in get_stock_accounts(report_filters.company)]


def get_warehouse_accounts(report_filters):
	companies = [report_filters.company] if report_filters.company else frappe.get_all("Company", pluck="name",
		filters={"enable_perpetual_inventory": 1})
	return {
		warehouse: d.account
		for company in companies for warehouse, d in get_warehouse_account_map(company).items()
		if not report_filters.account or d.account == report_filters.account
	}


def get_stock_ledger_data(report_filters, conditions, warehouse_accounts):
	conditions = list(conditions)
	values = dict(report_filters)
	if report_filters.account:
		values["warehouses"] = list(warehouse_accounts)
		if not values["warehouses"]:
			return {}

		conditions.append("warehouse in %(warehouses)s")

	visible = "1"
	if match_conditions := get_report_match_conditions("Stock Ledger Entry"):
		visible = f"sum(case when {match_conditions} then 0 else 1 end) = 0"

	# Grouped in the voucher index's column order, so the database can read the index instead of sorting
	stock_ledger_entries = frappe.db.sql(f"""
		select name, voucher_type, voucher_no, warehouse, sum(stock_value_difference) as stock_value,
			posting_date, posting_time, {visible} as visible
		from `tabStock Ledger Entry`
		{get_where(conditions)}
		group by voucher_no, voucher_type, warehouse
	""", values, as_dict=1)

	vouchers = {}
	hidden_vouchers = set()
	for d in stock_ledger_entries:
		key = (d.voucher_type, d.voucher_no)
		if not d.visible:
			hidden_vouchers.add(key)

		account = warehouse_accounts.get(d.warehouse)
		if account:
			voucher = vouchers.setdefault(key, frappe._dict({
				"name": d.name,
				"posting_date": d.posting_date,
				"posting_time": d.posting_time,
				"stock_values": {},
			}))
			voucher.stock_values[account] = voucher.stock_values.get(account, 0) + d.stock_value

	# only those whose entries the user can all see
	return {key: d for key, d in vouchers.items() if key not in hidden_vouchers}


def get_gl_data(report_filters, conditions, accounts):
	if not accounts:
		return {}

	visible = "1"
	if match_conditions := get_report_match_conditions("GL Entry"):
		visible = f"sum(case when {match_conditions} then 0 else 1 end) = 0"

	gl_entries = frappe.db.sql(f"""
		select voucher_type, voucher_no, account, min(posting_date) as posting_date,
			sum(debit_in_account_currency) - sum(credit_in_account_currency) as account_value,
			{visible} as visible
		from `tabGL Entry`
		{get_where([*conditions, "account in %(accounts)s"])}
		group by voucher_no, voucher_type, account
	""", {**report_filters, "accounts": list(accounts)}, as_dict=1)

	gl_data = {}
	for d in gl_entries:
		voucher = gl_data.setdefault((d.voucher_type, d.voucher_no), frappe._dict({
			"posting_date": d.posting_date,
			"visible": True,
			"account_values": {},
		}))
		voucher.account_values[d.account] = d.account_value
		voucher.visible = voucher.visible and d.visible

	return gl_data


def get_where(conditions):
	return "where " + " and ".join(conditions) if conditions else ""


def get_columns(data):
	columns = [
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
			"label": _("Account"),
			"fieldname": "account",
			# with a Link, frappe refuses the report to users who can't read accounts
			"fieldtype": "Dynamic Link",
			"options": "account_doctype",
			"width": "180",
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
			"label": _("Adjusted Value"),
			"fieldname": "adjusted_value",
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

	# one each, to open and export them separately
	fieldnames = {fieldname for d in data for fieldname in d if fieldname.startswith("journal_entry_")}
	for i in range(1, max(len(fieldnames), 1) + 1):
		columns.append({
			"label": _("Journal Entry {0}").format(i) if len(fieldnames) > 1 else _("Journal Entry"),
			"fieldname": f"journal_entry_{i}",
			"fieldtype": "Link",
			"options": "Journal Entry",
			"width": "120",
		})

	return columns


@frappe.whitelist()
def repost_for_report(vouchers: str | list):
	vouchers = get_permitted_vouchers(vouchers)
	return run_or_enqueue(vouchers)


@frappe.whitelist()
def post_journal_entry_for_report(
	vouchers: str | list,
	posting_date: str | datetime.date,
	one_journal_entry: bool | int | str = False,
	header_dimensions: str | dict | None = None,
):
	vouchers = get_permitted_vouchers(vouchers)
	if not is_stock_accounting_adjustment_allowed():
		frappe.throw(_("You need the role set in {0} to post Stock Accounting Adjustments").format(
			frappe.bold(_("Accounts Settings"))), exc=frappe.PermissionError)

	return run_or_enqueue(vouchers, posting_date=str(getdate(posting_date)), one_journal_entry=cint(one_journal_entry),
		header_dimensions=frappe.parse_json(header_dimensions))


@frappe.whitelist()
def get_linked_vouchers_for_report(vouchers: str | list):
	"""Correcting only a delivery or its invoice moves the difference to the other"""
	check_report_permission(REPORT)
	vouchers = get_voucher_keys(vouchers)
	delivery_notes = {voucher_no for voucher_type, voucher_no in vouchers if voucher_type == "Delivery Note"}
	sales_invoices = [voucher_no for voucher_type, voucher_no in vouchers if voucher_type == "Sales Invoice"]

	filters = {"docstatus": 1, "unbilled_stock_account": ["is", "set"]}
	if sales_invoices:
		delivery_notes.update(frappe.get_all("Sales Invoice Item",
			filters={**filters, "parent": ["in", sales_invoices], "delivery_note": ["is", "set"]},
			pluck="delivery_note", distinct=True, order_by=None))
	if not delivery_notes:
		return []

	linked_invoices = frappe.get_all("Sales Invoice Item",
		filters={**filters, "delivery_note": ["in", list(delivery_notes)]}, pluck="parent", distinct=True, order_by=None)
	linked_vouchers = [("Delivery Note", d) for d in get_readable_names("Delivery Note", delivery_notes)]
	linked_vouchers += [("Sales Invoice", d) for d in get_readable_names("Sales Invoice", linked_invoices)]
	return [d for d in linked_vouchers if d not in vouchers]


def get_readable_names(doctype, names):
	if not names or not frappe.has_permission(doctype, "read"):
		return []
	return frappe.get_list(doctype, filters={"name": ["in", list(names)]}, pluck="name", limit_page_length=0)


def get_permitted_vouchers(vouchers):
	check_report_permission(REPORT)
	check_valuation_read_permission()

	vouchers = get_voucher_keys(vouchers)
	if not vouchers:
		frappe.throw(_("Please select vouchers first"))

	permitted_vouchers = []
	for voucher_type, voucher_no in vouchers:
		if voucher_type not in ADJUSTABLE_VOUCHER_TYPES:
			frappe.throw(_("The accounting entries of {0} can't be corrected here").format(_(voucher_type)))
		doc = frappe.get_doc(voucher_type, voucher_no)
		doc.check_permission("submit")
		# the name as saved: the database ignores case
		permitted_vouchers.append((doc.doctype, doc.name))

	return list(dict.fromkeys(permitted_vouchers))


def get_voucher_keys(vouchers):
	if isinstance(vouchers, str):
		vouchers = json.loads(vouchers)
	return list(dict.fromkeys((voucher_type, voucher_no) for voucher_type, voucher_no in vouchers))


def run_or_enqueue(vouchers, **kwargs):
	if len(vouchers) <= MAX_VOUCHERS_IN_REQUEST:
		correct_vouchers(vouchers, **kwargs)
		return

	frappe.enqueue(correct_vouchers_in_background, vouchers=vouchers, queue="long", timeout=3600,
		now=frappe.flags.in_test, **kwargs)
	frappe.msgprint(_("{0} vouchers will be corrected in the background. You'll get a message when it's done.").format(
		len(vouchers)), alert=True)


def correct_vouchers_in_background(vouchers, **kwargs):
	try:
		correct_vouchers(vouchers, **kwargs)
	except Exception as e:
		frappe.db.rollback()
		message = _("None of the {0} vouchers were corrected: {1}").format(len(vouchers), str(e))
		frappe.publish_realtime("msgprint", {"message": message, "indicator": "red"}, user=frappe.session.user)
		raise

	frappe.publish_realtime("msgprint", _("{0} vouchers corrected").format(len(vouchers)), user=frappe.session.user,
		after_commit=True)


def correct_vouchers(vouchers, posting_date=None, one_journal_entry=False, header_dimensions=None):
	"""With a posting date, Journal Entries correct those in a closed period"""
	from erpnext.controllers.stock_controller import update_gl_entries_for_stock_voucher

	vouchers = sorted(tuple(d) for d in vouchers)
	for voucher_type, voucher_no in vouchers:
		if frappe.db.get_value(voucher_type, voucher_no, "docstatus", for_update=True) != 1:
			frappe.throw(_("{0} is not submitted").format(frappe.get_desk_link(voucher_type, voucher_no)))
		if posting_date:
			# refuses someone cancelling it at the same time
			frappe.db.set_value(voucher_type, voucher_no, "modified", now())

	adjustment_args = frappe._dict({
		"posting_date": posting_date,
		"one_journal_entry": one_journal_entry,
		"header_dimensions": header_dimensions,
		"is_manual": True,
	})
	update_gl_entries_for_stock_voucher(vouchers, adjustment_args=adjustment_args)
