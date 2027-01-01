# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json

import frappe
import frappe.defaults
from frappe import _
from frappe.model.meta import get_field_precision
from frappe.utils import cint, create_batch, cstr, flt, formatdate

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_all_dimension_fields
from erpnext.accounts.doctype.accounting_period.accounting_period import get_closed_accounting_period
from erpnext.accounts.doctype.gl_entry.gl_entry import (
	AccountsFrozen,
	ClosedAccountingPeriod,
	check_freezing_date,
	get_accounts_frozen_till_date,
	validate_closed_accounting_period,
)
from erpnext.accounts.doctype.stock_accounting_repost.stock_accounting_repost import (
	JOB_ERRORS,
	add_stock_accounting_reposts,
	delete_failed_stock_accounting_reposts,
	get_stock_accounting_repost_status,
	get_voucher_stock_accounting_repost_status,
	is_over_stock_accounting_repost_limit,
	log_unexpected_error,
)
from erpnext.accounts.doctype.transaction_type.transaction_type import is_expired_stock_allowed
from erpnext.accounts.general_ledger import (
	delete_gl_entries,
	delete_voucher_gl_entries,
	make_gl_entries,
	process_gl_map,
)
from erpnext.accounts.stock_accounting_adjustment import (
	ADJUSTABLE_STOCK_VOUCHER_TYPES,
	can_post_stock_accounting_adjustment,
	get_concurrent_stock_accounting_adjustments,
	get_gl_entries_for_stock_repost,
	get_rounded_gl_entries,
	get_stock_accounting_adjustment_names,
	get_stock_accounting_adjustment_rows,
	get_stock_accounting_difference_rows,
	is_frozen_for_stock_accounting,
	is_stock_accounting_adjustment_allowed,
	is_stock_accounting_adjustment_in_use,
	post_stock_accounting_adjustments,
	validate_no_stock_accounting_adjustments,
	wait_for_other_stock_accounting_adjustments,
)
from erpnext.accounts.utils import get_fiscal_year
from erpnext.controllers.accounts_controller import AccountsController
from erpnext.stock import get_warehouse_account_map
from erpnext.stock.doctype.bin.bin import get_cached_bin_qty
from erpnext.stock.stock_ledger import get_current_sles, get_valuation_rate


class QualityInspectionRequiredError(frappe.ValidationError):
	pass


class QualityInspectionRejectedError(frappe.ValidationError):
	pass


class QualityInspectionNotSubmittedError(frappe.ValidationError):
	pass


class WarehouseRequired(frappe.ValidationError):
	pass


