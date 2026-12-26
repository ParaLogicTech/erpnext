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
from erpnext.stock.doctype.warehouse.warehouse import get_warehouses_based_on_account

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
	skip_total_row = len(report_summary) > 1
	return columns, data, None, None, report_summary, skip_total_row


def get_report_summary(data, filters):
	currency = frappe.get_cached_value("Company", filters.company, "default_currency") if filters.company else None

	differences = {}
	for d in data:
		differences[d.compared_with] = differences.get(d.compared_with, 0) + d.difference_value

	labels = {
		STOCK_ACCOUNT: _("Stock Account Difference"),
		UNBILLED_STOCK_ACCOUNT: _("Unbilled Stock Account Difference"),
	}
	return [
		{"label": label, "value": differences[compared_with], "datatype": "Currency", "currency": currency}
		for compared_with, label in labels.items() if compared_with in differences
	]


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
		adjustment = adjustments.setdefault(key, frappe._dict({"accounts": {}, "journal_entries": {}}))
		adjustment.accounts[d.account] = adjustment.accounts.get(d.account, 0) + flt(d.debit) - flt(d.credit)
		adjustment.journal_entries[d.parent] = True

	return adjustments


def get_adjusted_value(adjustment, accounts):
	return sum(value for account, value in adjustment.accounts.items() if account in accounts) if adjustment else 0


def get_stock_account_rows(report_filters, adjustments):
	stock_accounts = get_compared_stock_accounts(report_filters)
	conditions = get_conditions(report_filters)
	stock_ledger_entries = get_stock_ledger_data(report_filters, conditions)
	voucher_wise_gl_data = get_gl_data(report_filters, conditions, stock_accounts)

	rows = []
	for d in stock_ledger_entries:
		key = (d.voucher_type, d.voucher_no)
		gl_data = voucher_wise_gl_data.get(key) or {}
		# Only whole vouchers: part of one would show a difference that isn't there
		if gl_data and not gl_data.visible:
			continue

		adjustment = adjustments.get(key)
		d.update({
			"compared_with": STOCK_ACCOUNT,
			"account_value": gl_data.get("account_value", 0),
			"adjusted_value": get_adjusted_value(adjustment, stock_accounts),
			"journal_entries": list(adjustment.journal_entries) if adjustment else [],
		})
		rows.append(d)

	return rows + get_manual_journal_entry_rows(voucher_wise_gl_data, adjustments)


def get_manual_journal_entry_rows(voucher_wise_gl_data, adjustments):
	"""They have no stock value, but change the account's balance"""
	adjustment_names = {name for adjustment in adjustments.values() for name in adjustment.journal_entries}
	return [
		frappe._dict({
			"voucher_type": voucher_type,
			"voucher_no": voucher_no,
			"posting_date": d.posting_date,
			"compared_with": STOCK_ACCOUNT,
			"stock_value": 0,
			"account_value": d.account_value,
			"adjusted_value": 0,
			"journal_entries": [],
		})
		for (voucher_type, voucher_no), d in voucher_wise_gl_data.items()
		if voucher_type == "Journal Entry" and voucher_no not in adjustment_names and d.visible
	]


def get_unbilled_stock_account_rows(report_filters, adjustments):
	invoices = get_billed_stock_data(report_filters)
	unbilled_stock_accounts = {account for d in invoices for account in d.accounts}
	conditions = [*get_conditions(report_filters), "voucher_type = 'Sales Invoice'"]
	voucher_wise_gl_data = get_gl_data(report_filters, conditions, unbilled_stock_accounts)

	rows = []
	for d in invoices:
		key = (d.voucher_type, d.voucher_no)
		gl_data = voucher_wise_gl_data.get(key) or {}
		if gl_data and not gl_data.visible:
			continue

		adjustment = adjustments.get(key)
		d.update({
			"compared_with": UNBILLED_STOCK_ACCOUNT,
			"account_value": gl_data.get("account_value", 0),
			"adjusted_value": get_adjusted_value(adjustment, d.accounts),
			"journal_entries": list(adjustment.journal_entries) if adjustment else [],
		})
		rows.append(d)

	return rows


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
		invoice = invoices.setdefault(d.voucher_no, frappe._dict({
			"voucher_type": "Sales Invoice",
			"voucher_no": d.voucher_no,
			"posting_date": d.posting_date,
			"posting_time": d.posting_time,
			"accounts": set(),
			"values": {},
		}))
		invoice.accounts.add(d.unbilled_stock_account)
		d.account = d.unbilled_stock_account
		key = (d.account, get_dimensions(d))
		value = flt(delivered_rates.get(d.delivery_note_item)) * flt(d.stock_qty)
		invoice["values"][key] = invoice["values"].get(key, 0) - value

	# each entry is rounded on its own
	precision = frappe.get_precision("GL Entry", "debit")
	for d in invoices.values():
		d.stock_value = sum(flt(value, precision) for value in d.pop("values").values())

	return list(invoices.values())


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


def get_gl_data(report_filters, conditions, accounts):
	if not accounts:
		return {}

	visible = "1"
	if match_conditions := get_report_match_conditions("GL Entry"):
		visible = f"sum(case when {match_conditions} then 0 else 1 end) = 0"

	gl_entries = frappe.db.sql(f"""
		select voucher_type, voucher_no, min(posting_date) as posting_date,
			sum(debit_in_account_currency) - sum(credit_in_account_currency) as account_value,
			{visible} as visible
		from `tabGL Entry`
		{get_where([*conditions, "account in %(accounts)s"])}
		group by voucher_no, voucher_type
	""", {**report_filters, "accounts": list(accounts)}, as_dict=1)

	voucher_wise_gl_data = {}
	for d in gl_entries:
		key = (d.voucher_type, d.voucher_no)
		voucher_wise_gl_data[key] = d

	return voucher_wise_gl_data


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
		{
			"label": _("Compared With"),
			"fieldname": "compared_with",
			"fieldtype": "Data",
			"width": "150",
		},
	]

	# one each, to open and export them separately
	fieldnames = {fieldname for d in data for fieldname in d if fieldname.startswith("journal_entry_")}
	for i in range(1, len(fieldnames) + 1):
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
	branch: str | None = None,
):
	vouchers = get_permitted_vouchers(vouchers)
	if not is_stock_accounting_adjustment_allowed():
		frappe.throw(_("You need the role set in {0} to post Stock Accounting Adjustments").format(
			frappe.bold(_("Accounts Settings"))), exc=frappe.PermissionError)

	return run_or_enqueue(vouchers, posting_date=str(getdate(posting_date)), one_journal_entry=cint(one_journal_entry),
		branch=branch)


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


def correct_vouchers(vouchers, posting_date=None, one_journal_entry=False, branch=None):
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
		"branch": branch,
		"is_manual": True,
	})
	update_gl_entries_for_stock_voucher(vouchers, adjustment_args=adjustment_args)
