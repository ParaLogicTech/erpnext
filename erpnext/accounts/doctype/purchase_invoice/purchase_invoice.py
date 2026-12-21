# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt
# -*- coding: utf-8 -*-

import datetime

import frappe
import frappe.defaults
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.utils import cint, cstr, flt, get_link_to_form, getdate, nowdate

import erpnext
from erpnext.accounts.deferred_revenue import validate_service_stop_date
from erpnext.accounts.doctype.sales_invoice.sales_invoice import (
	unlink_inter_company_doc,
	update_linked_doc,
	validate_inter_company_party,
)
from erpnext.accounts.general_ledger import (
	delete_gl_entries,
	delete_voucher_gl_entries,
	get_round_off_account_and_cost_center,
	make_gl_entries,
	merge_similar_entries,
)
from erpnext.accounts.party import get_due_date
from erpnext.accounts.utils import get_account_currency, get_fiscal_year
from erpnext.assets.doctype.asset.asset import get_asset_account, is_cwip_accounting_enabled
from erpnext.assets.doctype.asset_category.asset_category import get_asset_category_account
from erpnext.buying.utils import check_on_hold_or_closed_status
from erpnext.controllers.buying_controller import BuyingController
from erpnext.controllers.stock_controller import update_gl_entries_for_reposted_stock_vouchers
from erpnext.stock import get_warehouse_account_map
from erpnext.stock.doctype.serial_no.serial_no import (
	reserve_serial_nos_for_sales_orders,
	update_serial_nos_after_submit,
)

form_grid_templates = {
	"items": "templates/form_grid/item_grid.html",
}


class ConfirmRevaluePurchaseReceipt(frappe.ValidationError):
	pass