class StockController(AccountsController):
	def onload(self):
		super().onload()
		self.set_stock_accounting_adjustments_onload()
		self.set_stock_accounting_reposts_onload()

	def validate(self):
		super().validate()
		self.validate_inspection()
		self.validate_serialized_batch()
		self.validate_customer_provided_item()
		self.validate_vehicle_item()

	def make_gl_entries(self, gl_entries=None, repost_future_gle=True, from_repost=False, merge_entries=True):
		if self.docstatus == 2:
			delete_gl_entries(voucher_type=self.doctype, voucher_no=self.name)

		if cint(erpnext.is_perpetual_inventory_enabled(self.company)):
			if self.docstatus == 1:
				if not gl_entries:
					gl_entries = get_gl_entries_for_stock_repost(self) if from_repost else self.get_gl_entries()
				make_gl_entries(gl_entries, from_repost=from_repost, merge_entries=merge_entries)

			if repost_future_gle or self.flags.repost_future_gle:
				update_gl_entries_for_reposted_stock_vouchers((self.doctype, self.name),
					adjustment_args=self.get_stock_accounting_adjustment_args())

		elif self.doctype in ["Purchase Receipt", "Purchase Invoice"] and self.docstatus == 1:
			gl_entries = []
			gl_entries = self.get_asset_gl_entry(gl_entries)
			make_gl_entries(gl_entries, from_repost=from_repost, merge_entries=merge_entries)

	def validate_serialized_batch(self):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
		for d in self.get("items"):
			if not (hasattr(d, "serial_no") and d.serial_no and d.batch_no):
				continue

			serial_nos = get_serial_nos(d.serial_no)
			for serial_no_data in frappe.get_all("Serial No", filters={"name": ("in", serial_nos)}, fields=["batch_no", "name"]):
				if serial_no_data.batch_no != d.batch_no:
					frappe.throw(_("Row #{0}: Serial No {1} does not belong to Batch {2}")
						.format(d.idx, serial_no_data.name, d.batch_no))

	def get_gl_entries(self):
		return self.get_stock_ledger_gl_entries()

	def get_stock_ledger_gl_entries(self, use_unbilled_stock_account=False):
		warehouse_account = get_warehouse_account_map(self.company)
		sle_map = self.get_stock_ledger_entry_map()
		voucher_items = self.get_stock_voucher_items(sle_map)

		gl_list = []
		warehouse_with_no_account = []

		precision = frappe.get_precision("GL Entry", "debit")
		for item_row in voucher_items:
			sle_list = sle_map.get(item_row.name)
			if sle_list:
				for sle in sle_list:
					if warehouse_account.get(sle.warehouse):
						expense_account = item_row.expense_account
						if use_unbilled_stock_account and item_row.get("unbilled_stock_account"):
							expense_account = item_row.get("unbilled_stock_account")
						else:
							self.check_expense_account(item_row)

						item_gles = []

						item_gles.append(self.get_gl_dict({
							"account": warehouse_account[sle.warehouse]["account"],
							"against": expense_account,
							"cost_center": item_row.get("cost_center") or self.get("cost_center"),
							"project": item_row.get("project") or self.get("project"),
							"remarks": self.get("remarks") or "Accounting Entry for Stock",
							"debit": flt(sle.stock_value_difference, precision),
							"is_opening": item_row.get("is_opening") or self.get("is_opening") or "No",
						}, warehouse_account[sle.warehouse]["account_currency"], item=item_row))

						# to target warehouse / expense account
						item_gles.append(self.get_gl_dict({
							"account": expense_account,
							"against": warehouse_account[sle.warehouse]["account"],
							"cost_center": item_row.get("cost_center") or self.get("cost_center"),
							"remarks": self.get("remarks") or "Accounting Entry for Stock",
							"credit": flt(sle.stock_value_difference, precision),
							"project": item_row.get("project") or self.get("project"),
							"is_opening": item_row.get("is_opening") or self.get("is_opening") or "No",
						}, item=item_row))

						if sle.stock_value_difference < 0:
							item_gles = reversed(item_gles)

						gl_list += item_gles

					elif sle.warehouse not in warehouse_with_no_account:
						warehouse_with_no_account.append(sle.warehouse)

		self.validate_warehouse_with_no_account(warehouse_with_no_account)

		return process_gl_map(gl_list)

	def validate_warehouse_with_no_account(self, warehouse_with_no_account):
		if warehouse_with_no_account:
			for wh in warehouse_with_no_account:
				if frappe.db.get_value("Warehouse", wh, "company"):
					frappe.throw(_("Warehouse {0} is not linked to any account, "
						"please mention the account in the Warehouse or "
						"set default inventory account in company {1}.").format(wh, self.company))

	def get_stock_items(self, item_codes=None):
		stock_items = []

		if item_codes is None:
			item_codes = [item.item_code for item in self.get("items") if item.item_code]

		if item_codes:
			item_codes = list(set(item_codes))

			stock_items = frappe.db.sql_list("""
				select name
				from `tabItem`
				where name in %s and is_stock_item = 1
			""", [item_codes])

		return stock_items

	def get_serialized_items(self):
		serialized_items = []
		item_codes = list(set([d.item_code for d in self.get("items")]))
		if item_codes:
			serialized_items = frappe.db.sql_list("""select name from `tabItem`
				where has_serial_no=1 and name in ({})""".format(", ".join(["%s"] * len(item_codes))),
				tuple(item_codes))

		return serialized_items

	def get_stock_voucher_items(self, sle_map):
		return self.get("items")

	def get_stock_ledger_entry_map(self):
		stock_ledger = {}
		stock_ledger_entries = get_current_sles({"voucher_type": self.doctype, "voucher_no": self.name}, [
			"name", "voucher_detail_no", "item_code", "warehouse",
			"posting_date", "posting_time",
			"stock_value_difference", "valuation_rate", "actual_qty", "qty_after_transaction",
		], find_with_lock=self.flags.for_update)

		for sle in stock_ledger_entries:
			stock_ledger.setdefault(sle.voucher_detail_no, []).append(sle)

		return stock_ledger

	def auto_create_batches(self, warehouse_field, item_condition=None, set_manufacturing_date=False):
		"""Create batches if required. Called before submit"""
		from erpnext.stock.stock_balance import update_bin_expired_qty_for_batch

		for d in self.items:
			if not d.get(warehouse_field):
				continue

			if not d.batch_no:
				has_batch_no, create_new_batch = frappe.get_cached_value("Item", d.item_code, ["has_batch_no", "create_new_batch"])
				if has_batch_no and create_new_batch:
					if item_condition and not item_condition(d):
						continue

					batch_doc = frappe.get_doc({
						"doctype": "Batch",
						"item": d.item_code,
						"item_name": d.item_name,
						"supplier": getattr(self, "supplier", None),
						"reference_doctype": self.doctype,
						"reference_name": self.name,
						"expiry_date": d.get("batch_expiry_date"),
						"auto_created": 1,
					})
					if set_manufacturing_date and self.get("posting_date"):
						batch_doc.manufacturing_date = self.posting_date

					batch_doc.flags.ignore_permissions = True
					batch_doc.insert()

					d.batch_no = batch_doc.name
					d.db_set("batch_no", d.batch_no)
			elif d.get("batch_expiry_date"):
				if d.batch_expiry_date != frappe.db.get_value("Batch", d.batch_no, "expiry_date"):
					frappe.db.set_value("Batch", d.batch_no, "expiry_date", d.batch_expiry_date, notify=1)
					update_bin_expired_qty_for_batch(d.batch_no)

	def unlink_auto_created_batches(self):
		auto_created_batches = frappe.get_all("Batch", filters={
			"reference_doctype": self.doctype, "reference_name": self.name,
		}, pluck="name")

		for batch_no in auto_created_batches:
			frappe.db.set_value("Batch", batch_no, {"reference_doctype": None, "reference_name": None}, notify=1)

	def check_expense_account(self, item):
		if not item.get("expense_account"):
			frappe.throw(_("Row #{0}: Expense Account not set for Item {1}. Please set an Expense \
				Account in the Items table").format(item.idx, frappe.bold(item.item_code)),
				title=_("Expense Account Missing"))

		else:
			is_expense_account = frappe.db.get_value("Account", item.expense_account, "report_type", cache=1) == "Profit and Loss"
			if self.doctype not in ("Purchase Receipt", "Purchase Invoice", "Stock Reconciliation", "Stock Entry") and not is_expense_account:
				override_validation = self.get("transaction_type") and cint(frappe.get_cached_value("Transaction Type",
					self.get("transaction_type"), "allow_non_profit_and_loss_expense_account"))

				if not override_validation:
					frappe.throw(_("Expense / Difference account ({0}) must be a 'Profit or Loss' account")
						.format(item.get("expense_account")))

			if is_expense_account and not item.get("cost_center") and not self.get("cost_center"):
				frappe.throw(_("{0} {1}: Cost Center is mandatory for Item {2}").format(
					_(self.doctype), self.name, item.get("item_code")))

	def get_sl_entries(self, d, args):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

		sl_dict = frappe._dict({
			"item_code": d.get("item_code", None),
			"warehouse": d.get("warehouse", None),
			"posting_date": self.posting_date,
			"posting_time": self.posting_time,
			"fiscal_year": get_fiscal_year(self.posting_date, company=self.company)[0],
			"voucher_type": self.doctype,
			"voucher_no": self.name,
			"voucher_detail_no": d.name,
			"actual_qty": ((self.docstatus == 1 and 1) or -1) * flt(d.get("stock_qty")),
			"bundle_qty": ((self.docstatus == 1 and 1) or -1) * flt(d.get("bundle_qty")),
			"stock_uom": frappe.db.get_value("Item", args.get("item_code") or d.get("item_code"), "stock_uom", cache=1),
			"incoming_rate": 0,
			"company": self.company,
			"batch_no": cstr(d.get("batch_no")).strip(),
			"packing_slip": d.get("packing_slip", None),
			"serial_no": "\n".join(get_serial_nos(d.get("serial_no"))),
			"project": d.get("project") or self.get("project"),
			"is_cancelled": (self.docstatus == 2 and "Yes") or "No",
		})

		if self.get("customer"):
			sl_dict.update({
				"party_type": "Customer",
				"party": self.get("customer"),
			})
		elif self.get("supplier"):
			sl_dict.update({
				"party_type": "Supplier",
				"party": self.get("supplier"),
			})
		elif self.get("party_type") and self.get("party"):
			sl_dict.update({
				"party_type": self.get("party_type"),
				"party": self.get("party"),
			})

		sl_dict.update(args)
		return sl_dict

	def make_sl_entries(self, sl_entries, *, allow_negative_stock=False, via_landed_cost_voucher=False):
		from erpnext.stock.stock_ledger import make_sl_entries

		# a revalued receipt's entries keep their place among others at the same time
		if self.flags.stock_ledger_creation:
			for sle in sl_entries:
				key = (sle.voucher_detail_no, sle.item_code, sle.warehouse)
				sle.original_creation = self.flags.stock_ledger_creation.get(key)

		make_sl_entries(
			sl_entries,
			allow_negative_stock=allow_negative_stock,
			via_landed_cost_voucher=via_landed_cost_voucher,
		)

	def set_stock_accounting_reposts_onload(self):
		if self.docstatus != 0:
			self.set_onload("stock_accounting_reposts", get_stock_accounting_repost_status(self.doctype, self.name))
			self.set_onload("voucher_stock_accounting_repost",
				get_voucher_stock_accounting_repost_status(self.doctype, self.name))

	def set_stock_accounting_adjustments_onload(self):
		if (
			self.docstatus == 1
			and self.doctype in ADJUSTABLE_STOCK_VOUCHER_TYPES
			and frappe.has_permission("Journal Entry", "read")
		):
			self.set_onload("stock_accounting_adjustments", get_stock_accounting_adjustment_names(self.doctype, self.name))

	def is_stock_accounting_adjustable(self):
		return self.doctype in ADJUSTABLE_STOCK_VOUCHER_TYPES

	def can_adjust_stock_accounting_automatically(self):
		return False

	def get_stock_accounting_adjustment_args(self):
		return None

	def make_gl_entries_on_cancel(self, repost_future_gle=True):
		validate_no_stock_accounting_adjustments(self)
		delete_failed_stock_accounting_reposts([(self.doctype, self.name)])

		if frappe.db.exists("GL Entry", {"voucher_type": self.doctype, "voucher_no": self.name}):
			self.make_gl_entries(repost_future_gle=False)

		# later vouchers can change even if this one had no GL Entries
		if repost_future_gle and cint(erpnext.is_perpetual_inventory_enabled(self.company)):
			update_gl_entries_for_reposted_stock_vouchers((self.doctype, self.name),
				adjustment_args=self.get_stock_accounting_adjustment_args())

	def get_incoming_rate_for_sales_return(self, item_code=None, warehouse=None, batch_no=None, voucher_detail_no=None,
			against_document_type=None, against_document=None):
		incoming_rate = 0.0

		if against_document_type and against_document and voucher_detail_no:
			incoming_rate = frappe.db.sql("""
				select abs(sum(stock_value_difference) / sum(actual_qty))
				from `tabStock Ledger Entry`
				where voucher_type = %(voucher_type)s and voucher_no = %(voucher_no)s
					and voucher_detail_no = %(voucher_detail_no)s
					and (%(item_code)s is null or item_code = %(item_code)s)
					and (%(batch_no)s is null or batch_no = %(batch_no)s)
			""", {
				"voucher_type": against_document_type,
				"voucher_no": against_document,
				"voucher_detail_no": voucher_detail_no,
				"item_code": item_code,
				"batch_no": batch_no,
			})
			incoming_rate = flt(incoming_rate[0][0])
		elif against_document_type and against_document and item_code:
			incoming_rate = frappe.db.sql("""
				select abs(sum(stock_value_difference) / sum(actual_qty))
				from `tabStock Ledger Entry`
				where voucher_type = %s and voucher_no = %s
					and item_code = %s limit 1
			""", (against_document_type, against_document, item_code))
			incoming_rate = incoming_rate[0][0] if incoming_rate else 0.0
		elif item_code and warehouse:
			incoming_rate = get_valuation_rate(item_code, warehouse,
				self.doctype, self.name, batch_no, company=self.company)

		return incoming_rate

	def validate_warehouse(self):
		from erpnext.stock.utils import (
			validate_warehouse_branch,
			validate_warehouse_company,
			validate_warehouse_stock_type,
		)
		warehouses = list(set([d.warehouse for d in self.get("items") if d.get("warehouse")]))
		for w in warehouses:
			validate_warehouse_company(w, self.company)
			if self.get("branch"):
				validate_warehouse_branch(w, self.branch)
			if getattr(self, "selling_or_buying", None):
				validate_warehouse_stock_type(w, self.selling_or_buying, self.doctype)

	def validate_warehouse_mandatory(self):
		for d in self.get("items"):
			if d.get("warehouse"):
				continue
			if not d.get("item_code"):
				continue

			is_stock_item = cint(frappe.get_cached_value("Item", d.item_code, "is_stock_item"))
			if is_stock_item:
				frappe.throw(_("Row #{0}: Delivery Warehouse is mandatory for Stock Item {1}").format(
					d.idx, frappe.bold(d.item_code),
				), WarehouseRequired)

	def validate_inspection(self):
		"""Checks if quality inspection is set for Items that require inspection.
		On submit, throw an exception"""
		if self.get("is_return"):
			return

		inspection_required_fieldname = None
		if self.doctype in ["Purchase Receipt", "Purchase Invoice"]:
			inspection_required_fieldname = "inspection_required_before_purchase"
		elif self.doctype in ["Delivery Note", "Sales Invoice"]:
			inspection_required_fieldname = "inspection_required_before_delivery"

		if ((not inspection_required_fieldname and self.doctype != "Stock Entry") or
			(self.doctype == "Stock Entry" and not self.inspection_required) or
			(self.doctype in ["Sales Invoice", "Purchase Invoice"] and not self.update_stock)):
				return

		for d in self.get("items"):
			qa_required = False
			if (inspection_required_fieldname and not d.quality_inspection and
				frappe.get_cached_value("Item", d.item_code, inspection_required_fieldname)):
				qa_required = True
			elif self.doctype == "Stock Entry" and not d.quality_inspection and d.t_warehouse:
				qa_required = True
			if self.docstatus == 1 and d.quality_inspection:
				qa_doc = frappe.get_doc("Quality Inspection", d.quality_inspection)
				if qa_doc.docstatus == 0:
					link = frappe.utils.get_link_to_form("Quality Inspection", d.quality_inspection)
					frappe.throw(_("Quality Inspection: {0} is not submitted for the item: {1} in row {2}").format(link, d.item_code, d.idx), QualityInspectionNotSubmittedError)

				qa_failed = any([r.status == "Rejected" for r in qa_doc.readings])
				if qa_failed:
					frappe.throw(_("Row {0}: Quality Inspection rejected for item {1}")
						.format(d.idx, d.item_code), QualityInspectionRejectedError)
			elif qa_required:
				action = frappe.get_doc("Stock Settings").action_if_quality_inspection_is_not_submitted
				if self.docstatus == 1 and action == "Stop":
					frappe.throw(_("Quality Inspection required for Item {0} to submit").format(frappe.bold(d.item_code)),
						exc=QualityInspectionRequiredError)
				else:
					frappe.msgprint(_("Create Quality Inspection for Item {0}").format(frappe.bold(d.item_code)))

	def update_blanket_order(self):
		blanket_orders = list(set([d.blanket_order for d in self.items if d.blanket_order]))
		for blanket_order in blanket_orders:
			frappe.get_doc("Blanket Order", blanket_order).update_ordered_qty()

	def validate_customer_provided_item(self):
		for d in self.get("items"):
			# Customer Provided parts will have zero valuation rate
			if d.item_code and frappe.get_cached_value("Item", d.item_code, "is_customer_provided_item"):
				d.allow_zero_valuation_rate = 1

	def validate_vehicle_item(self):
		for d in self.get("items"):
			if not d.get("is_vehicle") and d.get("vehicle"):
				d.vehicle = None

			if d.get("is_vehicle"):
				is_receipt = (self.doctype == "Purchase Receipt"
					or (self.doctype == "Purchase Invoice" and self.update_stock)
					or (self.doctype == "Stock Entry" and d.get("t_warehouse") and not d.get("s_warehouse")))
				if d.meta.has_field("vehicle") and not d.get("vehicle") and not is_receipt:
					frappe.throw(_("Row #{0}: Vehicle must be set for Vehicle Item {1}").format(d.idx, d.item_code))

				if d.qty > 1 and d.get("vehicle"):
					frappe.throw(_("Row #{0}: Qty for Vehicle Item {1} ({2}) can not be greater than 1. "
						"Please split rows instead of increasing qty").format(d.idx, d.item_code, d.vehicle))

				if d.meta.has_field("serial_no"):
					d.serial_no = d.vehicle

	def validate_purchase_order_raw_material_qty(self):
		if not self.get("purchase_order"):
			return

		backflush_raw_materials_based_on = frappe.get_cached_value("Buying Settings", None,
			"backflush_raw_materials_of_subcontract_based_on")
		qty_allowance = flt(frappe.get_cached_value("Buying Settings", None,
			"over_transfer_allowance"))

		if backflush_raw_materials_based_on == "BOM":
			supplied_items = frappe.db.sql("""
				select rm_item_code, main_item_code, required_qty
				from `tabPurchase Order Item Supplied`
				where parent = %s
			""", self.purchase_order, as_dict=1)

			for row in self.items:
				item_code = row.get("original_item") or row.item_code
				precision = row.precision("qty")

				required_qty = sum([flt(d.required_qty) for d in supplied_items if d.rm_item_code == item_code])
				total_allowed = required_qty + (required_qty * (qty_allowance / 100))

				if not required_qty:
					frappe.throw(_("Item {0} not found in 'Raw Materials Supplied' table in Purchase Order {1}")
						.format(row.item_code, self.purchase_order))

				total_supplied = frappe.db.sql("""
					select sum(stock_qty)
					from `tabStock Entry Detail`, `tabStock Entry`
					where `tabStock Entry`.purchase_order = %s
						and `tabStock Entry`.docstatus = 1
						and `tabStock Entry Detail`.item_code = %s
						and `tabStock Entry Detail`.parent = `tabStock Entry`.name
				""", (self.purchase_order, row.item_code))[0][0]

				if flt(total_supplied, precision) > flt(total_allowed, precision):
					frappe.throw(_("Row {0}# Item {1} cannot be transferred more than {2} against Purchase Order {3}")
						.format(row.idx, row.item_code, total_allowed, self.purchase_order))

		elif backflush_raw_materials_based_on == "Material Transferred for Subcontract":
			subcontracted_items = frappe.db.sql_list("""
				select po_item.item_code
				from `tabPurchase Order Item` po_item
				inner join `tabItem` i on i.name = po_item.item_code
				where po_item.parent = %s and i.is_sub_contracted_item = 1
			""", self.purchase_order)

			for row in self.get("items"):
				if not row.subcontracted_item:
					frappe.throw(_("Row {0}: Subcontracted Item is mandatory for raw material {1}")
						.format(row.idx, frappe.bold(row.item_code)))

				if row.subcontracted_item not in subcontracted_items:
					frappe.throw(_("Row #{0}: Subcontracted Item {1} is not part of Purchase Order {2}").format(
						row.idx, frappe.bold(row.subcontracted_item), self.purchase_order,
					))

	def validate_packing_slips(self):
		def get_packing_slip_details(name):
			if not packing_slip_map.get(name):
				packing_slip_map[name] = frappe.db.get_value("Packing Slip", name, [
					"name", "docstatus", "status",
					"company", "customer", "supplier",
					"project", "warehouse", "weight_uom",
					"purchase_order",
				], as_dict=1)

			return packing_slip_map[name]

		is_stock_movement = (
			self.doctype == "Delivery Note"
			or (self.doctype == "Sales Invoice" and self.get("update_stock"))
			or self.doctype == "Stock Entry"
		)

		required_packing_slip_status = None
		if is_stock_movement:
			if self.get("is_return"):
				required_packing_slip_status = ("Delivered",)
			elif self.doctype == "Stock Entry":
				required_packing_slip_status = ("In Stock", "Rejected")
			else:
				required_packing_slip_status = ("In Stock",)

		# Validate Packing Slips
		packing_slip_map = {}
		for d in self.get("items"):
			if not d.get("packing_slip"):
				continue

			packing_slip = get_packing_slip_details(d.packing_slip)
			if not packing_slip:
				frappe.throw(_("Row #{0}: Packing Slip {1} does not exist").format(d.idx, d.packing_slip))

			if packing_slip.docstatus == 0:
				frappe.throw(_("Row #{0}: {1} is in draft").format(
					d.idx, frappe.get_desk_link("Packing Slip", packing_slip.name),
				))
			if packing_slip.docstatus == 2:
				frappe.throw(_("Row #{0}: {1} is cancelled").format(
					d.idx, frappe.get_desk_link("Packing Slip", packing_slip.name),
				))

			if required_packing_slip_status and packing_slip.status not in required_packing_slip_status:
				frappe.throw(_("Row #{0}: Cannot select {1} because its status is {2}").format(
					d.idx,
					frappe.get_desk_link("Packing Slip", packing_slip.name),
					frappe.bold(packing_slip.status),
				))

			if self.get("company") != packing_slip.company:
				frappe.throw(_("Row #{0}: Company does not match with {1}. Company must be {2}").format(
					d.idx, frappe.get_desk_link("Packing Slip", packing_slip.name), packing_slip.company,
				))

			if cstr(self.get("project")) != cstr(packing_slip.project):
				frappe.throw(_("Row #{0}: Project does not match with {1}. Project must be {2}").format(
					d.idx, frappe.get_desk_link("Packing Slip", packing_slip.name), packing_slip.project,
				))

			if (
				packing_slip.customer
				and self.get("customer") != packing_slip.customer
				and (self.doctype != "Stock Entry" or self.get("purpose") == "Send to Subcontractor")
			):
				frappe.throw(_("Row #{0}: Customer does not match with {1}. Customer must be {2}").format(
					d.idx, frappe.get_desk_link("Packing Slip", packing_slip.name), packing_slip.customer,
				))

			if packing_slip.supplier and self.get("supplier") != packing_slip.supplier:
				frappe.throw(_("Row #{0}: Supplier does not match with {1}. Supplier must be {2}").format(
					d.idx, frappe.get_desk_link("Packing Slip", packing_slip.name), packing_slip.supplier,
				))

			if packing_slip.purchase_order and self.get("purchase_order") != packing_slip.purchase_order:
				frappe.throw(_("Row #{0}: Purchase Order does not match with {1}. Purchase Order must be {2}").format(
					d.idx, frappe.get_desk_link("Packing Slip", packing_slip.name), packing_slip.purchase_order,
				))

			if d.meta.has_field("weight_uom") and d.weight_uom != packing_slip.weight_uom:
				frappe.throw(_("Row #{0}: Weight UOM does not match with {1}. Weight UOM must be {2}").format(
					d.idx, frappe.get_desk_link("Packing Slip", packing_slip.name), packing_slip.weight_uom,
				))

			warehouse_field = "s_warehouse" if self.doctype == "Stock Entry" else "warehouse"
			if is_stock_movement and d.get(warehouse_field) != packing_slip.warehouse and not self.get("is_return"):
				frappe.throw(_("Row #{0}: Warehouse does not match with {1}. Warehouse must be {2}").format(
					d.idx, frappe.get_desk_link("Packing Slip", packing_slip.name), packing_slip.warehouse,
				))

			if not d.get("packing_slip_item"):
				frappe.throw(_("Row #{0}: Missing Packing Slip Row Reference").format(d.idx))

			if is_stock_movement and not self.get("is_return"):
				packing_slip_qty = flt(frappe.db.get_value("Packing Slip Item", d.packing_slip_item, "qty", cache=1))

				if flt(d.qty) != packing_slip_qty:
					frappe.throw(_("Row #{0}: Qty does not match with {1}. Qty must be {2}").format(
						d.idx,
						frappe.get_desk_link("Packing Slip", packing_slip.name),
						frappe.bold(frappe.format(packing_slip_qty)),
					))

	def update_packing_slips(self):
		from erpnext.stock.stock_balance import update_bin_packed_qty_for_customers

		packing_slips = list(set([d.packing_slip for d in self.get("items") if d.get("packing_slip")]))
		item_warehouses = set()
		for name in packing_slips:
			doc = frappe.get_doc("Packing Slip", name)
			previous_warehouse = doc.warehouse
			doc.set_status(update=True)
			doc.notify_update()
			item_warehouses |= doc.get_item_warehouses(previous_warehouse, doc.warehouse)

		update_bin_packed_qty_for_customers(item_warehouses)


