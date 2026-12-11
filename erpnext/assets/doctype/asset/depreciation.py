# Copyright (c) 2016, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import datetime

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_months, cint, date_diff, flt, getdate, today

from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions


def post_depreciation_entries(date=None):
	# Return if automatic booking of asset depreciation is disabled
	if not cint(frappe.db.get_single_value("Accounts Settings", "book_asset_depreciation_entry_automatically")):
		return

	if not date:
		date = today()

	for asset in get_depreciable_assets(date):
		try:
			make_depreciation_entry(asset, date)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title=_("Depreciation Entry failed"),
				reference_doctype="Asset",
				reference_name=asset,
			)
			frappe.db.commit()


def get_depreciable_assets(date):
	return frappe.db.sql_list("""
		select distinct a.name
		from tabAsset a, `tabDepreciation Schedule` ds
		where a.name = ds.parent
			and a.docstatus = 1
			and ds.schedule_date <= %s
			and a.calculate_depreciation = 1
			and a.status in ('Submitted', 'Partially Depreciated')
			and ifnull(ds.journal_entry, '') = ''
			and ds.skip_depreciation_entry = 0
			and ds.depreciation_amount != 0
	""", date)


@frappe.whitelist()
def make_depreciation_entry(asset_name: str, date: str | datetime.date | None = None):
	frappe.has_permission("Journal Entry", throw=True)

	if not date:
		date = today()

	asset = frappe.get_doc("Asset", asset_name)
	if asset.docstatus != 1 or asset.disposal_date or asset.journal_entry_for_scrap:
		frappe.throw(_("Depreciation cannot be booked for Asset {0}, it is {1}").format(asset.name, asset.status))

	book_depreciation_entries(asset, date)

	return asset


def book_depreciation_entries(asset, date):
	for d in asset.get("schedules"):
		if (
			not d.journal_entry
			and not d.skip_depreciation_entry
			and d.depreciation_amount
			and getdate(d.schedule_date) <= getdate(date)
		):
			book_depreciation_journal_entry(asset, [d], d.schedule_date)

	asset.set_status()


def book_depreciation_due_on_return(asset, date):
	# rows that fell due while the asset was sold are booked in one entry per finance book on its return date
	due_rows = {}
	for d in asset.get("schedules"):
		if (
			not d.journal_entry
			and not d.skip_depreciation_entry
			and d.depreciation_amount
			and getdate(d.schedule_date) <= getdate(date)
		):
			due_rows.setdefault(cint(d.finance_book_id) or 1, []).append(d)

	for rows in due_rows.values():
		book_depreciation_journal_entry(asset, rows, date)

	asset.set_status()


def reverse_depreciation_due_on_return(asset, sale_date, return_date):
	# nothing books depreciation of a sold asset, so rows dated after the sale up to the return were booked by it
	journal_entries = {
		d.journal_entry for d in asset.get("schedules")
		if d.journal_entry and getdate(sale_date) < getdate(d.schedule_date) <= getdate(return_date)
	}
	for journal_entry in journal_entries:
		je = frappe.get_doc("Journal Entry", journal_entry)
		je.flags.ignore_permissions = True
		# unlinks its rows and adds their amounts back to the asset's value
		je.cancel()