class PurchaseInvoice(BuyingController):
	allow_advances_unlink = True

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def validate(self):
		if not self.is_opening:
			self.is_opening = "No"

		self.validate_posting_time()
		super().validate()

		if not self.is_return:
			self.validate_order_required()
			self.validate_supplier_invoice()

		self.validate_update_stock_mandatory()
		self.validate_cwip_asset_items()

		# validate cash purchase
		self.validate_total_advance_amount()
		self.calculate_paid_amount()
		if self.is_paid:
			self.validate_cash()

		# validate service stop date to lie in between start and end date
		self.validate_deferred_start_and_end_date()
		validate_service_stop_date(self)

		self.validate_release_date()
		self.check_conversion_rate()
		self.validate_credit_to_acc()

		if not self.is_paid:
			self.check_advance_payment_against_order()

		self.validate_zero_amount()
		self.check_on_hold_or_closed_status()
		self.validate_with_previous_doc()
		self.set_expense_account()
		self.validate_expense_account()
		self.validate_employee_reimburse_account()
		self.set_against_expense_account()
		self.validate_write_off_account()
		self.validate_purchase_receipt_if_update_stock()
		self.validate_purchase_receipt_in_same_fy()
		self.set_revalue_purchase_receipt()
		validate_inter_company_party(self.doctype, self.supplier, self.company, self.inter_company_reference)

		self.sort_items()

		self.set_returned_status()
		self.set_status()
		self.set_title()

	def before_save(self):
		if not self.on_hold:
			self.release_date = None

	def on_submit(self):

		if self.update_stock and not self.is_return:
			self.auto_create_batches("warehouse")

		super().on_submit()

		self.validate_previous_docstatus()
		self.update_previous_doc_status()

		frappe.get_doc("Authorization Control").validate_approving_authority(self.doctype,
			self.company, self.base_grand_total)

		if not self.get("is_return"):
			self.update_last_purchase_rate()

		# Updating stock ledger should always be called after updating prevdoc status,
		# because updating ordered qty in bin depends upon updated ordered qty in PO
		if self.update_stock == 1:
			self.update_stock_ledger()
			update_serial_nos_after_submit(self, "items")
			reserve_serial_nos_for_sales_orders(self)

		self.update_receipts_valuation()

		# this sequence because outstanding may get -negative
		self.make_gl_entries()
		if not self.is_return:
			self.reconcile_advance_payments()
		self.set_outstanding_amount(update=True)
		self.set_status(update=True)

		self.validate_zero_outstanding()

		self.update_project_purchase_status(procurement_status=False)
		update_linked_doc(self.doctype, self.name, self.inter_company_reference)

		self.make_employee_advances()

	def on_cancel(self):
		super().on_cancel()
		self.cancel_employee_advances()
		self.unlink_payments_on_invoice_cancel()
		self.update_status_on_cancel()
		self.update_previous_doc_status()

		if not self.get("is_return"):
			self.update_last_purchase_rate()

		# Updating stock ledger should always be called after updating prevdoc status,
		# because updating ordered qty in bin depends upon updated ordered qty in PO
		if self.update_stock == 1:
			self.update_stock_ledger()
			reserve_serial_nos_for_sales_orders(self)
			self.unlink_auto_created_batches()

		self.update_receipts_valuation()

		self.make_gl_entries_on_cancel()
		self.set_outstanding_amount(update=True)

		self.update_project_purchase_status(procurement_status=False)

		unlink_inter_company_doc(self.doctype, self.name, self.inter_company_reference)

	def on_gl_against_voucher(self, account, party_type, party, on_cancel):
		if not party_type or not party:
			return

		self.set_outstanding_amount(update=True)
		self.set_status(update=True)
		self.notify_update()

	def get_reference_details_for_payment(self, party_type, party, account, payment_type):
		if self.party_account_currency == self.company_currency:
			total_amount = flt(self.get("base_rounded_total") or self.get("base_grand_total"))
			exchange_rate = 1
		else:
			total_amount = flt(self.get("rounded_total") or self.get("grand_total"))
			exchange_rate = flt(self.get("conversion_rate"))

		return {
			"total_amount": total_amount,
			"outstanding_amount": flt(self.outstanding_amount),
			"exchange_rate": exchange_rate,
			"posting_date": self.posting_date,
			"due_date": self.due_date,
			"bill_no": self.bill_no,
		}

	def get_orders_for_advance_entries(self):
		orders = set([("Purchase Order", d.get("purchase_order")) for d in self.get("items") if d.get("purchase_order")])
		return list(orders)

	def before_calculate_taxes_and_totals(self):
		super().before_calculate_taxes_and_totals()

		if cint(self.allocate_advances_automatically) and not self.is_paid:
			self.set_advances()

		self.clear_unallocated_advances()

	def set_title(self):
		if self.letter_of_credit:
			self.title = "{0}/{1}".format(self.letter_of_credit, self.supplier_name)
		else:
			self.title = self.supplier_name or self.supplier

	def update_previous_doc_status(self):
		purchase_orders = set()
		purchase_order_row_names_without_prec = set()
		purchase_receipts = set()
		purchase_receipt_row_names = set()
		material_requests = set()
		work_orders = set()
		for d in self.items:
			if d.purchase_order:
				purchase_orders.add(d.purchase_order)
			if d.purchase_order_item and not d.purchase_receipt:
				purchase_order_row_names_without_prec.add(d.purchase_order_item)
			if d.purchase_receipt:
				purchase_receipts.add(d.purchase_receipt)
			if d.purchase_receipt_item:
				purchase_receipt_row_names.add(d.purchase_receipt_item)
			if d.material_request and not d.is_stock_item:
				material_requests.add(d.material_request)
			if d.work_order:
				work_orders.add(d.work_order)

		# Update Returned Against Purchase Invoice
		if self.is_return and self.return_against:
			doc = frappe.get_doc("Purchase Invoice", self.return_against)
			doc.set_returned_status(update=True)
			if self.update_stock:
				doc.validate_returned_qty(from_doctype=self.doctype)
			doc.notify_update()

		# Update Purchase Receipts
		for name in purchase_receipts:
			doc = frappe.get_doc("Purchase Receipt", name)
			doc.set_billing_status(update=True)

			doc.validate_billed_qty(from_doctype=self.doctype, row_names=purchase_receipt_row_names)

			doc.set_status(update=True)
			doc.notify_update()

		# Update Purchase Orders
		for name in purchase_orders:
			doc = frappe.get_doc("Purchase Order", name)
			doc.set_receipt_status(update=True)
			doc.set_billing_status(update=True)

			doc.validate_billed_qty(from_doctype=self.doctype, row_names=purchase_order_row_names_without_prec)
			if self.update_stock:
				doc.validate_received_qty(from_doctype=self.doctype, row_names=purchase_order_row_names_without_prec)

			doc.set_status(update=True)
			doc.notify_update()

		# Update Material Requests
		for name in material_requests:
			doc = frappe.get_doc("Material Request", name)
			doc.set_completion_status(update=True)
			doc.set_status(update=True)
			doc.notify_update()

		# Update Work Orders
		if self.update_stock:
			for name in work_orders:
				doc = frappe.get_doc("Work Order", name)
				doc.run_method("update_status", from_doctype=self.doctype)
				doc.notify_update()

	def set_returned_status(self, update=False, update_modified=True):
		data = self.get_returned_status_data()

		# update values in rows
		for d in self.items:
			d.returned_qty = flt(data.returned_qty_map.get(d.name), d.precision("returned_qty"))

			if update:
				d.db_set({
					"returned_qty": d.returned_qty,
				}, update_modified=update_modified)

	def get_returned_status_data(self):
		out = frappe._dict()
		out.returned_qty_map = {}

		row_names = [d.name for d in self.items]
		if self.docstatus == 1 and row_names:
			# returns can be in another UOM, so convert their stock qty to the UOM of the returned row
			returned_with_purchase_invoice = frappe.db.sql("""
				select i.purchase_invoice_item, -1 * sum(i.stock_qty / o.conversion_factor) as qty
				from `tabPurchase Invoice Item` i
				inner join `tabPurchase Invoice` p on p.name = i.parent
				inner join `tabPurchase Invoice Item` o on o.name = i.purchase_invoice_item
				where p.docstatus = 1 and p.is_return = 1 and (p.update_stock = 1 or p.reopen_order = 1)
					and i.purchase_invoice_item in %s
				group by i.purchase_invoice_item
			""", [row_names], as_dict=1)

			for d in returned_with_purchase_invoice:
				out.returned_qty_map[d.purchase_invoice_item] = d.qty

		return out

	def validate_returned_qty(self, from_doctype=None, row_names=None):
		self.validate_completed_qty("returned_qty", "qty", self.items,
			allowance_type=None, from_doctype=from_doctype, row_names=row_names)

	def validate_previous_docstatus(self):
		for d in self.get("items"):
			if d.purchase_order and frappe.db.get_value("Purchase Order", d.purchase_order, "docstatus", cache=1) != 1:
				frappe.throw(_("Row #{0}: Purchase Order {1} is not submitted").format(d.idx, d.purchase_order))

			if d.purchase_receipt and frappe.db.get_value("Purchase Receipt", d.purchase_receipt, "docstatus", cache=1) != 1:
				frappe.throw(_("Row #{0}: Purchase Receipt {1} is not submitted").format(d.idx, d.purchase_receipt))

		if self.return_against and frappe.db.get_value("Purchase Invoice", self.return_against, "docstatus", cache=1) != 1:
			frappe.throw(_("Return Against Purchase Invoice {0} is not submitted").format(self.return_against))

	def validate_with_previous_doc(self):
		super().validate_with_previous_doc({
			"Purchase Order": {
				"ref_dn_field": "purchase_order",
				"compare_fields": [["supplier", "="], ["company", "="], ["currency", "="]],
			},
			"Purchase Order Item": {
				"ref_dn_field": "purchase_order_item",
				"compare_fields": [["project", "="], ["item_code", "="], ["uom", "="]],
				"is_child_table": True,
				"allow_duplicate_prev_row_id": True,
			},
			"Purchase Receipt": {
				"ref_dn_field": "purchase_receipt",
				"compare_fields": [["supplier", "="], ["company", "="], ["currency", "="]],
			},
			"Purchase Receipt Item": {
				"ref_dn_field": "purchase_receipt_item",
				"compare_fields": [["project", "="], ["item_code", "="], ["uom", "="], ["batch_no", "="], ["vehicle", "="], ["warehouse", "="]],
				"is_child_table": True,
			},
		})

		self.validate_work_orders()

		if cint(frappe.get_cached_value("Buying Settings", None, "maintain_same_rate")) and not self.is_return:
			self.validate_rate_with_reference_doc([
				["Purchase Order", "purchase_order", "purchase_order_item"],
				["Purchase Receipt", "purchase_receipt", "purchase_receipt_item"],
			])

	def validate_return_against(self, against_doc):
		return_against_label = self.meta.get_label("return_against")

		return_party_type, return_party, _return_party_name = self.get_billing_party()
		against_party_type, against_party, _return_party_name = against_doc.get_billing_party()
		if (return_party_type, return_party) != (against_party_type, against_party):
			frappe.throw(_("Billing {0} must be same as {1} {2} ({3})").format(
				against_party_type, return_against_label, against_doc.name, frappe.bold(against_party),
			))

		if self.credit_to != against_doc.credit_to:
			frappe.throw(_("Credit To Account must be same as {0} {1} ({2}").format(
				return_against_label, against_doc.name, frappe.bold(against_doc.credit_to),
			))

	def set_revalue_purchase_receipt(self):
		self.revalue_purchase_receipt = 0
		if self.is_return and self.update_stock:
			return

		# if there is already another Purchase Invoice that revalues Purchase Receipt, this one will have to revalue as well
		# because 2nd PINV will change the average valuation of the receipt
		purchase_receipts = list(set([d.purchase_receipt for d in self.items if d.get("purchase_receipt")]))
		if purchase_receipts:
			pinv_with_revalue_prec = frappe.db.sql("""
				select i.name
				from `tabPurchase Invoice Item` i
				inner join `tabPurchase Invoice` pinv on pinv.name = i.parent
				where pinv.docstatus = 1
					and pinv.revalue_purchase_receipt = 1
					and i.purchase_receipt in %s
					and pinv.name != %s
				limit 1
			""", [purchase_receipts, self.name], as_dict=1)

			if pinv_with_revalue_prec:
				self.revalue_purchase_receipt = 1
				return

		# if there is any difference in rate or valuation tax then revalue
		prec_items = list(set([d.purchase_receipt_item for d in self.items if d.get("purchase_receipt_item")]))
		prec_item_map = {}
		if prec_items:
			purchase_receipt_item_data = frappe.db.sql("""
				select name, base_net_rate, item_tax_amount, qty, billed_qty
				from `tabPurchase Receipt Item`
				where name in %s
			""", [prec_items], as_dict=1)
			for d in purchase_receipt_item_data:
				prec_item_map[d.name] = d

		for item in self.items:
			if not item.purchase_receipt_item:
				continue

			pr_item = prec_item_map.get(item.purchase_receipt_item)
			if not pr_item:
				continue

			# if rate is different
			if abs(item.base_net_rate - pr_item.base_net_rate) >= 1.0 / 10**self.precision("base_net_rate", "items"):
				self.revalue_purchase_receipt = 1
				return

			# if item tax amount is different
			if abs(item.item_tax_amount - pr_item.item_tax_amount) >= 1.0 / 10**self.precision("item_tax_amount", "items"):
				self.revalue_purchase_receipt = 1
				return

			# if overbilling a prec
			billed_qty = flt(pr_item.billed_qty) + flt(item.qty)
			if flt(billed_qty, 6) > flt(pr_item.qty, 6):
				self.revalue_purchase_receipt = 1
				return

			# if debit note against prec
			if not self.update_stock and self.is_return:
				self.revalue_purchase_receipt = 1
				return

	def update_receipts_valuation(self):
		receipt_documents = set([("Purchase Receipt", item.purchase_receipt) for item in self.items if item.purchase_receipt])

		if self.is_return and self.return_against and not self.update_stock:
			if frappe.db.get_value("Purchase Invoice", self.return_against, "update_stock"):
				receipt_documents.add(("Purchase Invoice", self.return_against))

		docs = []
		for dt, dn in receipt_documents:
			doc = frappe.get_doc(dt, dn)
			docs.append(doc)

			# set billed item tax amount and billed net amount in pr item
			if doc.doctype == "Purchase Receipt":
				doc.set_billed_valuation_amounts()
			elif doc.doctype == "Purchase Invoice":
				doc.set_debit_note_amount()

			previous_valuation_rates = {d.name: d.valuation_rate for d in doc.get("items")}
			doc.update_valuation_rate("items")
			doc.update_purchase_amount_of_assets(previous_valuation_rates)
			for item in doc.get("items"):
				item.db_update()

		if not self.revalue_purchase_receipt:
			return

		# repost stock valuation
		excluded_vouchers = [(self.doctype, self.name)]
		for doc in docs:
			# update stock & gl entries for cancelled state of PR
			doc.docstatus = 2
			doc.update_stock_ledger(allow_negative_stock=True, via_landed_cost_voucher=True)
			delete_voucher_gl_entries(doc.doctype, doc.name)

			# update stock & gl entries for submit state of PR
			doc.docstatus = 1
			doc.update_stock_ledger(allow_negative_stock=True, via_landed_cost_voucher=True)
			doc.make_gl_entries(repost_future_gle=False, from_repost=True)

			excluded_vouchers.append((doc.doctype, doc.name))

		if docs:
			update_gl_entries_for_reposted_stock_vouchers(excluded_vouchers)

	def set_debit_note_amount(self):
		for d in self.items:
			debit_note_amount = frappe.db.sql("""
				select -sum(item.base_net_amount)
				from `tabPurchase Invoice Item` item, `tabPurchase Invoice` inv
				where inv.name=item.parent and item.purchase_invoice_item=%s and item.docstatus=1
					and inv.update_stock = 0 and inv.is_return = 1 and inv.return_against = %s
			""", [d.name, self.name])

			d.debit_note_amount = flt(debit_note_amount[0][0]) if debit_note_amount else 0

	def set_outstanding_amount(self, update=False, update_modified=True):
		from erpnext.accounts.utils import get_balance_on_voucher

		party_type, party, _party_name = self.get_billing_party()

		self.outstanding_amount = get_balance_on_voucher(self.doctype, self.name, party_type, party, self.credit_to)
		if update:
			self.db_set("outstanding_amount", self.outstanding_amount, update_modified=update_modified)

	def set_status(self, update=False, status=None, update_modified=True):
		if self.is_new():
			if self.get("amended_from"):
				self.status = "Draft"
			return

		previous_status = self.status
		precision = self.precision("outstanding_amount")
		outstanding_amount = flt(self.outstanding_amount, precision)
		due_date = getdate(self.due_date)
		today = getdate()

		if not status:
			# Cancelled
			if self.docstatus == 2:
				self.status = "Cancelled"

			# Submitted
			elif self.docstatus == 1:
				# Positive Outstanding
				if outstanding_amount > 0:
					if due_date < today:
						self.status = "Overdue"
					else:
						self.status = "Unpaid"

				# Negative Outstanding
				elif outstanding_amount < 0:
					self.status = "Debit Note Issued"

				# Zero Outstanding
				else:
					if self.is_return:
						self.status = "Return"
					elif frappe.db.get_value("Purchase Invoice", {"is_return": 1, "return_against": self.name, "docstatus": 1}):
						self.status = "Debit Note Issued"
					else:
						self.status = "Paid"

			# Draft
			else:
				self.status = "Draft"

		self.add_status_comment(previous_status)

		if update:
			self.db_set("status", self.status, update_modified=update_modified)

	def invoice_is_blocked(self):
		return self.on_hold and (not self.release_date or self.release_date > getdate(nowdate()))

	def validate_release_date(self):
		if self.release_date and getdate(nowdate()) >= getdate(self.release_date):
			frappe.throw(_("Release date must be in the future"))

	def calculate_paid_amount(self):
		if hasattr(self, "is_pos") or hasattr(self, "is_paid"):
			is_paid = self.get("is_pos") or self.get("is_paid")

			if is_paid:
				if not self.cash_bank_account:
					# show message that the amount is not paid
					frappe.throw(_("Note: Payment Entry will not be created since 'Cash or Bank Account' was not specified"))

				if cint(self.is_return) and self.grand_total > self.paid_amount:
					self.paid_amount = flt(flt(self.grand_total), self.precision("paid_amount"))
				elif not flt(self.paid_amount) and flt(self.outstanding_amount) > 0:
					self.paid_amount = flt(flt(self.outstanding_amount), self.precision("paid_amount"))

				self.base_paid_amount = flt(self.paid_amount * self.conversion_rate, self.precision("base_paid_amount"))
			else:
				self.paid_amount = 0
				self.base_paid_amount = 0

	def validate_cash(self):
		if not self.cash_bank_account and flt(self.paid_amount):
			frappe.throw(_("Cash or Bank Account is mandatory for making payment entry"))

		if (flt(self.paid_amount) + flt(self.write_off_amount)
			- flt(self.get("rounded_total") or self.grand_total)
			> 1 / (10**(self.precision("base_grand_total") + 1))):

			frappe.throw(_("""Paid amount + Write Off Amount can not be greater than Grand Total"""))

	def set_missing_values(self, for_validate=False):
		if not self.due_date:
			self.due_date = get_due_date(
				self.posting_date, bill_date=self.bill_date, delivery_date=self.get("schedule_date"),
				party_type="Supplier", party=self.supplier,
				payment_terms_template=self.payment_terms_template,
				company=self.company,
			)

		super().set_missing_values(for_validate)
		self.set_expense_account()

	def check_conversion_rate(self):
		default_currency = erpnext.get_company_currency(self.company)
		if not default_currency:
			frappe.throw(_("Please enter default currency in Company Master"))
		if (self.currency == default_currency and flt(self.conversion_rate) != 1.00) or not self.conversion_rate or (self.currency != default_currency and flt(self.conversion_rate) == 1.00):
			frappe.throw(_("Conversion rate cannot be 0 or 1"))

	def validate_credit_to_acc(self):
		account = frappe.db.get_value("Account", self.credit_to,
			["account_type", "report_type", "account_currency"], as_dict=True)

		if account.report_type != "Balance Sheet":
			frappe.throw(_("Please ensure {} account is a Balance Sheet account. \
					You can change the parent account to a Balance Sheet account or select a different account.")
				.format(frappe.bold("Credit To")), title=_("Invalid Account"))

		if (self.supplier or self.letter_of_credit) and account.account_type != "Payable":
			frappe.throw(_("Credit To account must be a Payable account"))

		self.party_account_currency = account.account_currency

	def check_on_hold_or_closed_status(self):
		for d in self.get("items"):
			if d.purchase_order and not d.purchase_receipt:
				check_on_hold_or_closed_status("Purchase Order", d.purchase_order, is_return=self.get("is_return"))

	def validate_warehouse(self):
		if self.update_stock:
			self.validate_warehouse_mandatory()

		super().validate_warehouse()

	def validate_purchase_receipt_in_same_fy(self):
		if not frappe.get_cached_value("Accounts Settings", None, "purchase_invoice_receipt_same_fy"):
			return

		pinv_fy = get_fiscal_year(self.posting_date, company=self.company, as_dict=True)

		purchase_receipt_list = [d.purchase_receipt for d in self.items if d.purchase_receipt]
		purchase_receipt_list = list(set(purchase_receipt_list))
		for purchase_receipt in purchase_receipt_list:
			purchase_receipt_date = frappe.db.get_value("Purchase Receipt", purchase_receipt, "posting_date")
			prec_fy = get_fiscal_year(purchase_receipt_date, company=self.company, as_dict=True)

			if prec_fy != pinv_fy:
				frappe.throw(_("Purchase Invoice against {0} must be in the Fiscal Year of Purchase Invoice date {1}")
				.format(frappe.get_desk_link("Purchase Receipt", purchase_receipt), frappe.bold(pinv_fy.name)))

	def validate_item_code(self):
		for d in self.get("items"):
			if not d.item_code:
				frappe.msgprint(_("Item Code required at Row No {0}").format(d.idx), raise_exception=True)

	def set_expense_account(self):
		auto_accounting_for_stock = erpnext.is_perpetual_inventory_enabled(self.company)

		if auto_accounting_for_stock:
			stock_not_billed_account = self.get_company_default("stock_received_but_not_billed")
			stock_items = self.get_stock_items()

		asset_items = [d.is_fixed_asset for d in self.items if d.is_fixed_asset]
		if len(asset_items) > 0:
			asset_received_but_not_billed = self.get_company_default("asset_received_but_not_billed")

		if self.update_stock:
			self.validate_item_code()
			self.validate_warehouse()
			if auto_accounting_for_stock:
				warehouse_account = get_warehouse_account_map(self.company)

		for item in self.get("items"):
			# in case of auto inventory accounting,
			# expense account is always "Stock Received But Not Billed" for a stock item
			# except epening entry, drop-ship entry and fixed asset items
			if item.item_code:
				asset_category = frappe.get_cached_value("Item", item.item_code, "asset_category")
				asset_category_form_link = get_link_to_form("Asset Category", item.asset_category)

			if (
				auto_accounting_for_stock
				and item.item_code in stock_items
				and self.is_opening == "No"
				and not item.is_fixed_asset
				and (not item.purchase_order_item or not frappe.db.get_value("Purchase Order Item", item.purchase_order_item, "delivered_by_supplier", cache=1))
			):
				if self.update_stock:
					item.expense_account = warehouse_account[item.warehouse]["account"]
				else:
					item.expense_account = stock_not_billed_account

			elif item.is_fixed_asset and not is_cwip_accounting_enabled(asset_category):
				asset_category_fixed_account = get_asset_category_account(
					"fixed_asset_account",
					item=item.item_code,
					company=self.company,
				)
				if not asset_category_fixed_account:
					frappe.throw(
						_("Please set Fixed Asset Account in {} against {}.").format(
							asset_category_form_link, self.company,
						),
						title=_("Missing Account"),
					)
				item.expense_account = asset_category_fixed_account

			elif item.is_fixed_asset and item.purchase_receipt_item:
				item.expense_account = asset_received_but_not_billed

			elif item.is_fixed_asset and is_cwip_accounting_enabled(asset_category):
				asset_category_cwip_account = get_asset_category_account(
					"capital_work_in_progress_account",
					item=item.item_code,
					company=self.company,
				)
				if not asset_category_cwip_account:
					frappe.throw(
						_("Please set CWIP Account in {} against {}.").format(
							asset_category_form_link, self.company,
						),
						title=_("Missing Account"),
					)
				item.expense_account = asset_category_cwip_account

	def validate_employee_reimburse_account(self):
		for item in self.get("items"):
			if not item.get("enable_employee_reimburse") or not item.get("employee_reimburse_account"):
				continue

			account_type = frappe.db.get_value("Account", item.employee_reimburse_account, "account_type")
			if account_type not in ("Receivable", "Payable"):
				frappe.throw(_("Row #{0}: Employee Reimburse Account {1} must be of type Receivable or Payable").format(
					item.idx, frappe.bold(item.employee_reimburse_account),
				))

	def get_employee_reimburse_items(self):
		if self.get("is_return"):
			return []

		return [d for d in self.get("items") if d.get("enable_employee_reimburse")]

	def validate_employee_reimbursement(self):
		reimburse_items = self.get_employee_reimburse_items()
		if not reimburse_items:
			return

		if not cint(frappe.db.get_single_value("HR Settings", "enable_employee_reimbursement")):
			frappe.throw(_("Employee Reimbursement is not enabled in {0}").format(
				get_link_to_form("HR Settings", "HR Settings")))

		for item in reimburse_items:
			if not item.employee:
				frappe.throw(_("Row #{0}: Employee is mandatory for Employee Reimburse").format(item.idx))

			if not item.employee_reimburse_account:
				frappe.throw(_("Row #{0}: Employee Reimburse Account is mandatory for Employee Reimburse").format(
					item.idx))

			employee = frappe.db.get_value("Employee", item.employee, ["status", "company"], as_dict=1)
			if not employee:
				frappe.throw(_("Row #{0}: Employee {1} does not exist").format(item.idx, frappe.bold(item.employee)))

			if employee.status != "Active":
				frappe.throw(_("Row #{0}: Employee {1} is not Active").format(item.idx, frappe.bold(item.employee)))

			if employee.company and employee.company != self.company:
				frappe.throw(_("Row #{0}: Employee {1} does not belong to Company {2}").format(
					item.idx, frappe.bold(item.employee), frappe.bold(self.company)))

			if flt(item.base_tax_inclusive_amount) <= 0:
				frappe.throw(_("Row #{0}: Amount must be greater than zero for Employee Reimburse").format(item.idx))

	def make_employee_advances(self):

		from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions

		reimburse_items = self.get_employee_reimburse_items()
		if not reimburse_items:
			return

		advance_meta = frappe.get_meta("Employee Advance")
		dimension_fields = ["cost_center", "project"] + get_accounting_dimensions()

		for item in reimburse_items:
			advance = frappe.new_doc("Employee Advance")
			advance.update({
				"employee": item.employee,
				"company": self.company,
				"posting_date": self.posting_date,
				"branch": self.branch,
				"advance_amount": flt(item.base_net_amount, advance_meta.get_field("advance_amount").precision),
				"advance_account": item.employee_reimburse_account,
				"purpose": _("Reimbursement against Purchase Invoice {0} Row #{1}: {2}").format(
					self.name, item.idx, item.item_name or item.item_code),
				"purchase_invoice": self.name,
				"purchase_invoice_item_detail": item.name,
			})

			# Dimensions from the item row, falling back to the invoice
			for fieldname in dimension_fields:
				if advance_meta.has_field(fieldname):
					value = item.get(fieldname) or self.get(fieldname)
					if value:
						advance.set(fieldname, value)

			advance.flags.ignore_permissions = True
			advance.insert()
			advance.submit()

			self.make_employee_reimburse_journal_entry(item, advance, dimension_fields)

		frappe.msgprint(_("{0} Employee Advance(s) created").format(len(reimburse_items)), alert=True)

	def make_employee_reimburse_journal_entry(self, item, advance, dimension_fields):
		row_meta = frappe.get_meta("Journal Entry Account")
		dimensions = {
			fieldname: advance.get(fieldname)
			for fieldname in dimension_fields
			if advance.get(fieldname) and row_meta.has_field(fieldname)
		}

		je = frappe.new_doc("Journal Entry")
		je.update({
			"voucher_type": "Journal Entry",
			"company": self.company,
			"posting_date": self.posting_date,
			"cost_center": advance.cost_center,
			"project": advance.project,
			"branch": advance.branch,
			"is_system_generated": 1,
			"user_remark": _("Employee Reimbursement against Purchase Invoice {0} Row #{1}: {2}").format(
				self.name,
				item.idx,
				item.item_name or item.item_code,
			),
		})

		je.append("accounts", dict(dimensions, **{
			"account": advance.advance_account,
			"party_type": "Employee",
			"party": advance.employee,
			"reference_type": "Employee Advance",
			"reference_name": advance.name,
			"debit_in_account_currency": advance.advance_amount,
		}))

		je.append("accounts", dict(dimensions, **{
			"account": item.expense_account,
			"credit_in_account_currency": advance.advance_amount,
		}))

		je.flags.ignore_permissions = True
		je.insert()
		je.submit()

	def cancel_employee_advances(self):
		advance_names = frappe.get_list("Employee Advance",
			filters={"purchase_invoice": self.name, "docstatus": 1},
			pluck="name",
		)

		# Reimbursement Journal Entries first, so the advances no longer show them as paid
		for je_name in get_employee_reimburse_journal_entries(advance_names):
			je = frappe.get_doc("Journal Entry", je_name)
			je.flags.ignore_permissions = True
			je.cancel()

		advances = frappe.get_list("Employee Advance",
			filters={"purchase_invoice": self.name, "docstatus": ("<", 2)},
			fields=["name", "docstatus", "paid_amount", "claimed_amount", "returned_amount"])

		for d in advances:
			if flt(d.paid_amount) or flt(d.claimed_amount) or flt(d.returned_amount):
				frappe.throw(_("Cannot cancel because Employee Advance {0} has payments or claims against it").format(
					get_link_to_form("Employee Advance", d.name)))

		for d in advances:
			advance = frappe.get_doc("Employee Advance", d.name)
			advance.flags.ignore_permissions = True
			if advance.docstatus == 1:
				advance.cancel()

	def validate_expense_account(self):
		for item in self.get("items"):
			if not item.expense_account:
				frappe.throw(_("Row #{0}: Expense account is mandatory for Item {1}").format(
					item.idx, item.item_code or item.item_name,
				))

			# stop booking asset ledgers on non asset items
			if not item.is_fixed_asset and item.expense_account:
				item_exp_acc_type = frappe.db.get_value("Account", item.expense_account, "account_type")
				asset_accounts_type_list = ["Asset Received But Not Billed", "Fixed Asset", "Capital Work in Progress"]
				if (item_exp_acc_type in asset_accounts_type_list):
					frappe.throw(_("Row #{0}: Expense account's types should not be {1} for Non Asset item").format(
						item.idx,
						",".join([f'"{each_asset_accounts_type}"' for each_asset_accounts_type in asset_accounts_type_list]),
					))

	def set_against_expense_account(self):
		against_accounts = []
		for item in self.get("items"):
			if item.expense_account and (item.expense_account not in against_accounts):
				against_accounts.append(item.expense_account)

		self.against_expense_account = ", ".join(against_accounts)

	def validate_order_required(self):
		"""check in manage account if sales order / delivery note required or not."""
		if self.is_return:
			return

		po_required = frappe.get_cached_value("Buying Settings", None, "po_required") == "Yes"
		pr_required = frappe.get_cached_value("Buying Settings", None, "pr_required") == "Yes"

		if po_required and frappe.get_cached_value("Supplier", self.supplier, "po_not_required"):
			po_required = False
		if pr_required and frappe.get_cached_value("Supplier", self.supplier, "pr_not_required"):
			pr_required = False

		if self.get("transaction_type"):
			tt_po_required = frappe.get_cached_value("Transaction Type", self.get("transaction_type"), "po_required")
			tt_pr_required = frappe.get_cached_value("Transaction Type", self.get("transaction_type"), "pr_required")
			if tt_po_required:
				po_required = tt_po_required == "Yes"
			if tt_pr_required:
				pr_required = tt_pr_required == "Yes"

		if not po_required and not pr_required:
			return

		for d in self.get("items"):
			if not d.item_code:
				continue

			is_stock_item = frappe.get_cached_value("Item", d.item_code, "is_stock_item")
			if po_required and not d.get("purchase_order"):
				frappe.throw(_("Purchase Order is mandatory for Item {0}").format(d.item_code))
			if pr_required and not d.get("purchase_receipt") and is_stock_item:
				frappe.throw(_("Purchase Receipt is mandatory for Item {0}").format(d.item_code))

	def validate_write_off_account(self):
		if self.write_off_amount and not self.write_off_account:
			frappe.throw(_("Please enter Write Off Account"))

	def validate_purchase_receipt_if_update_stock(self):
		if not cint(self.is_return) and cint(self.update_stock):
			for item in self.get("items"):
				if item.purchase_receipt:
					frappe.throw(_("Stock cannot be updated against Purchase Receipt {0}")
						.format(item.purchase_receipt))

	def validate_update_stock_mandatory(self):
		if not cint(self.update_stock) and not self.return_against and not cint(frappe.get_cached_value("Accounts Settings", None, "allow_invoicing_without_updating_stock")):
			for d in self.items:
				if d.item_code and not d.purchase_receipt and frappe.get_cached_value("Item", d.item_code, "is_stock_item"):
					frappe.throw(_("'Update Stock' must be enabled for stock items if Purchase Invoice is not made from Purchase Receipt."))

	def validate_cwip_asset_items(self):
		# An Asset in a CWIP category can only be created from a Purchase Receipt or an invoice that updates stock.
		# Without either, the invoice would book the asset to Asset Received But Not Billed and nothing would clear it.
		# Returns are allowed so that such invoices made before this check can still be reversed.
		if cint(self.update_stock) or cint(self.is_return):
			return

		for d in self.items:
			if not d.is_fixed_asset or not d.item_code or d.purchase_receipt_item:
				continue

			asset_category = frappe.get_cached_value("Item", d.item_code, "asset_category")
			if is_cwip_accounting_enabled(asset_category):
				frappe.throw(_("Row #{0}: Asset Category {1} of Item {2} uses Capital Work in Progress accounting. Please enable 'Update Stock' or make this invoice from a Purchase Receipt.").format(
					d.idx, frappe.bold(asset_category), frappe.bold(d.item_code),
				))

	def make_gl_entries(self, gl_entries=None, repost_future_gle=True, from_repost=False):
		if not gl_entries:
			gl_entries = self.get_gl_entries()

		if gl_entries:
			make_gl_entries(gl_entries, cancel=(self.docstatus == 2), merge_entries=False, from_repost=from_repost)

			if (repost_future_gle or self.flags.repost_future_gle) and cint(self.update_stock) and self.auto_accounting_for_stock:
				update_gl_entries_for_reposted_stock_vouchers((self.doctype, self.name))

		elif self.docstatus == 2 and cint(self.update_stock) and self.auto_accounting_for_stock:
			delete_gl_entries(voucher_type=self.doctype, voucher_no=self.name)

	def get_gl_entries(self):
		self.auto_accounting_for_stock = erpnext.is_perpetual_inventory_enabled(self.company)
		self.negative_expense_to_be_booked = 0.0

		self.stock_received_but_not_billed = None
		if self.auto_accounting_for_stock:
			self.stock_received_but_not_billed = self.get_company_default("stock_received_but_not_billed")

		gl_entries = []

		sle_map = {}
		if self.update_stock:
			sle_map = self.get_stock_value_difference_map()

		warehouse_account = {}
		if self.update_stock and self.auto_accounting_for_stock:
			warehouse_account = get_warehouse_account_map(self.company)

		self.make_supplied_items_gl_entry(gl_entries, sle_map, warehouse_account)
		self.make_item_gl_entries(gl_entries, sle_map, warehouse_account)

		if self.check_asset_cwip_enabled():
			self.get_asset_gl_entry(gl_entries)

		self.make_tax_gl_entries(gl_entries)
		self.make_supplier_gl_entry(gl_entries)

		gl_entries = make_regional_gl_entries(gl_entries, self)
		gl_entries = merge_similar_entries(gl_entries)

		self.make_payment_gl_entries(gl_entries)
		self.make_write_off_gl_entry(gl_entries)
		self.make_gle_for_rounding_adjustment(gl_entries)

		return gl_entries

	def check_asset_cwip_enabled(self):
		# Check if there exists any item with cwip accounting enabled in it's asset category
		for item in self.get("items"):
			if item.item_code and item.is_fixed_asset:
				asset_category = frappe.get_cached_value("Item", item.item_code, "asset_category")
				if is_cwip_accounting_enabled(asset_category):
					return 1
		return 0

	def make_supplier_gl_entry(self, gl_entries):
		grand_total = self.rounded_total or self.grand_total

		if grand_total:
			billing_party_type, billing_party, _billing_party_name = self.get_billing_party()

			# Didnot use base_grand_total to book rounding loss gle
			grand_total_in_company_currency = flt(grand_total * self.conversion_rate,
				self.precision("grand_total"))
			gl_entries.append(
				self.get_gl_dict({
					"account": self.credit_to,
					"party_type": billing_party_type,
					"party": billing_party,
					"against": self.against_expense_account,
					"credit": grand_total_in_company_currency,
					"credit_in_account_currency": grand_total_in_company_currency
						if self.party_account_currency == self.company_currency else grand_total,
					"against_voucher": self.return_against if cint(self.is_return) and self.return_against else None,
					"against_voucher_type": self.doctype if cint(self.is_return) and self.return_against else None,
					"cost_center": self.cost_center,
				}, self.party_account_currency, item=self),
			)

	def make_item_gl_entries(self, gl_entries, sle_map, warehouse_account):
		_billing_party_type, billing_party, billing_party_name = self.get_billing_party()

		stock_items = self.get_stock_items()

		for item in self.get("items"):
			if flt(item.base_net_amount) or (item.name, item.item_code) in sle_map:
				account_currency = get_account_currency(item.expense_account)
				if item.item_code:
					asset_category = frappe.get_cached_value("Item", item.item_code, "asset_category")

				if self.update_stock and self.auto_accounting_for_stock and item.item_code in stock_items:
					# warehouse account
					warehouse_debit_amount = self.make_stock_adjustment_entry(gl_entries, item, sle_map)

					gl_entries.append(
						self.get_gl_dict({
							"account": item.expense_account,
							"against": billing_party_name or billing_party,
							"debit": warehouse_debit_amount,
							"remarks": self.get("remarks") or _("Accounting Entry for Stock"),
							"cost_center": item.cost_center or self.cost_center,
							"project": item.project,
						}, account_currency, item=item),
					)

					if flt(item.debit_note_amount):
						gl_entries.append(
							self.get_gl_dict({
								"account": self.stock_received_but_not_billed,
								"against": billing_party_name or billing_party,
								"debit": flt(item.debit_note_amount, item.precision("base_net_amount")),
								"remarks": self.get("remarks") or _("Accounting Entry for Stock"),
								"cost_center": item.cost_center or self.cost_center,
								"project": item.project,
							}, item=item),
						)

					# Amount added through landed-cost-voucher
					if flt(item.landed_cost_voucher_amount):
						from erpnext.stock.doctype.landed_cost_voucher.landed_cost_voucher import (
							get_purchase_landed_cost_gl_details,
						)
						landed_cost_gl_details = get_purchase_landed_cost_gl_details(self, item)
						for lc_gl_details in landed_cost_gl_details:
							gl_entries.append(self.get_gl_dict({
								"account": lc_gl_details.account_head,
								"against": warehouse_account[item.warehouse]["account"],
								"cost_center": lc_gl_details.cost_center or item.cost_center or self.get("cost_center"),
								"remarks": self.get("remarks") or _("Accounting Entry for Stock"),
								"credit": flt(lc_gl_details.amount),
								"project": item.project,
							}, item=item))

				elif not item.is_fixed_asset or (item.is_fixed_asset and not is_cwip_accounting_enabled(asset_category)):
					expense_account = (item.expense_account
						if (not item.enable_deferred_expense or self.is_return) else item.deferred_expense_account)

					if not item.is_fixed_asset:
						amount = flt(item.base_net_amount, item.precision("base_net_amount"))
					else:
						amount = flt(item.base_net_amount + item.item_tax_amount, item.precision("base_net_amount"))

					gl_entries.append(self.get_gl_dict({
							"account": expense_account,
							"against": billing_party_name or billing_party,
							"debit": amount,
							"cost_center": item.cost_center or self.cost_center,
							"project": item.project or self.project,
						}, account_currency, item=item))

					# If asset is bought through this document and not linked to PR
					if self.update_stock and item.landed_cost_voucher_amount:
						self.add_asset_landed_cost_gl_entries(item, expense_account, gl_entries)

			if (
				self.auto_accounting_for_stock
				and self.is_opening == "No"
				and not self.update_stock
				and item.item_code in stock_items
				and item.item_tax_amount
			):
				gl_entries.append(
					self.get_gl_dict({
						"account": self.stock_received_but_not_billed,
						"against": billing_party_name or billing_party,
						"debit": flt(item.item_tax_amount, item.precision("item_tax_amount")),
						"remarks": self.remarks,
						"cost_center": item.cost_center or self.cost_center,
						"project": item.project or self.project,
					}, item=item),
				)

				self.negative_expense_to_be_booked += flt(item.item_tax_amount, item.precision("item_tax_amount"))

	def get_asset_gl_entry(self, gl_entries):
		_billing_party_type, billing_party, billing_party_name = self.get_billing_party()
		arbnb_account = self.get_company_default("asset_received_but_not_billed")
		eiiav_account = self.get_company_default("expenses_included_in_asset_valuation")

		for item in self.get("items"):
			# assets without CWIP accounting are booked with the other items, to the fixed asset account
			asset_category = frappe.get_cached_value("Item", item.item_code, "asset_category") if item.is_fixed_asset else None
			if asset_category and is_cwip_accounting_enabled(asset_category):
				asset_amount = flt(item.net_amount) + flt(item.item_tax_amount / self.conversion_rate)
				base_asset_amount = flt(item.base_net_amount + item.item_tax_amount)

				item_exp_acc_type = frappe.db.get_value("Account", item.expense_account, "account_type")
				if (not item.expense_account or item_exp_acc_type not in ["Asset Received But Not Billed", "Fixed Asset"]):
					item.expense_account = arbnb_account

				if not self.update_stock:
					arbnb_currency = get_account_currency(item.expense_account)
					gl_entries.append(self.get_gl_dict({
						"account": item.expense_account,
						"against": billing_party_name or billing_party,
						"remarks": self.get("remarks") or _("Accounting Entry for Asset"),
						"debit": base_asset_amount,
						"debit_in_account_currency": (base_asset_amount
							if arbnb_currency == self.company_currency else asset_amount),
						"cost_center": item.cost_center or self.cost_center,
						"project": item.project or self.project,
					}, item=item))

					if item.item_tax_amount:
						asset_eiiav_currency = get_account_currency(eiiav_account)
						gl_entries.append(self.get_gl_dict({
							"account": eiiav_account,
							"against": billing_party_name or billing_party,
							"remarks": self.get("remarks") or _("Accounting Entry for Asset"),
							"cost_center": item.cost_center or self.cost_center,
							"credit": item.item_tax_amount,
							"credit_in_account_currency": (item.item_tax_amount
								if asset_eiiav_currency == self.company_currency else
									item.item_tax_amount / self.conversion_rate),
						}, item=item))
				else:
					cwip_account = get_asset_account("capital_work_in_progress_account", asset_category=asset_category,
						company=self.company)

					cwip_account_currency = get_account_currency(cwip_account)
					gl_entries.append(self.get_gl_dict({
						"account": cwip_account,
						"against": billing_party_name or billing_party,
						"remarks": self.get("remarks") or _("Accounting Entry for Asset"),
						"debit": base_asset_amount,
						"debit_in_account_currency": (base_asset_amount
							if cwip_account_currency == self.company_currency else asset_amount),
						"cost_center": self.cost_center,
						"project": item.project or self.project,
					}, item=item))

					if item.item_tax_amount and not cint(erpnext.is_perpetual_inventory_enabled(self.company)):
						asset_eiiav_currency = get_account_currency(eiiav_account)
						gl_entries.append(self.get_gl_dict({
							"account": eiiav_account,
							"against": billing_party_name or billing_party,
							"remarks": self.get("remarks") or _("Accounting Entry for Asset"),
							"cost_center": item.cost_center or self.cost_center,
							"credit": item.item_tax_amount,
							"project": item.project or self.project,
							"credit_in_account_currency": (item.item_tax_amount
								if asset_eiiav_currency == self.company_currency else
									item.item_tax_amount / self.conversion_rate),
						}, item=item))

					# When update stock is checked
					# Assets are bought through this document then it will be linked to this document
					if flt(item.landed_cost_voucher_amount):
						self.add_asset_landed_cost_gl_entries(item, cwip_account, gl_entries)

		return gl_entries

	def make_stock_adjustment_entry(self, gl_entries, item, sle_map):
		valuation_net_amount = self.get_item_valuation_net_amount(item)
		valuation_item_tax_amount = self.get_item_valuation_tax_amount(item)

		valuation_amount_as_per_doc = valuation_net_amount + valuation_item_tax_amount + \
			flt(item.landed_cost_voucher_amount) + flt(item.get("rm_supp_stock_value_diff"))

		stock_value_diff = flt(sle_map.get((item.name, item.item_code)))

		stock_adjustment_amt = flt(valuation_amount_as_per_doc - stock_value_diff)

		# Stock ledger value is not matching with the warehouse amount
		if self.update_stock and stock_adjustment_amt:
			stock_adjustment_account = self.get_company_default("stock_adjustment_account")

			gl_entries.append(
				self.get_gl_dict({
					"account": stock_adjustment_account,
					"against": item.expense_account,
					"debit": stock_adjustment_amt,
					"remarks": self.get("remarks") or _("Stock Adjustment"),
					"cost_center": item.cost_center or self.get("cost_center"),
					"project": item.project or self.project,
				}, item=item),
			)

		return stock_value_diff

	def make_tax_gl_entries(self, gl_entries):
		# tax table gl entries
		_billing_party_type, billing_party, billing_party_name = self.get_billing_party()
		valuation_tax = {}
		for tax in self.get("taxes"):
			if tax.category in ("Total", "Valuation and Total") and flt(tax.base_tax_amount_after_discount_amount):
				account_currency = get_account_currency(tax.account_head)

				dr_or_cr = "debit" if tax.add_deduct_tax == "Add" else "credit"

				gl_entries.append(
					self.get_gl_dict({
						"account": tax.account_head,
						"against": billing_party_name or billing_party,
						dr_or_cr: tax.base_tax_amount_after_discount_amount,
						dr_or_cr + "_in_account_currency": tax.base_tax_amount_after_discount_amount
							if account_currency == self.company_currency
							else tax.tax_amount_after_discount_amount,
						"cost_center": tax.cost_center or self.cost_center,
					}, account_currency, item=tax),
				)
			# accumulate valuation tax
			if self.is_opening == "No" and tax.category in ("Valuation", "Valuation and Total") and flt(tax.base_tax_amount_after_discount_amount):
				valuation_tax.setdefault(tax.name, 0)
				valuation_tax[tax.name] += \
					((tax.add_deduct_tax == "Add" and 1) or -1) * flt(tax.base_tax_amount_after_discount_amount)

		if self.is_opening == "No" and self.negative_expense_to_be_booked and valuation_tax:
			# credit valuation tax amount in "Expenses Included In Valuation"
			# this will balance out valuation amount included in cost of goods sold

			total_valuation_amount = sum(valuation_tax.values())
			amount_including_divisional_loss = self.negative_expense_to_be_booked
			i = 1
			for tax in self.get("taxes"):
				if valuation_tax.get(tax.name):
					if i == len(valuation_tax):
						applicable_amount = amount_including_divisional_loss
					else:
						applicable_amount = self.negative_expense_to_be_booked * (valuation_tax[tax.name] / total_valuation_amount)
						amount_including_divisional_loss -= applicable_amount

					gl_entries.append(
						self.get_gl_dict({
							"account": tax.account_head,
							"cost_center": tax.cost_center or self.cost_center,
							"against": billing_party_name or billing_party,
							"credit": applicable_amount,
							"remarks": self.remarks,
						}, item=tax),
					)

					i += 1

		if self.auto_accounting_for_stock and self.update_stock and valuation_tax:
			for tax in self.get("taxes"):
				if valuation_tax.get(tax.name):
					gl_entries.append(
						self.get_gl_dict({
							"account": tax.account_head,
							"cost_center": tax.cost_center or self.cost_center,
							"against": billing_party_name or billing_party,
							"credit": valuation_tax[tax.name],
							"remarks": self.remarks,
						}, item=tax),
					)

	def make_payment_gl_entries(self, gl_entries):
		# Make Cash GL Entries
		if cint(self.is_paid) and self.cash_bank_account and self.paid_amount:
			billing_party_type, billing_party, billing_party_name = self.get_billing_party()
			bank_account_currency = get_account_currency(self.cash_bank_account)
			# CASH, make payment entries
			gl_entries.append(
				self.get_gl_dict({
					"account": self.credit_to,
					"party_type": billing_party_type,
					"party": billing_party,
					"against": self.cash_bank_account,
					"debit": self.base_paid_amount,
					"debit_in_account_currency": self.base_paid_amount
						if self.party_account_currency == self.company_currency else self.paid_amount,
					"against_voucher": self.return_against if cint(self.is_return) and self.return_against else self.name,
					"against_voucher_type": self.doctype,
					"cost_center": self.cost_center,
					"project": self.project,
				}, self.party_account_currency, item=self),
			)

			gl_entries.append(
				self.get_gl_dict({
					"account": self.cash_bank_account,
					"against": billing_party_name or billing_party,
					"credit": self.base_paid_amount,
					"credit_in_account_currency": self.base_paid_amount
						if bank_account_currency == self.company_currency else self.paid_amount,
					"cost_center": self.cost_center,
				}, bank_account_currency, item=self),
			)

	def make_write_off_gl_entry(self, gl_entries):
		# writeoff account includes petty difference in the invoice amount
		# and the amount that is paid
		if self.write_off_account and flt(self.write_off_amount):
			write_off_account_currency = get_account_currency(self.write_off_account)
			billing_party_type, billing_party, billing_party_name = self.get_billing_party()

			gl_entries.append(
				self.get_gl_dict({
					"account": self.credit_to,
					"party_type": billing_party_type,
					"party": billing_party,
					"against": self.write_off_account,
					"debit": self.base_write_off_amount,
					"debit_in_account_currency": self.base_write_off_amount
						if self.party_account_currency == self.company_currency else self.write_off_amount,
					"against_voucher": self.return_against if cint(self.is_return) and self.return_against else self.name,
					"against_voucher_type": self.doctype,
					"cost_center": self.cost_center,
					"project": self.project,
				}, self.party_account_currency, item=self),
			)
			gl_entries.append(
				self.get_gl_dict({
					"account": self.write_off_account,
					"against": billing_party_name or billing_party,
					"credit": flt(self.base_write_off_amount),
					"credit_in_account_currency": self.base_write_off_amount
						if write_off_account_currency == self.company_currency else self.write_off_amount,
					"cost_center": self.cost_center or self.write_off_cost_center,
				}, item=self),
			)

	def make_gle_for_rounding_adjustment(self, gl_entries):
		# if rounding adjustment in small and conversion rate is also small then
		# base_rounding_adjustment may become zero due to small precision
		# eg: rounding_adjustment = 0.01 and exchange rate = 0.05 and precision of base_rounding_adjustment is 2
		# then base_rounding_adjustment becomes zero and error is thrown in GL Entry
		if self.rounding_adjustment and self.base_rounding_adjustment:
			round_off_account, round_off_cost_center = \
				get_round_off_account_and_cost_center(self.company)
			round_off_account_currency = get_account_currency(round_off_account)
			_billing_party_type, billing_party, billing_party_name = self.get_billing_party()

			gl_entries.append(
				self.get_gl_dict({
					"account": round_off_account,
					"against": billing_party_name or billing_party,
					"debit_in_account_currency": (flt(self.base_rounding_adjustment,
						self.precision("base_rounding_adjustment")) if round_off_account_currency == self.company_currency
						else flt(self.rounding_adjustment, self.precision("rounding_adjustment"))),
					"debit": flt(self.base_rounding_adjustment, self.precision("base_rounding_adjustment")),
					"cost_center": self.cost_center or round_off_cost_center,
				}, round_off_account_currency, item=self))

	def validate_supplier_invoice(self):
		if self.bill_date:
			if getdate(self.bill_date) > getdate(self.posting_date):
				frappe.throw(_("Supplier Invoice Date cannot be greater than Posting Date"))

		if self.bill_no:
			if cint(frappe.get_cached_value("Accounts Settings", None, "check_supplier_invoice_uniqueness")):
				fiscal_year = get_fiscal_year(self.posting_date, company=self.company, as_dict=True)

				pi = frappe.db.sql("""select name from `tabPurchase Invoice`
					where
						bill_no = %(bill_no)s
						and supplier = %(supplier)s
						and name != %(name)s
						and docstatus < 2
						and posting_date between %(year_start_date)s and %(year_end_date)s""", {
							"bill_no": self.bill_no,
							"supplier": self.supplier,
							"name": self.name,
							"year_start_date": fiscal_year.year_start_date,
							"year_end_date": fiscal_year.year_end_date,
						})

				if pi:
					pi = pi[0][0]
					frappe.throw(_("Supplier Invoice No exists in Purchase Invoice {0}".format(pi)))

	def on_recurring(self, reference_doc, auto_repeat_doc):
		self.due_date = None

	def block_invoice(self, hold_comment=None, release_date=None):
		self.db_set("on_hold", 1)
		self.db_set("hold_comment", cstr(hold_comment))
		self.db_set("release_date", release_date)

	def unblock_invoice(self):
		self.db_set("on_hold", 0)
		self.db_set("release_date", None)