def lock_receipts_to_revalue(receipts):
	"""Before anything is saved: another transaction's change to their cost can't be seen in this one"""
	for doctype, name in sorted(set(receipts)):
		item_doctype = f"{doctype} Item"
		item_names = frappe.get_all(item_doctype, filters={"parent": name, "parenttype": doctype}, pluck="name")
		items = frappe.db.get_values(item_doctype, item_names, "*", order_by="name", as_dict=True)

		# by name, as locking them by parent would block new receipts
		frappe.db.get_value(doctype, name, "name", for_update=True)
		current_items = frappe.db.get_values(item_doctype, item_names, "*", order_by="name", as_dict=True, for_update=True)
		if items != current_items:
			frappe.throw(_("{0} was changed by another user. Please try again.").format(frappe.get_desk_link(doctype, name)),
				exc=frappe.TimestampMismatchError)


def repost_revalued_receipts(receipts, transaction=None):
	"""Updates the stock ledger of receipts whose cost the transaction changed, then the GL Entries of the receipts and
	later vouchers"""
	excluded_vouchers = None
	adjustment_args = None
	if transaction:
		# before the stock ledger, or a list of vouchers hides that only this date is wrong
		if flt(transaction.grand_total):
			validate_closed_accounting_period(transaction.company, transaction.posting_date, transaction.doctype)
			check_freezing_date(transaction.company, transaction.posting_date)

		excluded_vouchers = [(transaction.doctype, transaction.name)]
		adjustment_args = get_adjustment_args_for_revalued_receipts(receipts, transaction)

	for doc in receipts:
		doc.flags.stock_ledger_creation = get_stock_ledger_creation(doc)
		doc.docstatus = 2
		doc.update_stock_ledger(allow_negative_stock=True, via_landed_cost_voucher=True)
		doc.docstatus = 1
		doc.update_stock_ledger(allow_negative_stock=True, via_landed_cost_voucher=True)

		# skipped below, but assets and expenses are still posted
		if not cint(erpnext.is_perpetual_inventory_enabled(doc.company)):
			delete_voucher_gl_entries(doc.doctype, doc.name)
			doc.make_gl_entries(repost_future_gle=False, from_repost=True)

	update_gl_entries_for_reposted_stock_vouchers(excluded_vouchers, adjustment_args=adjustment_args,
		revalued_receipts=[(doc.doctype, doc.name) for doc in receipts])