def book_depreciation_journal_entry(asset, rows, posting_date):
	_fixed_asset_account, accumulated_depreciation_account, depreciation_expense_account = \
		get_depreciation_accounts(asset)

	depreciation_cost_center, depreciation_series = frappe.get_cached_value("Company", asset.company,
		["depreciation_cost_center", "series_for_depreciation_entry"])

	depreciation_cost_center = asset.cost_center or depreciation_cost_center
	depreciation_amount = flt(sum(flt(d.depreciation_amount) for d in rows), rows[0].precision("depreciation_amount"))

	je = frappe.new_doc("Journal Entry")
	je.voucher_type = "Depreciation Entry"
	je.is_system_generated = 1

	if depreciation_series:
		je.naming_series = depreciation_series

	je.posting_date = posting_date
	je.company = asset.company
	je.finance_book = rows[0].finance_book
	je.remark = "Depreciation Entry against {0} worth {1}".format(asset.name, depreciation_amount)
	je.cost_center = depreciation_cost_center

	for dimension_field in get_accounting_dimensions():
		if asset.get(dimension_field):
			je.set(dimension_field, asset.get(dimension_field))

	credit_entry = {
		"account": accumulated_depreciation_account,
		"credit_in_account_currency": depreciation_amount,
		"reference_type": "Asset",
		"reference_name": asset.name,
		"cost_center": depreciation_cost_center,
	}

	debit_entry = {
		"account": depreciation_expense_account,
		"debit_in_account_currency": depreciation_amount,
		"reference_type": "Asset",
		"reference_name": asset.name,
		"cost_center": depreciation_cost_center,
	}

	je.append("accounts", credit_entry)
	je.append("accounts", debit_entry)

	je.flags.ignore_permissions = True
	je.flags.ignore_mandatory_dimension = True

	# a system entry: the user selling or scrapping the asset may not read the accounts it posts to
	ignore_account_permission = frappe.flags.ignore_account_permission
	frappe.flags.ignore_account_permission = True
	try:
		je.save()
		if not je.meta.get_workflow():
			je.submit()
	finally:
		frappe.flags.ignore_account_permission = ignore_account_permission

	for d in rows:
		d.db_set("journal_entry", je.name)

	idx = cint(rows[0].finance_book_id)
	finance_books = asset.get("finance_books")[idx - 1]
	finance_books.value_after_depreciation -= depreciation_amount
	finance_books.db_update()


def get_last_depreciation_date(asset_name, finance_book=None):
	filters = {
		"parenttype": "Asset",
		"parent": asset_name,
		"journal_entry": ("is", "set"),
	}
	if finance_book:
		filters["finance_book"] = finance_book

	return frappe.db.get_value("Depreciation Schedule", filters, "schedule_date", order_by="schedule_date desc")


def depreciate_asset_on_disposal(asset, date):
	# book the depreciation up to the disposal date, including the share of the period it falls in
	if not asset.calculate_depreciation:
		return

	for finance_book in asset.get("finance_books"):
		split_depreciation_at_disposal_date(asset, finance_book, date)

	book_depreciation_entries(asset, date)


def split_depreciation_at_disposal_date(asset, finance_book, date):
	date = getdate(date)
	schedules = sorted(
		[d for d in asset.get("schedules") if (cint(d.finance_book_id) or 1) == finance_book.idx],
		key=lambda d: (getdate(d.schedule_date), d.idx),
	)

	next_index = next((i for i, d in enumerate(schedules) if getdate(d.schedule_date) > date), None)
	if next_index is None:
		return

	next_row = schedules[next_index]
	if next_row.journal_entry or next_row.skip_depreciation_entry or not flt(next_row.depreciation_amount):
		return

	if next_index:
		from_date = getdate(schedules[next_index - 1].schedule_date)
	else:
		months = 1 if asset.allow_monthly_depreciation else cint(finance_book.frequency_of_depreciation)
		from_date = max(getdate(asset.available_for_use_date), getdate(add_months(next_row.schedule_date, -months)))

	days = date_diff(date, from_date)
	period_days = date_diff(next_row.schedule_date, from_date)
	if days <= 0 or period_days <= 0:
		return

	precision = next_row.precision("depreciation_amount")
	amount = flt(flt(next_row.depreciation_amount) * days / period_days, precision)
	if not amount:
		return

	next_row.depreciation_amount = flt(flt(next_row.depreciation_amount) - amount, precision)

	split_row = asset.append("schedules", {
		"schedule_date": date,
		"depreciation_amount": amount,
		"accumulated_depreciation_amount": flt(next_row.accumulated_depreciation_amount) - next_row.depreciation_amount,
		"depreciation_method": next_row.depreciation_method,
		"finance_book": next_row.finance_book,
		"finance_book_id": next_row.finance_book_id,
		"is_disposal_depreciation": 1,
	})

	# the new row takes the place of the row it was split from
	split_row.idx = next_row.idx
	for d in asset.get("schedules"):
		if d is not split_row and d.idx >= split_row.idx:
			d.idx += 1
			d.db_update()

	asset.schedules.sort(key=lambda d: d.idx)
	split_row.db_insert()


