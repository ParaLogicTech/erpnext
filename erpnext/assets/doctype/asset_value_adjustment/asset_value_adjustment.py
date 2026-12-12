# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, formatdate, get_link_to_form, getdate

from erpnext.assets.doctype.asset.depreciation import (
	book_depreciation_entries,
	get_depreciation_accounts,
	get_last_depreciation_date,
)
from erpnext.permissions import check_form_permission


class AssetValueAdjustment(Document):
	def validate(self):
		self.validate_asset()
		self.validate_date()
		self.set_current_asset_value()
		self.validate_new_asset_value()
		self.set_difference_amount()
		self.validate_difference_amount()

	def before_submit(self):
		# the adjustment starts from the value on its date
		asset = frappe.get_doc("Asset", self.asset)
		if asset.calculate_depreciation:
			book_depreciation_entries(asset, self.date)
			self.set_current_asset_value()
			self.validate_new_asset_value()
			self.set_difference_amount()
			self.validate_difference_amount()

	def on_submit(self):
		self.make_depreciation_entry()
		self.update_asset(-flt(self.difference_amount))

	def before_cancel(self):
		self.validate_asset_not_disposed()

	def on_cancel(self):
		if self.journal_entry:
			frappe.throw(_("Cancel the journal entry {0} first").format(self.journal_entry))

		self.update_asset(flt(self.difference_amount))

	def validate_asset(self):
		if frappe.db.get_value("Asset", self.asset, "docstatus") != 1:
			frappe.throw(_("Asset {0} must be submitted").format(get_link_to_form("Asset", self.asset)))

		self.validate_asset_not_disposed()

	def validate_asset_not_disposed(self):
		status, disposal_date = frappe.db.get_value("Asset", self.asset, ["status", "disposal_date"])
		if disposal_date or status in ("Sold", "Scrapped"):
			frappe.throw(_("Asset {0} is disposed, its value cannot be adjusted").format(
				get_link_to_form("Asset", self.asset),
			))

	def validate_date(self):
		asset_purchase_date = frappe.db.get_value("Asset", self.asset, "purchase_date")
		if getdate(self.date) < getdate(asset_purchase_date):
			frappe.throw(_("Asset Value Adjustment cannot be posted before Asset's purchase date <b>{0}</b>.")
				.format(formatdate(asset_purchase_date)), title=_("Incorrect Date"))

		last_depreciation_date = get_last_depreciation_date(self.asset, self.finance_book)
		if last_depreciation_date and getdate(self.date) < getdate(last_depreciation_date):
			frappe.throw(_("Asset Value Adjustment cannot be posted before the last depreciation entry dated {0}")
				.format(formatdate(last_depreciation_date)), title=_("Incorrect Date"))

	def validate_new_asset_value(self):
		if flt(self.new_asset_value) < 0:
			frappe.throw(_("New Asset Value cannot be negative"))

		asset = frappe.get_doc("Asset", self.asset)
		# the adjustment is booked as depreciation, so the value can't go above the asset's cost
		if flt(self.new_asset_value) > flt(asset.gross_purchase_amount):
			frappe.throw(_("New Asset Value cannot be more than the Gross Purchase Amount {0}").format(
				frappe.format(asset.gross_purchase_amount, "Currency"),
			))

		if not asset.calculate_depreciation:
			return

		if not self.finance_book and len(asset.finance_books) > 1:
			frappe.throw(_("Asset {0} has more than one Finance Book, select the one to adjust").format(
				get_link_to_form("Asset", asset.name),
			))

		book = get_finance_book_row(asset, self.finance_book)
		if flt(self.new_asset_value) < flt(book.expected_value_after_useful_life):
			frappe.throw(_("New Asset Value cannot be less than the Expected Value After Useful Life {0}").format(
				frappe.format(book.expected_value_after_useful_life, "Currency"),
			))

	def set_difference_amount(self):
		self.difference_amount = flt(self.current_asset_value) - flt(self.new_asset_value)

	def validate_difference_amount(self):
		if not flt(self.difference_amount, self.precision("difference_amount")):
			frappe.throw(_("New Asset Value must differ from the Current Asset Value {0}").format(
				frappe.format(self.current_asset_value, "Currency"),
			))

	def set_current_asset_value(self):
		if self.asset:
			self.current_asset_value = get_current_asset_value(self.asset, self.finance_book)

	def make_depreciation_entry(self):
		asset = frappe.get_doc("Asset", self.asset)
		_fixed_asset_account, accumulated_depreciation_account, depreciation_expense_account = \
			get_depreciation_accounts(asset)

		depreciation_cost_center, depreciation_series = frappe.get_cached_value("Company", asset.company,
			["depreciation_cost_center", "series_for_depreciation_entry"])

		je = frappe.new_doc("Journal Entry")
		je.voucher_type = "Depreciation Entry"
		je.naming_series = depreciation_series
		je.posting_date = self.date
		je.company = self.company
		je.finance_book = self.finance_book
		je.remark = "Depreciation Entry against {0} worth {1}".format(self.asset, self.difference_amount)
		je.is_system_generated = 1

		je.append("accounts", {
			"account": accumulated_depreciation_account,
			"credit_in_account_currency": self.difference_amount,
			"cost_center": depreciation_cost_center or self.cost_center,
		})

		je.append("accounts", {
			"account": depreciation_expense_account,
			"debit_in_account_currency": self.difference_amount,
			"cost_center": depreciation_cost_center or self.cost_center,
		})

		je.flags.ignore_permissions = True
		je.submit()

		self.db_set("journal_entry", je.name)

	def update_asset(self, value_change):
		asset = frappe.get_doc("Asset", self.asset)
		if not asset.calculate_depreciation:
			asset.db_set("value_after_depreciation", flt(asset.value_after_depreciation) + value_change)
			return

		book = get_finance_book_row(asset, self.finance_book)
		book.value_after_depreciation = flt(flt(book.value_after_depreciation) + value_change,
			book.precision("value_after_depreciation"))
		book.db_update()

		reschedule_unbooked_depreciation(asset, book)
		asset.set_status()