@erpnext.allow_regional
def make_regional_gl_entries(gl_entries, doc):
	return gl_entries


@frappe.whitelist()
def get_employee_reimburse_linked_docs_for_form(purchase_invoice: str):
	frappe.has_permission("Purchase Invoice", "cancel", purchase_invoice, throw=True)
	return get_employee_reimburse_linked_docs(purchase_invoice)


def get_employee_reimburse_linked_docs(purchase_invoice):
	advances = frappe.get_list("Employee Advance",
		filters={"purchase_invoice": purchase_invoice, "docstatus": 1},
		pluck="name",
	)
	journal_entries = get_employee_reimburse_journal_entries(advances)

	return (
		[{"doctype": "Employee Advance", "name": name} for name in advances]
		+ [{"doctype": "Journal Entry", "name": name} for name in journal_entries]
	)


def get_employee_reimburse_journal_entries(advances):
	if not advances:
		return []

	journal_entries = frappe.get_list("Journal Entry Account",
		filters={"reference_type": "Employee Advance", "reference_name": ("in", advances)},
		pluck="parent",
		parent_doctype="Journal Entry",
	)

	return frappe.get_list("Journal Entry",
		filters={"name": ("in", journal_entries), "docstatus": 1, "is_system_generated": 1},
		pluck="name",
	)