def get_stock_ledger_creation(doc):
	sles = frappe.get_all("Stock Ledger Entry", filters={"voucher_type": doc.doctype, "voucher_no": doc.name},
		fields=["voucher_detail_no", "item_code", "warehouse", "creation"])
	return {(d.voucher_detail_no, d.item_code, d.warehouse): d.creation for d in sles}


def get_adjustment_args_for_revalued_receipts(receipts, transaction):
	header_dimensions = {}
	for fieldname in ["branch", *get_all_dimension_fields()]:
		values = {doc.get(fieldname) for doc in receipts}
		receipts_value = values.pop() if len(values) == 1 else None
		header_dimensions[fieldname] = transaction.get(fieldname) or receipts_value

	return frappe._dict({
		"posting_date": transaction.posting_date,
		"source_type": transaction.doctype,
		"source": transaction.name,
		"is_cancelled": transaction.docstatus == 2,
		# receipts are older than the transaction, so any later voucher can be in a closed period
		"all_stock_vouchers": True,
		"one_journal_entry": True,
		"header_dimensions": header_dimensions,
	})


def update_gl_entries_for_reposted_stock_vouchers(
	excluded_vouchers=None,
	only_if_value_changed=True,
	verbose=False,
	adjustment_args=None,
	revalued_receipts=None,
	source=None,
):
	# also without a changed stock value, e.g. for assets
	revalued_receipts = revalued_receipts or []

	if frappe.flags.stock_ledger_vouchers_reposted or revalued_receipts:
		stock_ledger_vouchers_reposted_sorted = sorted(frappe.flags.stock_ledger_vouchers_reposted or [],
			key=lambda d: (d.posting_date, d.posting_time))
		vouchers = [(d.voucher_type, d.voucher_no) for d in stock_ledger_vouchers_reposted_sorted]

		if only_if_value_changed:
			vouchers = [d for d in vouchers if d in frappe.flags.stock_ledger_vouchers_value_changed]

		vouchers = revalued_receipts + [d for d in vouchers if d not in revalued_receipts]

		if isinstance(excluded_vouchers, tuple):
			excluded_vouchers = [excluded_vouchers]

		# a delivery being submitted has no invoices yet, and looking for them would block those of later deliveries
		vouchers = [d for d in vouchers if d not in (excluded_vouchers or [])]
		if not source and excluded_vouchers:
			source = excluded_vouchers[0]

		unbilled_stock_vouchers = [d for d in get_unbilled_stock_vouchers(vouchers) if d not in (excluded_vouchers or [])]
		all_vouchers = list(dict.fromkeys(vouchers + unbilled_stock_vouchers))

		if source and is_over_stock_accounting_repost_limit(all_vouchers):
			add_stock_accounting_reposts(all_vouchers, source, adjustment_args, revalued_receipts)
		elif adjustment_args and adjustment_args.all_stock_vouchers:
			# together, to post one Journal Entry
			update_gl_entries_for_stock_voucher(all_vouchers, verbose=verbose, adjustment_args=adjustment_args,
				revalued_receipts=revalued_receipts)
		else:
			update_gl_entries_for_stock_voucher(vouchers, verbose=verbose, revalued_receipts=revalued_receipts)
			update_gl_entries_for_stock_voucher(unbilled_stock_vouchers, verbose=verbose, adjustment_args=adjustment_args,
				revalued_receipts=revalued_receipts)

		frappe.flags.stock_ledger_vouchers_reposted = None