def get_finance_book_row(asset, finance_book=None):
	if not finance_book:
		return asset.finance_books[0]

	for d in asset.finance_books:
		if d.finance_book == finance_book:
			return d

	frappe.throw(_("Asset {0} has no Finance Book {1}").format(get_link_to_form("Asset", asset.name), finance_book))


def reschedule_unbooked_depreciation(asset, book):
	# what is left to depreciate is spread over the unbooked rows in proportion to their amounts,
	# so the schedule keeps its shape and a cancelled adjustment gives the old amounts back
	unbooked = [
		d for d in asset.get("schedules")
		if (cint(d.finance_book_id) or 1) == book.idx and not d.journal_entry and not d.skip_depreciation_entry
	]
	depreciable = flt(book.value_after_depreciation) - flt(book.expected_value_after_useful_life)
	if not unbooked:
		if flt(depreciable, book.precision("value_after_depreciation")):
			frappe.throw(_("Asset {0} has no unbooked depreciation left to take the change in value").format(
				get_link_to_form("Asset", asset.name),
			))
		return

	# rows left at zero, e.g. by an adjustment down to the value after useful life, share it equally
	weights = [flt(d.depreciation_amount) for d in unbooked]
	if sum(weights) <= 0:
		weights = [1] * len(unbooked)

	precision = unbooked[0].precision("depreciation_amount")
	for d, weight in zip(unbooked, weights, strict=True):
		d.depreciation_amount = flt(depreciable * weight / sum(weights), precision)

	# the last row takes the rounding difference
	unbooked[-1].depreciation_amount = flt(
		depreciable - sum(d.depreciation_amount for d in unbooked[:-1]), precision,
	)

	value_after_depreciation = flt(book.value_after_depreciation)
	for d in unbooked:
		value_after_depreciation -= d.depreciation_amount
		d.accumulated_depreciation_amount = flt(flt(asset.gross_purchase_amount) - value_after_depreciation,
			d.precision("accumulated_depreciation_amount"))
		d.db_update()


@frappe.whitelist()
def get_current_asset_value_for_form(asset: str, finance_book: str | None = None):
	check_form_permission("Asset Value Adjustment")

	return get_current_asset_value(asset=asset, finance_book=finance_book)


def get_current_asset_value(asset: str, finance_book: str | None = None):
	asset = frappe.get_doc("Asset", asset)
	if not asset.calculate_depreciation:
		return flt(asset.value_after_depreciation)

	return flt(get_finance_book_row(asset, finance_book).value_after_depreciation)