@frappe.whitelist()
def make_debit_note(source_name: str, target_doc: str | Document | None = None):
	from erpnext.controllers.sales_and_purchase_return import make_return_doc
	return make_return_doc("Purchase Invoice", source_name, target_doc)


@frappe.whitelist()
def make_stock_entry(source_name: str, target_doc: str | Document | None = None):
	doc = get_mapped_doc("Purchase Invoice", source_name, {
		"Purchase Invoice": {
			"doctype": "Stock Entry",
			"validation": {
				"docstatus": ["=", 1],
			},
		},
		"Purchase Invoice Item": {
			"doctype": "Stock Entry Detail",
			"field_map": {
				"stock_qty": "stock_qty",
				"batch_no": "batch_no",
			},
		},
	}, target_doc)

	return doc


@frappe.whitelist()
def make_sales_order(customer: str, source_name: str, target_doc: str | Document | None = None):
	from frappe.model.utils import get_fetch_values

	def set_missing_values(source, target):
		target.customer = customer
		target.update(get_fetch_values("Sales Order", "customer", target.customer))
		target.run_method("postprocess_after_mapping")

	def update_item(source, target, source_parent, target_parent):
		target.price_list_rate = None
		target.discount_percentage = None
		target.discount_amount = None
		target.rate = None

	doc = get_mapped_doc("Purchase Invoice", source_name, {
		"Purchase Invoice": {
			"doctype": "Sales Order",
			"validation": {
				"docstatus": ["=", 1],
			},
			"field_no_map": [
				"address_display",
				"shipping_address",
				"shipping_address_name",
				"contact_display",
				"contact_mobile",
				"contact_email",
				"contact_person",
				"taxes_and_charges",
				"taxes",
				"payment_terms_template",
				"payment_schedule",
				"apply_discount_on",
				"additional_discount_percentage",
				"discount_amount",
				"tc_name",
				"terms",
			],
		},
		"Purchase Invoice Item": {
			"doctype": "Sales Order Item",
			"postprocess": update_item,
		},
	}, target_doc, set_missing_values)

	return doc


@frappe.whitelist()
def change_release_date(name: str, release_date: str | datetime.date | None = None):
	if frappe.db.exists("Purchase Invoice", name):
		pi = frappe.get_doc("Purchase Invoice", name)
		pi.check_permission("write")
		pi.db_set("release_date", release_date)


@frappe.whitelist()
def unblock_invoice(name: str):
	if frappe.db.exists("Purchase Invoice", name):
		pi = frappe.get_doc("Purchase Invoice", name)
		pi.check_permission("write")
		pi.unblock_invoice()


@frappe.whitelist()
def block_invoice(name: str, release_date: str | datetime.date | None, hold_comment: str | None = None):
	if frappe.db.exists("Purchase Invoice", name):
		pi = frappe.get_doc("Purchase Invoice", name)
		pi.check_permission("write")
		pi.block_invoice(hold_comment, release_date)


@frappe.whitelist()
def make_inter_company_sales_invoice(source_name: str, target_doc: str | Document | None = None):
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_inter_company_transaction
	return make_inter_company_transaction("Purchase Invoice", source_name, target_doc)


def on_doctype_update():
	frappe.db.add_index("Purchase Invoice", ["supplier", "is_return", "return_against"])
