
# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from datetime import date

import frappe
from frappe import _
from frappe.database.utils import drop_index_if_exists
from frappe.model.document import Document
from frappe.utils import add_days, combine_datetime, format_datetime, formatdate, getdate, today

from erpnext.accounts.utils import get_fiscal_year
from erpnext.controllers.item_variant import ItemTemplateCannotHaveStock
from erpnext.stock.doctype.stock_ledger_entry_dependency.stock_ledger_entry_dependency import is_dependency_source


class StockFreezeError(frappe.ValidationError):
	pass


exclude_from_linked_with = True


class StockLedgerEntry(Document):
	def autoname(self):
		"""
		Temporarily name doc for fast insertion
		name will be changed using autoname options (in a scheduled job)
		"""
		self.name = frappe.generate_hash(txt="", length=10)

	def validate(self):
		self.flags.ignore_submit_comment = True
		from erpnext.stock.utils import validate_warehouse_company
		self.validate_mandatory()
		self.validate_item()
		self.validate_date()
		validate_warehouse_company(self.warehouse, self.company)
		self.scrub_posting_time()
		self.validate_and_set_fiscal_year()
		self.block_transactions_against_group_warehouse()

		# frappe always sets the current time on a new document
		if self.get("original_creation"):
			self.creation = self.original_creation

	def before_submit(self):
		self.validate_dependency()
		self.check_stock_frozen_date()
		self.check_warehouse_transaction_permission()

		if not self.get("via_landed_cost_voucher"):
			from erpnext.stock.doctype.serial_no.serial_no import process_serial_no
			process_serial_no(self)

		self.set_serial_no_table()

	def on_submit(self):
		if not self.get("via_landed_cost_voucher") and not self.get("skip_serial_no_ledger_validation"):
			from erpnext.stock.doctype.serial_no.serial_no import validate_serial_no_ledger
			validate_serial_no_ledger(self.serial_no, self.item_code, self.voucher_type, self.voucher_no, self.company)

	def validate_mandatory(self):
		mandatory = ["warehouse", "posting_date", "voucher_type", "voucher_no", "company"]
		for k in mandatory:
			if not self.get(k):
				frappe.throw(_("{0} is required").format(self.meta.get_label(k)))

		if self.voucher_type != "Stock Reconciliation" and not self.actual_qty:
			frappe.throw(_("Actual Qty is mandatory"))

	def validate_date(self):
		if not self.get("via_landed_cost_voucher") and getdate(self.posting_date) > getdate(today()) and self.is_cancelled == "No":
			frappe.throw(_("Stock cannot be created for a future date {0}").format(self.get_formatted("posting_date")))

	def validate_item(self):
		item = frappe.db.get_value("Item", self.item_code,
			["item_name", "has_batch_no", "is_stock_item", "has_variants", "stock_uom"], as_dict=1, cache=True)
		if not item:
			frappe.throw(_("Item {0} not found").format(self.item_code))

		if not item.is_stock_item:
			frappe.throw(_("Item {0} must be a stock Item").format(self.item_code))

		self.validate_batch(item)

		if item.has_variants:
			frappe.throw(_("Stock cannot exist for Item {0} since has variants").format(self.item_code),
				ItemTemplateCannotHaveStock)

		self.stock_uom = item.stock_uom

	def validate_batch(self, item):
		# a cancellation only reverses what was accepted
		if self.is_cancelled != "No":
			return

		item_label = self.item_code if self.item_code == item.item_name else f"{self.item_code}: {item.item_name}"
		if item.has_batch_no and not self.batch_no:
			frappe.throw(_("Batch number is mandatory for Item {0}").format(frappe.bold(item_label)))
		if not item.has_batch_no and self.batch_no:
			frappe.throw(_("Item {0} cannot have Batch").format(frappe.bold(item_label)))

		if not self.batch_no:
			return

		batch = frappe.db.get_value("Batch", self.batch_no, ["item", "expiry_date"], as_dict=1, cache=True)
		if not batch or batch.item != self.item_code:
			frappe.throw(_("{0} is not a valid Batch Number for Item {1}").format(self.batch_no, frappe.bold(item_label)))

		# Stock Entries can move or write off expired stock
		expired = batch.expiry_date and getdate(self.posting_date) > getdate(batch.expiry_date)
		if expired and self.voucher_type != "Stock Entry":
			frappe.throw(_("Batch {0} of Item {1} has expired.").format(self.batch_no, self.item_code))

	def validate_dependency(self):
		# this validation also prevents circular dependency when checking whether dependency reference exists
		if not self.dependencies:
			return

		dependency_map = {}
		for d in self.dependencies:
			dependency_key = (d.dependent_voucher_type, d.dependent_voucher_no, d.dependent_voucher_detail_no)
			if dependency_key in dependency_map:
				frappe.throw(_("Duplicate Stock Ledger Entry Dependency found"))

			dependency_map[dependency_key] = d

			if d.dependency_percentage <= 0:
				frappe.throw(_("Invalid Dependency Percentage {0} in Stock Ledger Entry")
					.format(frappe.format(d.dependency_percentage)))

		dependency_keys = list(dependency_map.keys())
		dependent_sles = frappe.db.sql("""
			select name, voucher_type, voucher_no, voucher_detail_no, item_code, warehouse, batch_no,
				actual_qty, posting_date, posting_time
			from `tabStock Ledger Entry`
			where (voucher_type, voucher_no, voucher_detail_no) in %s
				and name != %s
		""", [dependency_keys, self.name], as_dict=1)

		sources_by_key = {}
		for dep_sle in dependent_sles:
			dependency_key = (dep_sle.voucher_type, dep_sle.voucher_no, dep_sle.voucher_detail_no)
			if is_dependency_source(dependency_map[dependency_key], dep_sle):
				sources_by_key.setdefault(dependency_key, []).append(dep_sle)

		posting_datetime = combine_datetime(self.posting_date, self.posting_time)
		for dependency_key, d in dependency_map.items():
			# exactly one SLE, except that a bundle's component can be delivered in parts
			sources = sources_by_key.get(dependency_key, [])
			allow_multiple = d.dependency_type == "Rate" and d.dependent_item_code
			if not sources or (len(sources) > 1 and not allow_multiple):
				frappe.throw(_("Invalid reference in Stock Ledger Entry Dependency"))

			for dep_sle in sources:
				dependency_datetime = combine_datetime(dep_sle.posting_date, dep_sle.posting_time)
				if posting_datetime < dependency_datetime:
					frappe.throw(_("Posting Date/Time cannot be before {0} ({1})").format(
						frappe.get_desk_link(dep_sle.voucher_type, dep_sle.voucher_no),
						format_datetime(dependency_datetime),
					))

	def check_stock_frozen_date(self):
		stock_frozen_upto = frappe.db.get_single_value("Stock Settings", "stock_frozen_upto")
		if stock_frozen_upto:
			stock_auth_role = frappe.db.get_single_value("Stock Settings", "stock_auth_role")
			if getdate(self.posting_date) <= getdate(stock_frozen_upto) and stock_auth_role not in frappe.get_roles():
				frappe.throw(_("Stock transactions before {0} are frozen").format(formatdate(stock_frozen_upto)), StockFreezeError)

		stock_frozen_upto_days = int(frappe.db.get_single_value("Stock Settings", "stock_frozen_upto_days") or 0)
		if stock_frozen_upto_days:
			stock_auth_role = frappe.db.get_single_value("Stock Settings", "stock_auth_role")
			older_than_x_days_ago = (add_days(getdate(self.posting_date), stock_frozen_upto_days) <= date.today())
			if older_than_x_days_ago and stock_auth_role not in frappe.get_roles():
				frappe.throw(_("Not allowed to update stock transactions older than {0}").format(stock_frozen_upto_days), StockFreezeError)

	def check_warehouse_transaction_permission(self):
		if not self.get("via_landed_cost_voucher"):
			from erpnext.stock.doctype.warehouse.warehouse import check_warehouse_transaction_permission
			check_warehouse_transaction_permission(self.warehouse)

	def scrub_posting_time(self):
		if not self.posting_time or self.posting_time == "00:0":
			self.posting_time = "00:00"

	def validate_and_set_fiscal_year(self):
		if not self.fiscal_year:
			self.fiscal_year = get_fiscal_year(self.posting_date, company=self.company)[0]
		else:
			from erpnext.accounts.utils import validate_fiscal_year
			validate_fiscal_year(self.posting_date, self.fiscal_year, self.company,
				self.meta.get_label("posting_date"), self)

	def block_transactions_against_group_warehouse(self):
		from erpnext.stock.utils import is_group_warehouse
		is_group_warehouse(self.warehouse)

	def set_serial_no_table(self):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
		serial_nos = get_serial_nos(self.serial_no)

		self.serial_numbers = []
		for serial_no in serial_nos:
			self.append("serial_numbers", {"serial_no": serial_no})


def on_doctype_update():
	frappe.db.add_index(
		"Stock Ledger Entry",
		fields=["posting_date", "posting_time", "creation"],
		index_name="posting_sort_index",
	)

	# to find an item's previous entry without reading, or locking, all of its entries
	frappe.db.add_index(
		"Stock Ledger Entry",
		fields=["item_code", "warehouse", "posting_date", "posting_time", "creation"],
		index_name="item_warehouse_posting_index",
	)
	# the same for a batch. Batches belong to one item
	frappe.db.add_index(
		"Stock Ledger Entry",
		fields=["batch_no", "warehouse", "posting_date", "posting_time", "creation"],
		index_name="batch_warehouse_posting_index",
	)

	# every new table gets it, but the list is sorted by creation
	drop_index_if_exists("tabStock Ledger Entry", "modified")