def update_gl_entries_after(posting_date, posting_time, for_warehouses=None, for_items=None, item_warehouse_list=None):
	future_stock_vouchers = get_future_stock_vouchers(posting_date, posting_time,
		for_warehouses, for_items, item_warehouse_list)

	update_gl_entries_for_stock_voucher(future_stock_vouchers)

	update_gl_entries_for_stock_voucher(get_unbilled_stock_vouchers(future_stock_vouchers))


def get_unbilled_stock_vouchers(stock_vouchers):
	"""Sales Invoices and Delivery Note returns that clear a Delivery Note's unbilled stock at its delivered value, so
	their entries change when the Delivery Note's stock value does"""
	delivery_notes = [voucher_no for voucher_type, voucher_no in stock_vouchers if voucher_type == "Delivery Note"]
	if not delivery_notes:
		return []

	# left out before the locks below, unless submitted by others since this transaction started
	without_unbilled_stock = set(frappe.db.sql_list("""
		select dn.name
		from `tabDelivery Note` dn
		where dn.name in %s and dn.docstatus = 1 and not exists(
			select i.name from `tabDelivery Note Item` i
			where i.parent = dn.name and ifnull(i.unbilled_stock_account, '') != ''
		)
	""", [delivery_notes]))
	delivery_notes = [d for d in delivery_notes if d not in without_unbilled_stock]

	sales_invoices = []
	delivery_returns = []
	# locked to find those others submitted since this transaction started. A long list can scan the whole table, and lock it
	for batch in create_batch(delivery_notes, 100):
		sales_invoices += frappe.db.sql_list("""
			select distinct parent
			from `tabSales Invoice Item`
			where delivery_note in %s and ifnull(unbilled_stock_account, '') != '' and docstatus = 1
			lock in share mode
		""", [batch])

		# a return's own stock value need not change with the delivery's, e.g. a bundle's components
		delivery_returns += frappe.db.sql_list("""
			select distinct dn.name
			from `tabDelivery Note` dn
			inner join `tabDelivery Note Item` i on i.parent = dn.name
			where dn.return_against in %s and dn.is_return = 1 and dn.docstatus = 1
				and ifnull(i.unbilled_stock_account, '') != ''
			lock in share mode
		""", [batch])

	# the same one can be found in several batches
	sales_invoices = list(dict.fromkeys(sales_invoices))
	delivery_returns = list(dict.fromkeys(delivery_returns))

	return [("Sales Invoice", d) for d in sales_invoices] + [("Delivery Note", d) for d in delivery_returns
		if ("Delivery Note", d) not in stock_vouchers]