def reverse_depreciation_on_disposal(asset_name, date):
	# a cancelled sale or restored scrap merges the split period back into its row;
	# a split of an earlier sale, before the asset was returned, stays
	asset = frappe.get_doc("Asset", asset_name)
	split_rows = get_disposal_split_rows(asset, date)
	if not split_rows:
		return

	for d in split_rows:
		if d.journal_entry:
			je = frappe.get_doc("Journal Entry", d.journal_entry)
			je.flags.ignore_permissions = True
			# unlinks the row and adds its amount back to the asset's value
			je.cancel()

	asset.reload()
	for split_row in get_disposal_split_rows(asset, date):
		next_row = next(
			d for d in sorted(asset.get("schedules"), key=lambda d: (getdate(d.schedule_date), d.idx))
			if d.finance_book_id == split_row.finance_book_id and getdate(d.schedule_date) > getdate(split_row.schedule_date)
		)

		# nothing books depreciation of a disposed asset, so the row it was split from is still unbooked
		next_row.depreciation_amount = flt(flt(next_row.depreciation_amount) + flt(split_row.depreciation_amount),
			next_row.precision("depreciation_amount"))
		next_row.db_update()

		asset.schedules.remove(split_row)
		frappe.db.delete("Depreciation Schedule", split_row.name)

	for i, d in enumerate(asset.get("schedules"), 1):
		if d.idx != i:
			d.idx = i
			d.db_update()

	asset.set_status()


def get_disposal_split_rows(asset, date):
	return [
		d for d in asset.get("schedules")
		if d.is_disposal_depreciation and getdate(d.schedule_date) == getdate(date)
	]


def get_depreciation_accounts(asset):
	fixed_asset_account = accumulated_depreciation_account = depreciation_expense_account = None

	accounts = frappe.db.get_value("Asset Category Account",
		filters={"parent": asset.asset_category, "company_name": asset.company},
		fieldname=["fixed_asset_account", "accumulated_depreciation_account",
			"depreciation_expense_account"], as_dict=1)

	if accounts:
		fixed_asset_account = accounts.fixed_asset_account
		accumulated_depreciation_account = accounts.accumulated_depreciation_account
		depreciation_expense_account = accounts.depreciation_expense_account

	if not accumulated_depreciation_account or not depreciation_expense_account:
		accounts = frappe.get_cached_value("Company", asset.company,
			["accumulated_depreciation_account", "depreciation_expense_account"])

		if not accumulated_depreciation_account:
			accumulated_depreciation_account = accounts[0]
		if not depreciation_expense_account:
			depreciation_expense_account = accounts[1]

	if not fixed_asset_account or not accumulated_depreciation_account or not depreciation_expense_account:
		frappe.throw(_("Please set Depreciation related Accounts in Asset Category {0} or Company {1}")
			.format(asset.asset_category, asset.company))

	return fixed_asset_account, accumulated_depreciation_account, depreciation_expense_account


@frappe.whitelist()
def scrap_asset(asset_name: str):
	asset = frappe.get_doc("Asset", asset_name)
	asset.check_permission("write")
	if not frappe.has_permission("Journal Entry", "create"):
		frappe.throw(_("Scrapping an Asset posts a Journal Entry, which you are not permitted to create"),
			frappe.PermissionError)

	if asset.docstatus != 1:
		frappe.throw(_("Asset {0} must be submitted").format(asset.name))
	elif asset.status in ("Cancelled", "Sold", "Scrapped"):
		frappe.throw(_("Asset {0} cannot be scrapped, as it is already {1}").format(asset.name, asset.status))

	date = today()
	last_depreciation_date = get_last_depreciation_date(asset.name)
	if last_depreciation_date and getdate(date) < getdate(last_depreciation_date):
		frappe.throw(_("Asset {0} cannot be scrapped before its last depreciation entry dated {1}").format(
			asset.name, frappe.format(last_depreciation_date, "Date"),
		))

	depreciate_asset_on_disposal(asset, date)
	asset.reload()

	depreciation_series = frappe.get_cached_value("Company", asset.company, "series_for_depreciation_entry")

	je = frappe.new_doc("Journal Entry")
	je.voucher_type = "Journal Entry"
	je.naming_series = depreciation_series
	je.posting_date = date
	je.company = asset.company
	je.user_remark = "Scrap Entry for asset {0}".format(asset_name)
	je.is_system_generated = True

	accounting_dimensions = get_accounting_dimensions()
	for dimension_field in accounting_dimensions + ["cost_center"]:
		if asset.get(dimension_field):
			je.set(dimension_field, asset.get(dimension_field))

	for entry in get_gl_entries_on_asset_disposal(asset):
		entry.update({
			"reference_type": "Asset",
			"reference_name": asset_name,
		})
		je.append("accounts", entry)

	je.flags.ignore_permissions = True
	je.flags.ignore_mandatory_dimension = True
	je.submit()

	frappe.db.set_value("Asset", asset_name, "disposal_date", date)
	frappe.db.set_value("Asset", asset_name, "journal_entry_for_scrap", je.name)
	asset.set_status("Scrapped")

	frappe.msgprint(_("Asset scrapped via Journal Entry {0}").format(je.name))


@frappe.whitelist()
def restore_asset(asset_name: str):
	asset = frappe.get_doc("Asset", asset_name)
	asset.check_permission("write")
	if not frappe.has_permission("Journal Entry", "cancel"):
		frappe.throw(_("Restoring an Asset cancels its scrap Journal Entry, which you are not permitted to cancel"),
			frappe.PermissionError)

	je = asset.journal_entry_for_scrap
	if not je:
		frappe.throw(_("Asset {0} is not scrapped").format(asset.name))

	disposal_date = asset.disposal_date
	asset.db_set("disposal_date", None)
	asset.db_set("journal_entry_for_scrap", None)

	frappe.get_doc("Journal Entry", je).cancel()

	reverse_depreciation_on_disposal(asset.name, disposal_date)
	asset.reload()
	asset.set_status()


def get_gl_entries_on_asset_disposal(asset: Document, selling_amount: float = 0, finance_book: str | None = None):
	fixed_asset_account, accumulated_depr_account, _depr_expense_account = get_depreciation_accounts(asset)
	disposal_account, depreciation_cost_center = get_disposal_account_and_cost_center(asset.company)
	depreciation_cost_center = asset.cost_center or depreciation_cost_center

	idx = 1
	if finance_book:
		for d in asset.finance_books:
			if d.finance_book == finance_book:
				idx = d.idx
				break

	value_after_depreciation = (asset.finance_books[idx - 1].value_after_depreciation
		if asset.calculate_depreciation else asset.value_after_depreciation)
	accumulated_depr_amount = flt(asset.gross_purchase_amount) - flt(value_after_depreciation)

	gl_entries = [
		{
			"account": fixed_asset_account,
			"credit_in_account_currency": asset.gross_purchase_amount,
			"credit": asset.gross_purchase_amount,
			"cost_center": depreciation_cost_center,
		},
		{
			"account": accumulated_depr_account,
			"debit_in_account_currency": accumulated_depr_amount,
			"debit": accumulated_depr_amount,
			"cost_center": depreciation_cost_center,
		},
	]

	profit_amount = flt(selling_amount) - flt(value_after_depreciation)
	if profit_amount:
		debit_or_credit = "debit" if profit_amount < 0 else "credit"
		gl_entries.append({
			"account": disposal_account,
			"cost_center": depreciation_cost_center,
			debit_or_credit: abs(profit_amount),
			debit_or_credit + "_in_account_currency": abs(profit_amount),
		})

	return gl_entries


def get_gl_entries_on_asset_regain(asset: Document, refunded_amount: float = 0, finance_book: str | None = None):
	# a returned asset comes back at its value when sold: the reverse of selling it for the refunded amount
	gl_entries = get_gl_entries_on_asset_disposal(asset, refunded_amount, finance_book)
	for gle in gl_entries:
		for debit, credit in (("debit", "credit"), ("debit_in_account_currency", "credit_in_account_currency")):
			gle[debit], gle[credit] = gle.pop(credit, None), gle.pop(debit, None)

		for key in [k for k, v in gle.items() if v is None]:
			del gle[key]

	return gl_entries


@frappe.whitelist()
def get_disposal_account_and_cost_center(company: str):
	disposal_account, depreciation_cost_center = frappe.get_cached_value("Company", company,
		["disposal_account", "depreciation_cost_center"])

	if not disposal_account:
		frappe.throw(_("Please set 'Gain/Loss Account on Asset Disposal' in Company {0}").format(company))

	return disposal_account, depreciation_cost_center