def update_gl_entries_for_stock_voucher(
	stock_vouchers,
	excluded_vouchers=None,
	verbose=False,
	adjustment_args=None,
	adjustments=None,
	revalued_receipts=None,
	stop_when_refused=False,
	refused_vouchers=None,
):
	"""Returns the vouchers it corrected. With a dict as `refused_vouchers`, those it can't correct are added to it with
	their error, or None in a closed period, instead of refusing all. With `stop_when_refused`, vouchers after the first
	refused one are only listed: all have to be in a closed or frozen period"""
	gle = get_voucherwise_gl_entries(stock_vouchers)
	if adjustments is None:
		adjustments = get_stock_accounting_adjustment_rows(stock_vouchers)

	if excluded_vouchers and isinstance(excluded_vouchers, tuple):
		excluded_vouchers = [excluded_vouchers]

	vouchers_in_closed_period = []
	frozen_vouchers = []
	adjustable_vouchers = []
	vouchers_to_adjust = []
	corrected_vouchers = set()
	for voucher_type, voucher_no in stock_vouchers:
		if excluded_vouchers and (voucher_type, voucher_no) in excluded_vouchers:
			continue

		if stop_when_refused and (vouchers_in_closed_period or frozen_vouchers):
			voucher = frappe.db.get_value(voucher_type, voucher_no, ["company", "posting_date"], as_dict=True)
			if voucher:
				voucher.update({"doctype": voucher_type, "name": voucher_no})
				closed_period = get_closed_accounting_period(voucher.company, voucher.posting_date, voucher_type)
				if closed_period:
					vouchers_in_closed_period.append((voucher, closed_period))
				else:
					frozen_vouchers.append(voucher)
			continue

		existing_gle = gle.get((voucher_type, voucher_no), [])
		# submitted by someone else since this transaction started: only a locking read finds it
		submitted_concurrently = frappe.db.get_value(voucher_type, voucher_no, "docstatus") != 1
		voucher_obj = frappe.get_doc(voucher_type, voucher_no, for_update=submitted_concurrently)

		# an item's vouchers can be in several companies
		if not cint(erpnext.is_perpetual_inventory_enabled(voucher_obj.company)):
			continue

		if can_transaction_adjust_voucher(voucher_obj, adjustment_args):
			adjustable_vouchers.append((voucher_type, voucher_no))

		voucher_adjustments = adjustments.get((voucher_type, voucher_no), [])
		closed_period = get_closed_accounting_period(voucher_obj.company, voucher_obj.posting_date, voucher_type)
		is_blocked = closed_period or is_frozen_for_stock_accounting(voucher_obj.company, voucher_obj.posting_date,
			adjustment_args)
		should_adjust = should_adjust_stock_accounting(voucher_obj, is_blocked, voucher_adjustments, adjustment_args)

		difference_rows = None
		try:
			total_gle = voucher_obj.get_gl_entries() or []
			if should_adjust:
				# also fails if they don't balance
				difference_rows = get_stock_accounting_difference_rows(voucher_obj, total_gle, existing_gle,
					voucher_adjustments)
		except JOB_ERRORS:
			raise
		except Exception as e:
			if refused_vouchers is None:
				raise
			log_unexpected_error(e)
			refused_vouchers[voucher_type, voucher_no] = e
			continue

		# even without a difference: adjustments just posted are read later
		if difference_rows is not None:
			vouchers_to_adjust.append(frappe._dict({
				"doc": voucher_obj,
				"expected_gle": total_gle,
				"existing_gle": existing_gle,
			}))
			continue

		expected_gle = get_gl_entries_for_stock_repost(voucher_obj, total_gle, voucher_adjustments)
		is_revalued_receipt = (voucher_type, voucher_no) in (revalued_receipts or [])
		# as they would be posted
		compared_gle = get_rounded_gl_entries(expected_gle) if is_revalued_receipt else expected_gle
		if not compared_gle and not existing_gle:
			continue
		# its invoice clears it in each dimension, but that alone shouldn't block a closed period
		if compared_gle and existing_gle and compare_existing_and_expected_gle(existing_gle, compared_gle,
				all_dimensions=is_revalued_receipt and not is_blocked, ignore_zero_balances=is_revalued_receipt):
			continue

		# a cent moved to balance an adjustment. Too lenient for receipts, which are compared rounded above
		if is_blocked and voucher_adjustments and not is_revalued_receipt:
			if get_stock_accounting_difference_rows(voucher_obj, total_gle, existing_gle, voucher_adjustments) == []:
				continue

		if closed_period:
			vouchers_in_closed_period.append((voucher_obj, closed_period))
		elif is_blocked:
			frozen_vouchers.append(voucher_obj)
		if is_blocked:
			continue

		# only look for other blocked vouchers: an error in this one would replace the list
		if (vouchers_in_closed_period or frozen_vouchers) and refused_vouchers is None:
			continue

		if expected_gle:
			if verbose:
				print("Reposting GLEs for {0} {1}".format(voucher_type, voucher_no))

			delete_voucher_gl_entries(voucher_type, voucher_no)
			voucher_obj.make_gl_entries(gl_entries=expected_gle, repost_future_gle=False, from_repost=True)
		else:
			if verbose:
				print("Deleting GLEs for {0} {1} because expected GLEs is empty".format(voucher_type, voucher_no))
			delete_voucher_gl_entries(voucher_type, voucher_no)

		corrected_vouchers.add((voucher_type, voucher_no))

	if refused_vouchers is not None:
		blocked_vouchers = [doc for doc, _closed_period in vouchers_in_closed_period] + frozen_vouchers
		refused_vouchers.update({(doc.doctype, doc.name): None for doc in blocked_vouchers})
	elif vouchers_in_closed_period or frozen_vouchers:
		throw_closed_vouchers(vouchers_in_closed_period, frozen_vouchers, adjustment_args)

	skipped_vouchers = [*(excluded_vouchers or []), *(refused_vouchers or {})]
	correct_vouchers = [d for d in stock_vouchers if d not in skipped_vouchers]
	delete_failed_stock_accounting_reposts(correct_vouchers)

	# last, as other Journal Entries wait for these locks
	if not adjustable_vouchers or not is_stock_accounting_adjustment_in_use():
		return corrected_vouchers

	wait_for_other_stock_accounting_adjustments()
	vouchers_being_adjusted = [(d.doc.doctype, d.doc.name) for d in vouchers_to_adjust]
	other_vouchers = [d for d in adjustable_vouchers if d not in vouchers_being_adjusted]
	concurrent_adjustments = get_concurrent_stock_accounting_adjustments(other_vouchers, adjustments)
	if concurrent_adjustments:
		corrected_vouchers.update(update_gl_entries_for_stock_voucher(
			list(concurrent_adjustments),
			excluded_vouchers=excluded_vouchers,
			verbose=verbose,
			adjustment_args=adjustment_args,
			adjustments=concurrent_adjustments,
			revalued_receipts=revalued_receipts,
			refused_vouchers=refused_vouchers,
		))

	if vouchers_to_adjust:
		corrected_vouchers.update(post_stock_accounting_adjustments(vouchers_to_adjust, adjustment_args))

	return corrected_vouchers


def can_transaction_adjust_voucher(doc, adjustment_args):
	if adjustment_args and (adjustment_args.is_manual or adjustment_args.all_stock_vouchers):
		return doc.is_stock_accounting_adjustable()

	return doc.can_adjust_stock_accounting_automatically()


def should_adjust_stock_accounting(doc, is_blocked, adjustments, adjustment_args):
	if not adjustment_args or not adjustment_args.posting_date or not can_transaction_adjust_voucher(doc, adjustment_args):
		return False
	if not can_post_stock_accounting_adjustment(doc.company, adjustment_args):
		return False
	if is_blocked:
		return is_stock_accounting_adjustment_allowed()

	# period opened again: undo it on the adjustment's date
	adjustment_source = (adjustment_args.source_type, adjustment_args.source)
	return adjustment_args.is_cancelled and any(
		(d.stock_adjustment_source_type, d.stock_adjustment_source) == adjustment_source for d in adjustments)


def throw_closed_vouchers(vouchers_in_closed_period, frozen_vouchers, adjustment_args=None):
	is_manual = adjustment_args and adjustment_args.is_manual
	messages = []
	if is_manual and adjustment_args.posting_date:
		messages.append(_("A Journal Entry can't post the difference of these vouchers on {0}.").format(
			formatdate(adjustment_args.posting_date)) + "<br><br>")

	if vouchers_in_closed_period:
		closed_periods = list(dict.fromkeys(closed_period for _doc, closed_period in vouchers_in_closed_period))
		if is_manual:
			msg = _("These vouchers are within the closed Accounting Period {0}:")
		else:
			msg = _("This transaction changes the stock cost of these vouchers, which are within the closed Accounting Period {0}:")
		messages.append(msg.format(frappe.bold(", ".join(closed_periods)))
			+ get_voucher_list_html([doc for doc, _closed_period in vouchers_in_closed_period]))

	if frozen_vouchers:
		if is_manual:
			msg = _("Accounts of {0} are frozen up to {1}, which includes these vouchers:")
		else:
			msg = _("This transaction changes the stock cost of these vouchers, but accounts of {0} are frozen up to {1}:")
		for company in dict.fromkeys(doc.company for doc in frozen_vouchers):
			frozen_till_date = get_accounts_frozen_till_date(company)
			messages.append(msg.format(frappe.bold(company), frappe.bold(formatdate(frozen_till_date)))
				+ get_voucher_list_html([doc for doc in frozen_vouchers if doc.company == company]))

	# a Journal Entry could post the difference on another date
	if (
		adjustment_args and adjustment_args.posting_date and not is_manual and not adjustment_args.is_cancelled
		and is_stock_accounting_adjustment_allowed()
		and not all(can_post_stock_accounting_adjustment(d.company, adjustment_args)
			for d in [doc for doc, _closed_period in vouchers_in_closed_period] + frozen_vouchers)
	):
		messages.append(_("Their difference can be posted as a Journal Entry if the Posting Date is changed from {0} to an open date.").format(
			frappe.bold(formatdate(adjustment_args.posting_date))))

	if is_manual and not adjustment_args.posting_date and is_stock_accounting_adjustment_allowed():
		messages.append(_("Use {0} to post their difference as a Journal Entry on an open date.").format(
			frappe.bold(_("Repost and Adjust"))))

	exc = ClosedAccountingPeriod if vouchers_in_closed_period else AccountsFrozen
	frappe.throw("".join(messages), exc)


def get_voucher_list_html(vouchers):
	voucher_list = "".join(
		"<li>{0} ({1})</li>".format(frappe.get_desk_link(doc.doctype, doc.name), formatdate(doc.posting_date))
		for doc in vouchers
	)
	return f"<ul>{voucher_list}</ul>"


def compare_existing_and_expected_gle(existing_gle, expected_gle, all_dimensions=False, ignore_zero_balances=False):
	key_fields = ["account", "cost_center", "party_type", "party"]
	if all_dimensions:
		key_fields += [d for d in get_all_dimension_fields() if d not in key_fields]

	precision = frappe.get_precision("GL Entry", "debit")

	existing_gle_map = {}
	expected_gle_map = {}

	for entry in existing_gle:
		key = tuple(cstr(entry.get(k)) for k in key_fields)
		existing_gle_map.setdefault(key, 0)
		existing_gle_map[key] += flt(entry.debit) - flt(entry.credit)

	for entry in expected_gle:
		key = tuple(cstr(entry.get(k)) for k in key_fields)
		expected_gle_map.setdefault(key, 0)
		expected_gle_map[key] += flt(entry.debit) - flt(entry.credit)

	for k, v in existing_gle_map.items():
		existing_gle_map[k] = flt(v, precision)
	for k, v in expected_gle_map.items():
		expected_gle_map[k] = flt(v, precision)

	if ignore_zero_balances:
		existing_gle_map = {k: v for k, v in existing_gle_map.items() if v}
		expected_gle_map = {k: v for k, v in expected_gle_map.items() if v}

	return existing_gle_map == expected_gle_map


def get_future_stock_vouchers(posting_date, posting_time, for_warehouses=None, for_items=None, item_warehouse_list=None):
	future_stock_vouchers = []

	condition = ""
	if for_items:
		condition += " and item_code in %(item_codes)s"

	if for_warehouses:
		condition += " and warehouse in %(warehouses)s"

	if item_warehouse_list:
		condition += " and (item_code, warehouse) in %(item_warehouse_list)s"

	sle_vouchers = frappe.db.sql("""
		select distinct sle.voucher_type, sle.voucher_no
		from `tabStock Ledger Entry` sle
		where (sle.posting_date, sle.posting_time) >= (%(posting_date)s, %(posting_time)s)
		{condition}
		order by sle.posting_date, sle.posting_time, sle.creation
		for update
	""".format(condition=condition), {
		"posting_date": posting_date,
		"posting_time": posting_time,
		"item_codes": for_items,
		"warehouses": for_warehouses,
		"item_warehouse_list": item_warehouse_list,
	}, as_dict=True)

	for d in sle_vouchers:
		future_stock_vouchers.append((d.voucher_type, d.voucher_no))

	return future_stock_vouchers


def get_voucherwise_gl_entries(stock_vouchers):
	voucherwise_gl = {}
	if stock_vouchers:
		gl_entries = frappe.db.sql("""
			select * from `tabGL Entry`
			where (voucher_type, voucher_no) in %s
			for update
		""", [stock_vouchers], as_dict=1)

		for d in gl_entries:
			voucherwise_gl.setdefault((d.voucher_type, d.voucher_no), []).append(d)

	return voucherwise_gl


@frappe.whitelist()
def update_item_qty_from_availability(items: str | list, transaction_type: str | None = None):
	if isinstance(items, str):
		items = json.loads(items)

	allow_expired = is_expired_stock_allowed(transaction_type)

	# Rows delivering a package keep their qty, the others share loose stock
	out = {}
	loose_qty_map = {}
	for d in items:
		d = frappe._dict(d)
		if not d.item_code or not d.warehouse:
			continue

		bin_qty = get_cached_bin_qty(d.item_code, d.warehouse) or frappe._dict()
		key = (d.item_code, d.warehouse)
		if key not in loose_qty_map:
			expired_qty = 0 if allow_expired else flt(bin_qty.expired_qty)
			loose_qty_map[key] = max(flt(bin_qty.actual_qty) - flt(bin_qty.packed_qty) - expired_qty, 0)

		row = out.setdefault(d.name, frappe._dict())
		row.actual_qty = flt(bin_qty.actual_qty)

		if d.packing_slip:
			continue

		remaining_qty = loose_qty_map[key]
		if flt(d.stock_qty) > remaining_qty:
			row.qty = flt(remaining_qty / (flt(d.conversion_factor) or 1),
				get_field_precision(frappe.get_meta("Delivery Note Item").get_field("qty")))
			loose_qty_map[key] = 0
		else:
			loose_qty_map[key] -= flt(d.stock_qty)

	return out
