# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
import frappe.defaults
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.model.naming import set_name_by_naming_series
from frappe.utils import add_days, cint, cstr, flt, getdate

import erpnext
from erpnext.accounts.deferred_revenue import validate_service_stop_date
from erpnext.accounts.doctype.invoice_discounting.invoice_discounting import (
	get_party_account_based_on_invoice_discounting,
)
from erpnext.accounts.doctype.loyalty_program.loyalty_program import (
	get_loyalty_program_details_with_points,
	validate_loyalty_points,
)
from erpnext.accounts.doctype.pos_profile.pos_profile import get_pos_profile, set_account_for_mode_of_payment
from erpnext.accounts.party import get_due_date, get_goodwill_account_details
from erpnext.accounts.utils import get_account_currency, get_balance_on_voucher
from erpnext.assets.doctype.asset.depreciation import (
	book_depreciation_due_on_return,
	depreciate_asset_on_disposal,
	get_disposal_account_and_cost_center,
	get_gl_entries_on_asset_disposal,
	get_gl_entries_on_asset_regain,
	get_last_depreciation_date,
	reverse_depreciation_due_on_return,
	reverse_depreciation_on_disposal,
)
from erpnext.controllers.selling_controller import SellingController
from erpnext.controllers.stock_controller import update_gl_entries_for_reposted_stock_vouchers
from erpnext.permissions import check_form_permission
from erpnext.projects.doctype.timesheet.timesheet import get_projectwise_timesheet_data
from erpnext.stock.doctype.bundled_item.bundled_item import make_bundled_item_list
from erpnext.stock.doctype.delivery_note.delivery_note import (
	calculate_billed_qty_and_amount,
	update_directly_billed_qty_for_dn,
	update_indirectly_billed_qty_for_dn_against_so,
)
from erpnext.stock.doctype.serial_no.serial_no import get_delivery_note_serial_no, get_serial_nos

form_grid_templates = {
	"items": "templates/form_grid/item_grid.html",
}


class SalesInvoice(SellingController):
	allow_advances_unlink = True

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def autoname(self):
		if self.has_stin:
			set_name_by_naming_series(self, "stin")

	def before_print(self, print_settings=None):
		super().before_print(print_settings)
		self.payments = self.get("payments", {"amount": ["!=", 0]})

	def before_validate(self):
		self.set_cashier(force=True)

	def validate(self):
		self.validate_posting_time()
		super().validate()

		self.validate_order_required()
		self.validate_stin()
		self.validate_project()
		self.check_order_on_hold_or_closed()
		self.validate_debit_to_acc()

		self.check_advance_payment_against_order()

		self.validate_write_off_account()
		self.validate_account_for_change_amount()

		self.validate_fixed_asset()
		self.set_income_account_for_fixed_assets()
		self.set_unbilled_stock_account()
		validate_inter_company_party(self.doctype, self.customer, self.company, self.inter_company_reference)

		if cint(self.update_stock):
			self.validate_dropship_item()
			self.validate_item_code()
			self.validate_warehouse()
			self.update_current_stock()
			self.validate_delivery_note_if_update_stock()
			self.set_delivery_date()

		self.validate_update_stock_mandatory()

		# validate service stop date to lie in between start and end date
		self.validate_deferred_start_and_end_date()
		validate_service_stop_date(self)

		if not self.is_opening:
			self.is_opening = "No"

		if self.redeem_loyalty_points:
			lp = frappe.get_doc("Loyalty Program", self.loyalty_program)
			self.loyalty_redemption_account = lp.expense_account if not self.loyalty_redemption_account else self.loyalty_redemption_account
			self.loyalty_redemption_cost_center = lp.cost_center if not self.loyalty_redemption_cost_center else self.loyalty_redemption_cost_center

		self.set_against_income_account()
		self.validate_c_form()
		self.validate_time_sheets_are_submitted()
		if not self.is_return:
			self.validate_serial_numbers()
		self.set_billing_hours_and_amount()
		self.update_timesheet_billing_for_project()
		self.validate_campaign()
		self.validate_coupon_code()
		self.validate_goodwill_invoicing()

		self.validate_total_advance_amount()
		self.validate_pos_is_open(throw=True)
		self.validate_pos_payments()

		if self.redeem_loyalty_points and self.loyalty_program and self.loyalty_points:
			validate_loyalty_points(self, self.loyalty_points)

		self.validate_with_previous_doc()

		self.sort_items()
		self.set_delivery_status()
		self.set_returned_status()
		self.set_status()
		self.set_title()

	def before_submit(self):
		super().before_submit()
		self.validate_pos_payments_on_submit()
		self.validate_unbilled_deliveries_against_sales_order()
		if self.update_stock:
			self.remove_partial_packing_slip_for_return()

	def validate_unbilled_deliveries_against_sales_order(self):
		# A delivery held in the unbilled stock account moves to cost of goods sold only when it's invoiced from its
		# Delivery Note. Billing its Sales Order row directly would count as billing the delivery (billed qty against a
		# Sales Order is spread over its Delivery Notes), so the cost would stay there.
		if self.is_return or self.update_stock:
			return

		qty_billed_by_delivery_note_item = {}
		for d in self.items:
			if d.delivery_note_item:
				qty_billed_by_delivery_note_item[d.delivery_note_item] = qty_billed_by_delivery_note_item.get(d.delivery_note_item, 0) + flt(d.qty)

		visited_sales_order_items = set()
		for d in self.items:
			if not d.sales_order_item or d.delivery_note_item or d.sales_order_item in visited_sales_order_items:
				continue

			visited_sales_order_items.add(d.sales_order_item)

			held_deliveries = frappe.db.sql("""
				select dn_item.name, dn_item.parent, dn_item.qty - dn_item.returned_qty as qty
				from `tabDelivery Note Item` dn_item
				inner join `tabDelivery Note` dn on dn.name = dn_item.parent
				where dn.docstatus = 1 and dn.is_return = 0 and dn_item.sales_order_item = %s
					and ifnull(dn_item.unbilled_stock_account, '') != ''
			""", d.sales_order_item, as_dict=1)

			delivery_notes = set()
			for dn_row in held_deliveries:
				# Billed from the Delivery Note, as its billed qty counts it (a credit note only if it reopens the order)
				billed_against_delivery = frappe.db.sql("""
					select item.qty, item.amount, inv.is_return, inv.update_stock, inv.reopen_order,
						inv.depreciation_type, item.ignore_depreciation, inv.bill_to
					from `tabSales Invoice Item` item
					inner join `tabSales Invoice` inv on inv.name = item.parent
					where item.delivery_note_item = %s and item.docstatus = 1
				""", dn_row.name, as_dict=1)
				billed_qty = calculate_billed_qty_and_amount(billed_against_delivery, delivery_note_item=dn_row.name)[0]

				pending_qty = flt(dn_row.qty) - billed_qty - qty_billed_by_delivery_note_item.get(dn_row.name, 0)
				if flt(pending_qty, d.precision("qty")) > 0:
					delivery_notes.add(dn_row.parent)

			if delivery_notes:
				frappe.throw(_("Row #{0}: Item {1} has been delivered by {2}. Invoice the delivered qty from the Delivery Note before billing the Sales Order directly").format(
					d.idx,
					frappe.bold(d.item_code),
					", ".join(frappe.utils.get_link_to_form("Delivery Note", name) for name in sorted(delivery_notes)),
				))

	def on_submit(self):
		super().on_submit()
		self.validate_tax_id_mandatory()

		if not self.auto_repeat:
			frappe.get_doc("Authorization Control").validate_approving_authority(self.doctype,
				self.company, self.base_grand_total, self)

		self.validate_previous_docstatus()
		self.update_previous_doc_status()
		self.update_coupon_code("used")

		# Updating stock ledger should always be called after updating prevdoc status,
		# because updating reserved qty in bin depends upon updated delivered qty in SO
		if self.update_stock == 1:
			self.update_stock_ledger()
			self.update_packing_slips()

		self.depreciate_sold_assets()

		# this sequence because outstanding may get -ve
		self.make_gl_entries()
		self.regain_returned_assets()
		if not self.is_return:
			self.reconcile_advance_payments()
		self.set_outstanding_amount(update=True)
		self.set_status(update=True)

		if not self.is_return:
			self.check_credit_limit()

		self.update_serial_no()

		self.update_project_billing_and_sales(material_cost_of_sales=True, validate_insurance_excess=True)
		self.update_time_sheet(self.name)

		update_linked_doc(self.doctype, self.name, self.inter_company_reference)

		# create the loyalty point ledger entry if the customer is enrolled in any loyalty program
		if not self.is_return and self.loyalty_program:
			self.make_loyalty_point_entry()
		elif self.is_return and self.return_against and self.loyalty_program:
			against_si_doc = frappe.get_doc("Sales Invoice", self.return_against)
			against_si_doc.delete_loyalty_point_entry()
			against_si_doc.make_loyalty_point_entry()
		if self.redeem_loyalty_points and self.loyalty_points:
			self.apply_loyalty_points()

		self.validate_zero_outstanding()
		self.validate_zero_amount_invoice()

	def before_cancel(self):
		self.validate_returned_assets_on_cancel()
		self.update_time_sheet(None)

	def on_cancel(self):
		self.unlink_payments_on_invoice_cancel()
		self.update_status_on_cancel()
		self.update_previous_doc_status()
		self.update_coupon_code("cancelled")

		if not self.is_return:
			self.update_serial_no(in_cancel=True)

		self.validate_c_form_on_cancel()

		# Updating stock ledger should always be called after updating prevdoc status,
		# because updating reserved qty in bin depends upon updated delivered qty in SO
		if self.update_stock == 1:
			self.update_stock_ledger()
			self.update_packing_slips()

		self.reverse_regain_of_returned_assets()
		self.make_gl_entries_on_cancel()
		self.reverse_depreciation_of_sold_assets()
		self.set_outstanding_amount(update=True)

		if not self.is_return and self.loyalty_program:
			self.delete_loyalty_point_entry()
		elif self.is_return and self.return_against and self.loyalty_program:
			against_si_doc = frappe.get_doc("Sales Invoice", self.return_against)
			against_si_doc.delete_loyalty_point_entry()
			against_si_doc.make_loyalty_point_entry()

		self.update_project_billing_and_sales(material_cost_of_sales=True)

		unlink_inter_company_doc(self.doctype, self.name, self.inter_company_reference)

	def on_gl_against_voucher(self, account, party_type, party, on_cancel):
		if not party_type or not party:
			return

		self.set_outstanding_amount(update=True)
		self.set_status(update=True)
		self.notify_update()

	def get_party_account_for_payment(self, fallback_default_account=True):
		return (
			get_party_account_based_on_invoice_discounting(self.name)
			or super().get_party_account_for_payment(fallback_default_account)
		)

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
		}

	def get_orders_for_advance_entries(self):
		order_list = set()
		for d in self.get("items"):
			if d.get("sales_order"):
				order_list.add(("Sales Order", d.sales_order))
			if d.get("proforma_invoice"):
				order_list.add(("Proforma Invoice", d.proforma_invoice))

		return list(order_list)

	def before_calculate_taxes_and_totals(self):
		super().before_calculate_taxes_and_totals()

		if cint(self.allocate_advances_automatically):
			self.set_advances()

		self.clear_unallocated_advances()

	def validate_previous_docstatus(self):
		for d in self.get("items"):
			if d.sales_order and frappe.db.get_value("Sales Order", d.sales_order, "docstatus", cache=1) != 1:
				frappe.throw(_("Row #{0}: Sales Order {1} is not submitted").format(d.idx, d.sales_order))

			if d.delivery_note and frappe.db.get_value("Delivery Note", d.delivery_note, "docstatus", cache=1) != 1:
				frappe.throw(_("Row #{0}: Delivery Note {1} is not submitted").format(d.idx, d.delivery_note))

		if self.return_against and frappe.db.get_value("Sales Invoice", self.return_against, "docstatus", cache=1) != 1:
			frappe.throw(_("Return Against Sales Invoice {0} is not submitted").format(self.return_against))

	def update_previous_doc_status(self):
		# Update Quotations
		quotations = []
		for d in self.items:
			if d.quotation and d.quotation not in quotations:
				quotations.append(d.quotation)

		for name in quotations:
			doc = frappe.get_doc("Quotation", name)
			doc.set_ordered_status(update=True)
			doc.update_opportunity()
			doc.set_status(update=True)
			doc.notify_update()

		# Update Returned Against Sales Invoice
		sales_invoice_row_names = set()
		for d in self.items:
			if d.sales_invoice_item:
				sales_invoice_row_names.add(d.sales_invoice_item)

		if self.is_return and self.return_against:
			doc = frappe.get_doc("Sales Invoice", self.return_against)
			doc.set_returned_status(update=True)

			if self.update_stock:
				doc.validate_returned_qty(from_doctype=self.doctype, row_names=sales_invoice_row_names)

			if self.update_stock and self.reopen_order:
				return_against_packing_slips = set([d.packing_slip for d in doc.items
					if d.packing_slip and d.name in sales_invoice_row_names])
				return_against_packing_slip_row_names = [d.packing_slip_item for d in doc.items
					if d.packing_slip_item and d.name in sales_invoice_row_names]

				for packing_slip in return_against_packing_slips:
					ps_doc = frappe.get_doc("Packing Slip", packing_slip)
					ps_doc.set_unpacked_return_status(update=True, row_names=return_against_packing_slip_row_names)
					ps_doc.notify_update()

			doc.notify_update()

		# Update Proforma Invoices
		proforma_invoices = set()
		proforma_invoice_row_names = set()
		for d in self.items:
			if d.proforma_invoice:
				proforma_invoices.add(d.proforma_invoice)
			if d.proforma_invoice_item:
				proforma_invoice_row_names.add(d.proforma_invoice_item)

		for name in proforma_invoices:
			doc = frappe.get_doc("Proforma Invoice", name)
			doc.set_billing_status(update=True)
			doc.validate_billed_qty(from_doctype=self.doctype, row_names=proforma_invoice_row_names)
			doc.set_outstanding_amount(update=True)
			doc.set_status(update=True)
			doc.notify_update()

		# Update Delivery Notes
		delivery_notes = set()
		delivery_note_row_names = set()
		visited_sales_order_items = set()
		updated_delivery_notes = []
		for d in self.items:
			if d.delivery_note:
				delivery_notes.add(d.delivery_note)
			if d.delivery_note_item:
				delivery_note_row_names.add(d.delivery_note_item)

			if d.sales_order_item:
				if d.sales_order_item not in visited_sales_order_items:
					updated_delivery_notes += update_indirectly_billed_qty_for_dn_against_so(d.sales_order_item)
					visited_sales_order_items.add(d.sales_order_item)
			elif d.delivery_note and d.delivery_note_item:
				update_directly_billed_qty_for_dn(d.delivery_note, d.delivery_note_item)
				updated_delivery_notes.append(d.delivery_note)

		for name in set(updated_delivery_notes):
			doc = frappe.get_doc("Delivery Note", name)
			doc.set_billing_status(update=True)
			if self.depreciation_type:
				doc.set_proforma_status(update=True)

			if doc.name in delivery_notes:
				doc.validate_billed_qty(from_doctype=self.doctype, row_names=delivery_note_row_names)

			doc.set_status(update=True)
			doc.notify_update()

		# Update Sales Orders
		sales_orders = set()
		sales_order_row_names_without_dn = set()
		for d in self.items:
			if d.sales_order:
				sales_orders.add(d.sales_order)
			if d.sales_order_item and not d.delivery_note:
				sales_order_row_names_without_dn.add(d.sales_order_item)

		for name in sales_orders:
			doc = frappe.get_doc("Sales Order", name)
			doc.set_delivery_status(update=True)
			doc.set_billing_status(update=True)
			if self.depreciation_type:
				doc.set_proforma_status(update=True)

			doc.validate_billed_qty(from_doctype=self.doctype, row_names=sales_order_row_names_without_dn)
			if self.update_stock:
				doc.validate_delivered_qty(from_doctype=self.doctype, row_names=sales_order_row_names_without_dn)

			# Update packed qty for unpacked returns
			if self.update_stock and self.is_return and self.reopen_order:
				doc.set_production_packing_status(update=True)

			doc.set_status(update=True)
			doc.notify_update()

	def set_delivery_status(self, update=False, update_modified=True):
		data = self.get_delivery_status_data()

		# update values in rows
		for d in self.items:
			d.delivered_qty = flt(data.delivered_qty_map.get(d.name))

			if update:
				d.db_set({
					"delivered_qty": d.delivered_qty,
				}, update_modified=update_modified)

		# update percentage in parent
		self.per_delivered, within_allowance = self.calculate_status_percentage(
			"delivered_qty",
			"qty",
			data.deliverable_rows,
			under_delivery_allowance=True,
		)
		if self.per_delivered is None:
			self.per_delivered, within_allowance = self.calculate_status_percentage(
				"delivered_qty",
				"qty",
				self.items,
				under_delivery_allowance=True,
			)
			self.per_delivered = flt(self.per_delivered)

		# update delivery_status
		self.delivery_note_required = data.delivery_note_required
		self.delivery_status = self.get_completion_status(
			"per_delivered",
			"Deliver",
			not_applicable=self.skip_delivery_note or not self.delivery_note_required,
			within_allowance=within_allowance,
		)

		if update:
			self.db_set({
				"per_delivered": self.per_delivered,
				"delivery_status": self.delivery_status,
				"delivery_note_required": self.delivery_note_required,
			}, update_modified=update_modified)

	def set_returned_status(self, update=False, update_modified=True):
		data = self.get_returned_status_data()

		# update values in rows
		for d in self.items:
			d.returned_qty = flt(data.returned_qty_map.get(d.name), d.precision("returned_qty"))
			d.base_returned_amount = flt(data.returned_amount_map.get(d.name))

			if update:
				d.db_set({
					"returned_qty": d.returned_qty,
					"base_returned_amount": d.base_returned_amount,
				}, update_modified=update_modified)

	def get_delivery_status_data(self):
		out = frappe._dict()
		out.deliverable_rows = [d for d in self.items if not d.skip_delivery_note and not d.delivered_by_supplier]
		out.delivered_qty_map = {}

		# returned goods come back on a delivery return first, and its credit note is made from it
		out.delivery_note_required = 0
		if out.deliverable_rows and not self.update_stock and not self.is_return:
			dn_required = frappe.get_cached_value("Selling Settings", None, "dn_required") == "Required after Sales Invoice"
			if self.get("transaction_type"):
				tt_dn_required = frappe.get_cached_value("Transaction Type", self.get("transaction_type"), "dn_required")
				if tt_dn_required:
					dn_required = tt_dn_required == "Required after Sales Invoice"

			out.delivery_note_required = cint(bool(dn_required))

		already_delivered_rows = [d.delivery_note_item for d in self.items if d.delivery_note_item]
		deliverable_by_dn_rows = [d.name for d in self.items if not d.delivery_note_item]

		for d in self.items:
			if (self.update_stock or d.get("asset")) and self.docstatus == 1:
				out.delivered_qty_map[d.name] = flt(d.qty)

		if already_delivered_rows and not self.update_stock:
			delivery_note_qty = frappe.db.sql("""
				select i.name, i.qty
				from `tabDelivery Note Item` i
				inner join `tabDelivery Note` p on p.name = i.parent
				where p.docstatus = 1 and i.name in %s
			""", [already_delivered_rows])

			for delivery_note_item, delivered_qty in delivery_note_qty:
				for d in self.items:
					if d.delivery_note_item == delivery_note_item:
						out.delivered_qty_map[d.name] = delivered_qty

		if deliverable_by_dn_rows and not self.update_stock and self.docstatus == 1:
			delivery_note_qty = frappe.db.sql("""
				select i.sales_invoice_item, sum(i.qty)
				from `tabDelivery Note Item` i
				inner join `tabDelivery Note` p on p.name = i.parent
				where p.docstatus = 1 and i.sales_invoice_item in %s
				group by i.sales_invoice_item
			""", [deliverable_by_dn_rows])

			for sales_invoice_item, delivered_qty in delivery_note_qty:
				out.delivered_qty_map[sales_invoice_item] = delivered_qty

		return out

	def get_returned_status_data(self):
		out = frappe._dict()
		out.returned_qty_map = {}
		out.returned_amount_map = {}

		row_names = [d.name for d in self.items]
		if self.docstatus == 1 and row_names:
			# returns can be in another UOM, so convert their stock qty to the UOM of the returned row
			returned_with_sales_invoice = frappe.db.sql("""
				select i.sales_invoice_item,
					-1 * sum(i.stock_qty / o.conversion_factor) as qty,
					-1 * sum(i.base_net_amount) as base_net_amount
				from `tabSales Invoice Item` i
				inner join `tabSales Invoice` p on p.name = i.parent
				inner join `tabSales Invoice Item` o on o.name = i.sales_invoice_item
				where p.docstatus = 1 and p.is_return = 1 and (p.update_stock = 1 or p.reopen_order = 1)
					and i.sales_invoice_item in %s
				group by i.sales_invoice_item
			""", [row_names], as_dict=1)

			for d in returned_with_sales_invoice:
				out.returned_qty_map[d.sales_invoice_item] = d.qty
				out.returned_amount_map[d.sales_invoice_item] = d.base_net_amount

		return out

	def validate_delivered_qty(self, from_doctype=None, row_names=None):
		items_without_delivery_note = [d for d in self.items if not d.delivery_note]
		self.validate_completed_qty("delivered_qty", "qty", items_without_delivery_note,
			allowance_type=None, from_doctype=from_doctype, row_names=row_names)

	def validate_returned_qty(self, from_doctype=None, row_names=None):
		self.validate_completed_qty("returned_qty", "qty", self.items,
			allowance_type=None, from_doctype=from_doctype, row_names=row_names)

	def set_outstanding_amount(self, update=False, update_modified=True):
		receivable_accounts = [self.debit_to] + get_invoice_discounting_receivable_accounts(self.name)
		party_type, party, _party_name = self.get_billing_party()

		self.outstanding_amount = get_balance_on_voucher(self.doctype, self.name, party_type, party, receivable_accounts)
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
				# To Deliver
				if self.delivery_status == "To Deliver":
					self.status = "To Deliver"

				# Positive Outstanding
				elif outstanding_amount > 0:
					if due_date < today:
						self.status = "Overdue"
					else:
						self.status = "Unpaid"

				# Negative Outstanding
				elif outstanding_amount < 0:
					self.status = "Credit Note Issued"

				# Zero Outstanding
				else:
					if self.is_return:
						self.status = "Return"
					elif frappe.db.get_value("Sales Invoice", {"is_return": 1, "return_against": self.name, "docstatus": 1}):
						self.status = "Credit Note Issued"
					else:
						self.status = "Paid"

			# Draft
			else:
				self.status = "Draft"

		self.add_status_comment(previous_status)

		if update:
			self.db_set("status", self.status, update_modified=update_modified)

	def validate_fixed_asset(self):
		for d in self.get("items"):
			if not d.is_fixed_asset or not d.meta.get_field("asset"):
				continue

			if not d.asset:
				frappe.throw(
					_("Row #{0}: You must select an Asset for Item {1}").format(d.idx, frappe.bold(d.item_code)),
					title=_("Missing Asset"),
				)

			# a row sells one asset
			if abs(flt(d.qty)) != 1:
				frappe.throw(_("Row #{0}: Qty must be 1 to sell Asset {1}").format(d.idx, d.asset))

			if self.doctype != "Sales Invoice" or self.docstatus != 1:
				continue

			if self.update_stock:
				frappe.throw(_("'Update Stock' cannot be checked for fixed asset sale"))

			asset = frappe.get_doc("Asset", d.asset)
			if self.is_return:
				self.validate_asset_return(d, asset)
			else:
				self.validate_asset_sale(d, asset)

	def validate_asset_sale(self, row, asset):
		if asset.docstatus != 1:
			frappe.throw(_("Row #{0}: Asset {1} must be submitted").format(row.idx, row.asset))

		if asset.status in ("Scrapped", "Cancelled", "Sold"):
			frappe.throw(_("Row #{0}: Asset {1} cannot be submitted, it is already {2}").format(
				row.idx, row.asset, asset.status,
			))

		last_depreciation_date = get_last_depreciation_date(row.asset)
		if last_depreciation_date and getdate(self.posting_date) < getdate(last_depreciation_date):
			frappe.throw(_("Row #{0}: Asset {1} cannot be sold before its last depreciation entry dated {2}").format(
				row.idx, row.asset, frappe.format(last_depreciation_date, "Date"),
			))

	def validate_asset_return(self, row, asset):
		if not self.return_against:
			frappe.throw(_("Row #{0}: Return Against is required to return Asset {1}").format(row.idx, row.asset))

		if asset.status != "Sold":
			frappe.throw(_("Row #{0}: Asset {1} cannot be returned, it is {2}").format(row.idx, row.asset, asset.status))

		if not frappe.db.exists("Sales Invoice Item", {"parent": self.return_against, "asset": row.asset}):
			frappe.throw(_("Row #{0}: Asset {1} was not sold by Sales Invoice {2}").format(
				row.idx, row.asset, self.return_against,
			))

	def depreciate_sold_assets(self):
		if self.is_return:
			return

		for d in self.get("items"):
			if d.is_fixed_asset and d.get("asset"):
				depreciate_asset_on_disposal(frappe.get_doc("Asset", d.asset), self.posting_date)

	def reverse_depreciation_of_sold_assets(self):
		if self.is_return:
			return

		for d in self.get("items"):
			if d.is_fixed_asset and d.get("asset"):
				reverse_depreciation_on_disposal(d.asset, self.posting_date)

	def regain_returned_assets(self):
		if not self.is_return:
			return

		for d in self.get("items"):
			if d.is_fixed_asset and d.get("asset"):
				asset = frappe.get_doc("Asset", d.asset)
				asset.db_set("disposal_date", None)
				book_depreciation_due_on_return(asset, self.posting_date)

	def validate_returned_assets_on_cancel(self):
		if not self.is_return:
			return

		for d in self.get("items"):
			if not d.is_fixed_asset or not d.get("asset"):
				continue

			asset = frappe.get_doc("Asset", d.asset)
			if asset.status in ("Sold", "Scrapped"):
				frappe.throw(_("Row #{0}: Asset {1} is {2} since this return, cancel that first").format(
					d.idx, d.asset, asset.status,
				))

			last_depreciation_date = get_last_depreciation_date(d.asset)
			if last_depreciation_date and getdate(last_depreciation_date) > getdate(self.posting_date):
				frappe.throw(_("Row #{0}: Asset {1} has depreciation booked after this return, up to {2}. "
					"Cancel those depreciation entries first.").format(
					d.idx, d.asset, frappe.format(last_depreciation_date, "Date"),
				))

			value_adjustment = frappe.db.get_value("Asset Value Adjustment", {
				"asset": d.asset,
				"docstatus": 1,
				"date": (">=", self.posting_date),
			})
			if value_adjustment:
				frappe.throw(_("Row #{0}: Asset {1} has Asset Value Adjustment {2} after this return, cancel it first").format(
					d.idx, d.asset, value_adjustment,
				))

	def reverse_regain_of_returned_assets(self):
		if not self.is_return:
			return

		sale_date = frappe.db.get_value("Sales Invoice", self.return_against, "posting_date")
		for d in self.get("items"):
			if not d.is_fixed_asset or not d.get("asset"):
				continue

			asset = frappe.get_doc("Asset", d.asset)
			reverse_depreciation_due_on_return(asset, sale_date, self.posting_date)
			asset.reload()
			asset.db_set("disposal_date", sale_date)
			asset.set_status()

	def validate_pos_payments(self):
		if not self.is_pos:
			self.payments = []
			return

		for d in self.payments:
			if not self.is_return:
				if flt(d.amount) < 0:
					frappe.throw(_("Row #{0} (Payment Table): Amount must be positive").format(d.idx))
			else:
				if flt(d.amount) > 0:
					frappe.throw(_("Row #{0} (Payment Table): Amount must be negative for credit note").format(d.idx))

			if flt(d.amount):
				mode = frappe.get_cached_doc("Mode of Payment", d.mode_of_payment) if d.mode_of_payment else frappe._dict()
				if not d.reference_no and mode.reference_no_mandatory:
					frappe.throw(_("Row #{0} (Payment Table): Reference No is mandatory for Mode of Payment {1}").format(
						d.idx, frappe.bold(d.mode_of_payment),
					))

				if not d.card_type and d.type == "Card" and mode.card_type_mandatory:
					frappe.throw(_("Row #{0} (Payment Table): Card Type is mandatory for Mode of Payment {1}").format(
						d.idx, frappe.bold(d.mode_of_payment),
					))

				if not d.party_bank and d.type in ("Bank", "Cheque") and mode.party_bank_mandatory:
					frappe.throw(_("Row #{0} (Payment Table): Customer Bank Name is mandatory for Mode of Payment {1}").format(
						d.idx, frappe.bold(d.mode_of_payment),
					))

		cash_rows = [d for d in self.payments if d.type == "Cash"]
		if len(cash_rows) > 1:
			frappe.throw(_("There can only be one Mode of Payment of type 'Cash'."))

	def validate_pos_payments_on_submit(self):
		if not self.is_pos:
			return

		# Validate total paid amount zero
		if (
			flt(self.get_payable_amount(), self.precision("grand_total"))
			and not flt(self.paid_amount)
		):
			frappe.throw(_("Paid Amount cannot be zero for POS Invoice"))

		# Validate total return payment amount
		if self.is_return:
			total_amount_in_payments = 0
			for payment in self.payments:
				total_amount_in_payments += payment.amount

			total_amount_in_payments += self.write_off_amount

			invoice_total = self.rounded_total or self.grand_total
			if flt(total_amount_in_payments, self.precision("grand_total")) < invoice_total:
				frappe.throw(_("Total payments amount can't be greater than {0}").format(
					frappe.format(-invoice_total, df=self.meta.get_field("paid_amount"), doc=self),
				))

		# Remove zero amount rows
		to_remove = []
		for d in self.payments:
			if flt(d.amount):
				continue
			if d.type == "Cash" and self.base_change_amount:
				continue

			to_remove.append(d)

		for d in to_remove:
			self.remove(d)

		for i, d in enumerate(self.payments):
			d.idx = i + 1

		# Validate missing accounts
		for d in self.payments:
			if not d.account:
				frappe.throw(_("Please configure account for Mode of Payment {0}").format(d.mode_of_payment))

		# Set missing reference date
		for d in self.payments:
			if flt(d.amount):
				mode = frappe.get_cached_doc("Mode of Payment", d.mode_of_payment) if d.mode_of_payment else frappe._dict()
				if not d.reference_date and mode.reference_date_mandatory:
					d.reference_date = self.posting_date

	def validate_tax_id_mandatory(self):
		if self.get("tax_id") or self.get("tax_cnic") or self.get("tax_strn") or not self.get("has_stin") or self.is_opening == "Yes":
			return

		validation = frappe.get_cached_value("Accounts Settings", None, "validate_sales_invoice_tax_id")
		if validation == "Mandatory for Company":
			if frappe.get_cached_value("Customer", self.bill_to or self.customer, "customer_type") == "Individual":
				return

		if validation and (not frappe.get_cached_value("Customer", self.bill_to or self.customer, "tax_id_non_mandatory")):
			frappe.throw(_("Customer {0} or Identification Number is mandatory for Sales Tax Invoice").format(_("Tax ID")))

	def check_credit_limit(self):
		from erpnext.selling.doctype.customer.customer import check_credit_limit

		bypass_credit_limit_check_at_sales_order = frappe.db.get_value("Customer Credit Limit",
			filters={"parent": self.bill_to, "parenttype": "Customer", "company": self.company},
			fieldname=["bypass_credit_limit_check"])

		check_credit_limit(self.bill_to, self.company, bypass_credit_limit_check_at_sales_order)

	@frappe.whitelist()
	def set_missing_values(self, for_validate: bool | None = False):
		self.set_pos_fields(for_validate)
		set_account_for_mode_of_payment(self, force=True)

		if self.bill_multiple_projects:
			self.project = None
		else:
			for d in self.get("items"):
				d.project = self.project

		if not self.due_date and self.customer:
			# The payment terms of the party billed, as in the party details
			billing_party_type, billing_party, _billing_party_name = self.get_billing_party()
			self.due_date = get_due_date(
				self.posting_date, delivery_date=self.get("delivery_date"),
				party_type=billing_party_type, party=billing_party,
				payment_terms_template=self.payment_terms_template,
				company=self.company,
			)

		if self.is_new() and not for_validate:
			# set null so it will be set based on customer details
			self.is_goodwill_invoice = None

		super().set_missing_values(for_validate)
		self.set_skip_delivery_note_for_transaction()
		self.set_goodwill_invoicing_details()

	def set_missing_item_details_for_row(self, item, for_validate=False, skip_pricing_rules=False, parent_dict=None):
		super().set_missing_item_details_for_row(
			item,
			for_validate=for_validate,
			skip_pricing_rules=skip_pricing_rules,
			parent_dict=parent_dict,
		)
		self.set_skip_delivery_note_for_row(item)

	def set_goodwill_invoicing_details(self):
		if self.is_goodwill_invoice:
			bill_to = self.bill_to or self.customer
			account_details = get_goodwill_account_details(bill_to, self.company)
			if account_details.account:
				self.write_off_account = account_details.account
			if account_details.cost_center:
				self.write_off_cost_center = account_details.cost_center

	def postprocess_after_mapping(self, reset_taxes=False):
		self.set_party_account(force=True)
		self.set_missing_values()
		self.sort_items()
		self.set_po_nos()
		self.update_bundled_items_list()

		if reset_taxes:
			self.reset_taxes_and_charges()
		else:
			self.set_taxes_and_charges()

		self.calculate_taxes_and_totals()
		self.set_payment_schedule()
		self.set_due_date()

	def update_time_sheet(self, sales_invoice):
		for d in self.timesheets:
			if d.time_sheet:
				timesheet = frappe.get_doc("Timesheet", d.time_sheet)
				self.update_time_sheet_detail(timesheet, d, sales_invoice)
				timesheet.calculate_totals()
				timesheet.calculate_percentage_billed()
				timesheet.flags.ignore_validate_update_after_submit = True
				timesheet.set_status()
				timesheet.save()

	def update_time_sheet_detail(self, timesheet, args, sales_invoice):
		for data in timesheet.time_logs:
			if (self.project and args.timesheet_detail == data.name) or \
				(not self.project and not data.sales_invoice) or \
				(not sales_invoice and data.sales_invoice == self.name):
				data.sales_invoice = sales_invoice

	def validate_stin(self):
		if not self.has_stin:
			self.stin = 0

		if self.amended_from:
			prev_stin = frappe.db.get_value(self.doctype, self.amended_from, "stin")
			if prev_stin and self.stin != prev_stin:
				frappe.throw(_("Tax Invoice Number must be the same as the cancelled document {0}").format(self.amended_from))

	def validate_time_sheets_are_submitted(self):
		for data in self.timesheets:
			if data.time_sheet:
				status = frappe.db.get_value("Timesheet", data.time_sheet, "status")
				if status not in ["Submitted", "Payslip"]:
					frappe.throw(_("Timesheet {0} is already completed or cancelled").format(data.time_sheet))

	def set_pos_fields(self, for_validate=False):
		"""Set retail related fields from POS Profiles"""
		self.set_cashier()
		if not cint(self.is_pos):
			self.pos_profile = None
			return

		pos_profile = self.get("pos_profile")
		if not pos_profile:
			pos_profile = get_pos_profile(company=self.company, branch=self.get("branch"), user=self.cashier)
			self.pos_profile = pos_profile

		self.validate_pos_is_open(throw=False)

		pos = frappe.get_cached_doc("POS Profile", self.pos_profile) if self.pos_profile else frappe._dict()

		if not for_validate and not self.is_return:
			update_multi_mode_option(self, pos)

		if not self.account_for_change_amount:
			self.account_for_change_amount = frappe.get_cached_value("Company", self.company, "default_cash_account")

		if pos:
			force_fields = [
				"tax_category", "company_address", "selling_price_list",
				"write_off_cost_center", "branch",
			]
			missing_fields = [
				"customer", "territory", "currency", "letter_head", "tc_name",
				"company", "select_print_heading", "taxes_and_charges",
				"apply_discount_on", "cost_center", "write_off_account",
			]

			for fieldname in force_fields:
				if pos.get(fieldname):
					self.set(fieldname, pos.get(fieldname))

			for fieldname in missing_fields:
				if pos.get(fieldname) and not self.get(fieldname):
					self.set(fieldname, pos.get(fieldname))

			# change account
			change_account = pos.till_account or pos.account_for_change_amount
			if change_account:
				self.account_for_change_amount = change_account

			# fetch terms
			if self.tc_name and not self.terms:
				self.set_terms_and_conditions()

			# fetch charges
			if self.taxes_and_charges and not len(self.get("taxes")):
				self.set_taxes_and_charges()

	def get_company_abbr(self):
		return frappe.db.sql("select abbr from tabCompany where name=%s", self.company)[0][0]

	def validate_with_previous_doc(self):
		sales_order_compare = [["currency", "="]]
		delivery_note_compare = [["company", "="], ["currency", "="]]

		if not self.get("bill_multiple_projects"):
			sales_order_compare += [["project", "="]]
			delivery_note_compare += [["project", "="]]

		if not self.get("claim_billing"):
			sales_order_compare += [["customer", "="]]
			delivery_note_compare += [["customer", "="]]

		super().validate_with_previous_doc({
			"Sales Order": {
				"ref_dn_field": "sales_order",
				"compare_fields": sales_order_compare,
			},
			"Sales Order Item": {
				"ref_dn_field": "sales_order_item",
				"compare_fields": [["item_code", "="], ["uom", "="], ["conversion_factor", "="]],
				"is_child_table": True,
				"allow_duplicate_prev_row_id": True,
			},
			"Delivery Note": {
				"ref_dn_field": "delivery_note",
				"compare_fields": delivery_note_compare,
			},
			"Delivery Note Item": {
				"ref_dn_field": "delivery_note_item",
				"compare_fields": [["item_code", "="], ["uom", "="], ["conversion_factor", "="], ["warehouse", "="],
					["batch_no", "="], ["vehicle", "="]],
				"is_child_table": True,
				"allow_duplicate_prev_row_id": True,
			},
			"Quotation": {
				"ref_dn_field": "quotation",
				"compare_fields": [["company", "="]],
			},
			"Packing Slip Item": {
				"ref_dn_field": "packing_slip_item",
				"compare_fields": [["item_code", "="], ["uom", "="], ["conversion_factor", "="],
					["batch_no", "="], ["serial_no", "="], ["net_weight_per_unit", "="]],
				"is_child_table": True,
				"allow_duplicate_prev_row_id": True,
			},
		})

		self.validate_packing_slips()

		if not self.get("project"):
			super().validate_with_previous_doc({
				"Delivery Note": {
					"ref_dn_field": "delivery_note",
					"compare_fields": [["project", "="]],
					"is_child_table": True,
					"allow_duplicate_prev_row_id": True,
				},
				"Sales Order": {
					"ref_dn_field": "sales_order",
					"compare_fields": [["project", "="]],
					"is_child_table": True,
					"allow_duplicate_prev_row_id": True,
				},
			})

		if not self.is_return and cint(frappe.get_cached_value("Selling Settings", None, "maintain_same_sales_rate")):
			self.validate_rate_with_reference_doc([
				["Sales Order", "sales_order", "sales_order_item"],
				["Delivery Note", "delivery_note", "delivery_note_item"],
			])

	def validate_return_against(self, against_doc):
		return_against_label = self.meta.get_label("return_against")

		return_party_type, return_party, _return_party_name = self.get_billing_party()
		against_party_type, against_party, _return_party_name = against_doc.get_billing_party()
		if (return_party_type, return_party) != (against_party_type, against_party):
			frappe.throw(_("Billing {0} must be same as {1} {2} ({3})").format(
				against_party_type, return_against_label, against_doc.name, frappe.bold(against_party),
			))

		if self.debit_to != against_doc.debit_to:
			frappe.throw(_("Debit To Account must be same as {0} {1} ({2})").format(
				return_against_label, against_doc.name, frappe.bold(against_doc.debit_to),
			))

	def validate_goodwill_invoicing(self):
		if self.is_goodwill_invoice:
			bill_to = self.bill_to or self.customer
			is_goodwill_customer = cint(frappe.get_cached_value("Customer", bill_to, "is_goodwill_customer"))
			if not is_goodwill_customer:
				frappe.throw(_("{0} is not enabled for Goodwill Invoicing").format(
					frappe.get_desk_link("Customer", bill_to),
				))

	def set_against_income_account(self):
		"""Set against account for debit to account"""
		against_acc = []
		for d in self.get("items"):
			if d.income_account and d.income_account not in against_acc:
				against_acc.append(d.income_account)
		self.against_income_account = ", ".join(against_acc)

	def validate_order_required(self):
		"""check in manage account if sales order / delivery note required or not."""
		if self.is_return:
			return

		so_required = frappe.get_cached_value("Selling Settings", None, "so_required") or "No"
		dn_required = frappe.get_cached_value("Selling Settings", None, "dn_required") or "No"

		if so_required and frappe.get_cached_value("Customer", self.customer, "so_not_required"):
			so_required = "No"
		if dn_required and frappe.get_cached_value("Customer", self.customer, "dn_not_required"):
			dn_required = "No"

		if self.get("transaction_type"):
			tt_so_required = frappe.get_cached_value("Transaction Type", self.get("transaction_type"), "so_required")
			tt_dn_required = frappe.get_cached_value("Transaction Type", self.get("transaction_type"), "dn_required")
			if tt_so_required:
				so_required = tt_so_required
			if tt_dn_required:
				dn_required = tt_dn_required

		if so_required == "No" and dn_required == "No":
			return

		for d in self.get("items"):
			if not d.item_code:
				continue

			if so_required == "Yes" and not d.get("sales_order") and not self.get("is_pos"):
				frappe.throw(_("Row #{0}: Sales Order is mandatory for Item {1}").format(d.idx, d.item_code))

			is_stock_item = frappe.get_cached_value("Item", d.item_code, "is_stock_item")
			skip_dn_check = self.get("is_pos") and self.get("update_stock")
			if is_stock_item and not skip_dn_check:
				if dn_required == "Yes" and not d.get("delivery_note"):
					frappe.throw(_("Row #{0}: Delivery Note is mandatory for Item {1}").format(d.idx, d.item_code))
				if dn_required == "Either Delivery Note or Sales Order" and not d.get("delivery_note") and not d.get("sales_order"):
					frappe.throw(_("Row #{0}: Delivery Note or Sales Order is mandatory for Item {1}").format(d.idx, d.item_code))

	def validate_item_code(self):
		for d in self.get("items"):
			if not d.item_code and self.is_opening != "Yes":
				frappe.msgprint(_("Item Code required at Row No {0}").format(d.idx), raise_exception=True)

	def validate_warehouse(self):
		if self.update_stock:
			self.validate_warehouse_mandatory()

		super().validate_warehouse()

	def validate_delivery_note_if_update_stock(self):
		if not cint(self.is_return) and cint(self.update_stock):
			for d in self.get("items"):
				if d.delivery_note:
					frappe.msgprint(_("Stock cannot be updated against Delivery Note {0}").format(d.delivery_note), raise_exception=1)

	def validate_update_stock_mandatory(self):
		from erpnext.stock.get_item_details import item_is_product_bundle_with_stock_item

		if cint(self.update_stock):
			return
		if self.is_return:
			return
		if cint(frappe.get_cached_value("Accounts Settings", None, "allow_invoicing_without_updating_stock")):
			return

		sinv_first = frappe.get_cached_value("Selling Settings", None, "dn_required") == "Required after Sales Invoice"
		if self.get("transaction_type"):
			tt_dn_required = frappe.get_cached_value("Transaction Type", self.get("transaction_type"), "dn_required")
			if tt_dn_required:
				sinv_first = tt_dn_required == "Required after Sales Invoice"

		if sinv_first:
			return

		for d in self.items:
			if d.item_code and not d.delivery_note:
				is_stock_item = frappe.get_cached_value("Item", d.item_code, "is_stock_item")\
					or item_is_product_bundle_with_stock_item(d.item_code)
				if is_stock_item:
					if not d.sales_order_item or not frappe.db.get_value("Sales Order Item", d.sales_order_item, "skip_delivery_note"):
						frappe.throw(_("'Update Stock' must be enabled for stock items if Sales Invoice is not against Delivery Note"))

	def validate_write_off_account(self):
		if flt(self.write_off_amount) and not self.write_off_account:
			self.write_off_account = frappe.get_cached_value("Company", self.company, "write_off_account")

		if flt(self.write_off_amount) and not self.write_off_account:
			frappe.msgprint(_("Please enter Write Off Account"), raise_exception=1)

	def validate_account_for_change_amount(self):
		if flt(self.change_amount) and not self.account_for_change_amount:
			frappe.msgprint(_("Please enter Account for Change Amount"), raise_exception=1)

	def validate_c_form(self):
		""" Blank C-form no if C-form applicable marked as 'No'"""
		if self.amended_from and self.c_form_applicable == "No" and self.c_form_no:
			frappe.db.sql("""delete from `tabC-Form Invoice Detail` where invoice_no = %s
					and parent = %s""", (self.amended_from, self.c_form_no))

			self.db_set("c_form_no", "")

	def validate_c_form_on_cancel(self):
		""" Display message if C-Form no exists on cancellation of Sales Invoice"""
		if self.c_form_applicable == "Yes" and self.c_form_no:
			frappe.msgprint(_("Please remove this Invoice {0} from C-Form {1}")
				.format(self.name, self.c_form_no), raise_exception=1)

	def validate_dropship_item(self):
		for item in self.items:
			if item.sales_order:
				if frappe.db.get_value("Sales Order Item", item.sales_order_item, "delivered_by_supplier"):
					frappe.throw(_("Could not update stock, invoice contains drop shipping item."))

	def update_current_stock(self):
		for d in self.get("items"):
			if d.item_code and d.warehouse:
				bin = frappe.db.sql("select actual_qty from `tabBin` where item_code = %s and warehouse = %s", (d.item_code, d.warehouse), as_dict=1)
				d.actual_qty = (bin and flt(bin[0]["actual_qty"])) or 0

		for d in self.get("bundled_items"):
			bin = frappe.db.sql("select actual_qty, projected_qty from `tabBin` where item_code =	%s and warehouse = %s", (d.item_code, d.warehouse), as_dict=1)
			d.actual_qty = (bin and flt(bin[0]["actual_qty"])) or 0
			d.projected_qty = (bin and flt(bin[0]["projected_qty"])) or 0

	def update_bundled_items_list(self):
		if cint(self.update_stock):
			make_bundled_item_list(self)
		else:
			self.set("bundled_items", [])

	def set_delivery_date(self):
		if not self.meta.has_field("delivery_date"):
			return

		if not self.get("delivery_date"):
			self.delivery_date = self.posting_date

	def set_billing_hours_and_amount(self):
		if not self.project:
			for timesheet in self.timesheets:
				ts_doc = frappe.get_doc("Timesheet", timesheet.time_sheet)
				if not timesheet.billing_hours and ts_doc.total_billable_hours:
					timesheet.billing_hours = ts_doc.total_billable_hours

				if not timesheet.billing_amount and ts_doc.total_billable_amount:
					timesheet.billing_amount = ts_doc.total_billable_amount

	def update_timesheet_billing_for_project(self):
		if not self.timesheets and self.project:
			self.add_timesheet_data()
		else:
			self.calculate_billing_amount_for_timesheet()

	@frappe.whitelist()
	def add_timesheet_data_for_form(self):
		# frappe only checks read before a doc method, and an unsaved form can name any project
		check_form_permission(self.doctype)

		return self.add_timesheet_data()

	def add_timesheet_data(self):
		self.set("timesheets", [])
		if self.project:
			for d in get_projectwise_timesheet_data(self.project):
				self.append("timesheets", {
						"time_sheet": d.timesheet,
						"timesheet_detail": d.name,
						"billing_hours": d.billing_hours,
						"billing_amount": d.billing_amount,
					})

			self.calculate_billing_amount_for_timesheet()

	def calculate_billing_amount_for_timesheet(self):
		total_billing_amount = 0.0
		for data in self.timesheets:
			if data.billing_amount:
				total_billing_amount += data.billing_amount

		self.total_billing_amount = total_billing_amount

	def set_income_account_for_fixed_assets(self):
		disposal_account = depreciation_cost_center = None
		for d in self.get("items"):
			if d.is_fixed_asset:
				if not disposal_account:
					disposal_account, depreciation_cost_center = get_disposal_account_and_cost_center(self.company)

				d.income_account = disposal_account
				if not d.cost_center:
					d.cost_center = depreciation_cost_center

	def set_unbilled_stock_account(self):
		bill_to = self.get("bill_to") or self.get("customer")

		if self.update_stock:
			for d in self.get("items"):
				d.unbilled_stock_account = None
		else:
			delivery_note_items = list(set([d.delivery_note_item for d in self.get("items") if d.delivery_note_item]))
			unbilled_stock_account_map = {}
			if delivery_note_items:
				dn_data = frappe.db.sql("""
					select i.name, i.unbilled_stock_account, dn.is_return, i.claim_customer
					from `tabDelivery Note Item` i
					inner join `tabDelivery Note` dn on dn.name = i.parent
					where i.name in %s
				""", [delivery_note_items], as_dict=1)

				for dn_row_data in dn_data:
					unbilled_stock_account_map[dn_row_data.name] = dn_row_data

			for d in self.get("items"):
				if d.delivery_note_item:
					dn_row_data = unbilled_stock_account_map.get(d.delivery_note_item, {})

					if self.is_return and not self.reopen_order and not dn_row_data.get("is_return"):
						d.unbilled_stock_account = None
					elif dn_row_data.claim_customer and dn_row_data.claim_customer != bill_to:
						d.unbilled_stock_account = None
					elif self.depreciation_type == "Depreciation Amount Only" and not d.ignore_depreciation:
						d.unbilled_stock_account = None
					else:
						d.unbilled_stock_account = dn_row_data.get("unbilled_stock_account")
				else:
					d.unbilled_stock_account = None

	def make_gl_entries(self, gl_entries=None, repost_future_gle=True, from_repost=False):
		auto_accounting_for_stock = erpnext.is_perpetual_inventory_enabled(self.company)
		if not gl_entries:
			gl_entries = self.get_gl_entries()

		if gl_entries:
			from erpnext.accounts.general_ledger import make_gl_entries

			make_gl_entries(gl_entries, cancel=(self.docstatus == 2), merge_entries=False, from_repost=from_repost)

			if (repost_future_gle or self.flags.repost_future_gle) and cint(self.update_stock) and cint(auto_accounting_for_stock):
				update_gl_entries_for_reposted_stock_vouchers((self.doctype, self.name))
		elif self.docstatus == 2 and cint(self.update_stock) \
			and cint(auto_accounting_for_stock):
				from erpnext.accounts.general_ledger import delete_gl_entries
				delete_gl_entries(voucher_type=self.doctype, voucher_no=self.name)

	def get_gl_entries(self):
		from erpnext.accounts.general_ledger import merge_similar_entries

		gl_entries = []

		self.make_customer_gl_entry(gl_entries)
		self.make_item_gl_entries(gl_entries)
		self.make_unbilled_stock_gl_entries(gl_entries)
		self.make_tax_gl_entries(gl_entries)

		# merge gl entries before adding pos entries
		gl_entries = merge_similar_entries(gl_entries)

		self.make_advance_reversal_gl_entries(gl_entries)
		self.make_prepaid_deferred_revenue_gl_entry(gl_entries)
		self.make_loyalty_point_redemption_gle(gl_entries)
		self.make_pos_gl_entries(gl_entries)
		self.make_gle_for_change_amount(gl_entries)

		self.make_write_off_gl_entry(gl_entries)
		self.make_gle_for_rounding_adjustment(gl_entries)

		return gl_entries

	def make_customer_gl_entry(self, gl_entries):
		grand_total = self.rounded_total or self.grand_total

		if grand_total:
			billing_party_type, billing_party, _billing_party_name = self.get_billing_party()

			# Didnot use base_grand_total to book rounding loss gle
			grand_total_in_company_currency = flt(grand_total * self.conversion_rate,
				self.precision("grand_total"))

			gl_entries.append(
				self.get_gl_dict({
					"account": self.debit_to,
					"party_type": billing_party_type,
					"party": billing_party,
					"against": self.against_income_account,
					"debit": grand_total_in_company_currency,
					"debit_in_account_currency": grand_total_in_company_currency
						if self.party_account_currency == self.company_currency else grand_total,
					"against_voucher": self.return_against if cint(self.is_return) and self.return_against else None,
					"against_voucher_type": self.doctype if cint(self.is_return) and self.return_against else None,
					"cost_center": self.cost_center,
					"project": self.project,
				}, self.party_account_currency, item=self),
			)

	def make_item_gl_entries(self, gl_entries):
		_billing_party_type, billing_party, billing_party_name = self.get_billing_party()

		# income account gl entries
		for item in self.get("items"):
			if item.is_fixed_asset:
				asset = frappe.get_doc("Asset", item.asset)

				if (len(asset.finance_books) > 1 and not item.finance_book
					and asset.finance_books[0].finance_book):
					frappe.throw(_("Select finance book for the item {0} at row {1}")
						.format(item.item_code, item.idx))

				if self.is_return:
					fixed_asset_gl_entries = get_gl_entries_on_asset_regain(asset,
						abs(flt(item.base_net_amount)), item.finance_book)
				else:
					fixed_asset_gl_entries = get_gl_entries_on_asset_disposal(asset,
						item.base_net_amount, item.finance_book)

				for gle in fixed_asset_gl_entries:
					gle["against"] = billing_party_name or billing_party
					gl_entries.append(self.get_gl_dict(gle, item=item))

				if not self.is_return:
					asset.db_set("disposal_date", self.posting_date if self.docstatus == 1 else None)
					asset.set_status("Sold" if self.docstatus == 1 else None)
			else:
				income_account = item.income_account
				discount_account = item.get("discount_account")
				if item.enable_deferred_revenue and not self.is_return:
					income_account = item.deferred_revenue_account
					discount_account = None

				income_account_currency = get_account_currency(income_account)
				discount_account_currency = get_account_currency(discount_account)

				if discount_account and flt(item.total_discount):
					# discount accounting
					discount_amount = flt(
						item.tax_exclusive_amount_before_discount - item.net_amount,
						item.precision("net_amount"),
					)
					base_discount_amount = flt(
						item.base_tax_exclusive_amount_before_discount - item.base_net_amount,
						item.precision("base_net_amount"),
					)

					income_amount = flt(item.tax_exclusive_amount_before_discount, item.precision("net_amount"))
					base_income_amount = flt(item.base_tax_exclusive_amount_before_discount, item.precision("base_net_amount"))
				else:
					# no discount accounting
					discount_amount = 0
					base_discount_amount = 0

					income_amount = flt(item.net_amount, item.precision("net_amount"))
					base_income_amount = flt(item.base_net_amount, item.precision("base_net_amount"))

				if income_amount:
					gl_entries.append(
						self.get_gl_dict({
							"account": income_account,
							"against": billing_party_name or billing_party,
							"credit": base_income_amount,
							"credit_in_account_currency": base_income_amount if income_account_currency == self.company_currency else income_amount,
							"cost_center": item.cost_center or self.cost_center,
							"project": item.get("project") or self.project,
						}, income_account_currency, item=item),
					)

				if discount_amount:
					gl_entries.append(
						self.get_gl_dict({
							"account": discount_account,
							"against": billing_party_name or billing_party,
							"debit": base_discount_amount,
							"debit_in_account_currency": base_discount_amount if discount_account_currency == self.company_currency else discount_amount,
							"cost_center": item.cost_center or self.cost_center,
							"project": item.get("project") or self.project,
						}, discount_account_currency, item=item),
					)

				if item.is_prepaid_deferred_revenue and item.net_amount:
					deferred_revenue_account = item.deferred_revenue_account
					if not deferred_revenue_account:
						frappe.throw(_("Deferred Revenue Account is mandatory for Prepaid Deferred Revenue Item {0} at Row {1}").format(
							item.item_code, item.idx,
						))

					deferred_revenue_account_currency = get_account_currency(deferred_revenue_account)
					gl_entries.append(
						self.get_gl_dict({
							"account": deferred_revenue_account,
							"against": billing_party_name or billing_party,
							"debit": item.base_net_amount,
							"debit_in_account_currency": (
								item.base_net_amount
								if deferred_revenue_account_currency == self.company_currency
								else item.net_amount
							),
							"cost_center": item.cost_center or self.cost_center,
							"project": item.get("project") or self.project,
						}, deferred_revenue_account_currency, item=item),
					)

		# expense account gl entries
		if cint(self.update_stock) and \
			erpnext.is_perpetual_inventory_enabled(self.company):
			gl_entries += self.get_stock_ledger_gl_entries()

	def make_unbilled_stock_gl_entries(self, gl_entries):
		self.set_unbilled_stock_value(update=True)

		for item in self.get("items"):
			if not item.unbilled_stock_value:
				continue

			self.check_expense_account(item)

			gl_entries.append(
				self.get_gl_dict({
					"account": item.expense_account,
					"against": item.unbilled_stock_account,
					"debit": item.unbilled_stock_value,
					"cost_center": item.cost_center or self.cost_center,
					"project": item.get("project") or self.project,
				}, item=item),
			)

			gl_entries.append(
				self.get_gl_dict({
					"account": item.unbilled_stock_account,
					"against": item.expense_account,
					"credit": item.unbilled_stock_value,
					"cost_center": item.cost_center or self.cost_center,
					"project": item.get("project") or self.project,
				}, item=item),
			)

	def set_unbilled_stock_value(self, update=False, update_modified=False):
		delivery_note_items = list(set([d.delivery_note_item for d in self.get("items") if d.delivery_note_item and d.get("unbilled_stock_account")]))

		stock_ledger_entries = []
		delivered_qtys = {}
		if delivery_note_items:
			stock_ledger_entries = frappe.db.sql("""
				select voucher_detail_no, stock_value_difference, actual_qty
				from `tabStock Ledger Entry`
				where voucher_type = 'Delivery Note' and voucher_detail_no in %s
			""", [delivery_note_items], as_dict=True)

			delivered_qtys = dict(frappe.db.sql("""
				select name, qty
				from `tabDelivery Note Item`
				where name in %s
			""", [delivery_note_items]))

		sle_map = {}
		for sle in stock_ledger_entries:
			sle_map.setdefault(sle.get("voucher_detail_no"), 0)
			sle_map[sle.get("voucher_detail_no")] += -1 * sle.stock_value_difference

		for item in self.get("items"):
			item.unbilled_stock_value = 0
			if not item.get("unbilled_stock_account"):
				continue

			stock_value_difference = sle_map.get(item.delivery_note_item)
			if not stock_value_difference:
				continue

			delivered_qty = flt(delivered_qtys.get(item.delivery_note_item))
			if not delivered_qty:
				continue

			outgoing_rate = stock_value_difference / delivered_qty
			item.unbilled_stock_value = flt(outgoing_rate * flt(item.qty), 9)

		if update:
			for item in self.get("items"):
				item.db_set("unbilled_stock_value", item.unbilled_stock_value, update_modified=update_modified)

	def make_prepaid_deferred_revenue_gl_entry(self, gl_entries):
		if self.prepaid_deferred_revenue:
			billing_party_type, billing_party, _billing_party_name = self.get_billing_party()
			deferred_revenue_accounts = set([d.deferred_revenue_account for d in self.get("items") if d.deferred_revenue_account])
			base_prepaid_deferred_revenue = flt(self.prepaid_deferred_revenue) * flt(self.conversion_rate)

			gl_entries.append(
				self.get_gl_dict({
					"account": self.debit_to,
					"party_type": billing_party_type,
					"party": billing_party,
					"against": ", ".join(deferred_revenue_accounts),
					"credit": flt(base_prepaid_deferred_revenue, self.precision("grand_total")),
					"credit_in_account_currency": flt(self.prepaid_deferred_revenue, self.precision("grand_total")),
					"against_voucher": self.return_against if cint(self.is_return) and self.return_against else self.name,
					"against_voucher_type": self.doctype,
					"cost_center": self.cost_center,
					"project": self.project,
				}, self.party_account_currency, item=self),
			)

	def make_loyalty_point_redemption_gle(self, gl_entries):
		if cint(self.redeem_loyalty_points):
			billing_party_type, billing_party, billing_party_name = self.get_billing_party()

			gl_entries.append(
				self.get_gl_dict({
					"account": self.debit_to,
					"party_type": billing_party_type,
					"party": billing_party,
					"against": cstr(self.loyalty_redemption_account),
					"credit": self.loyalty_amount,
					"against_voucher": self.return_against if cint(self.is_return) else self.name,
					"against_voucher_type": self.doctype,
					"cost_center": self.cost_center,
				}, item=self),
			)
			gl_entries.append(
				self.get_gl_dict({
					"account": self.loyalty_redemption_account,
					"cost_center": self.cost_center or self.loyalty_redemption_cost_center,
					"against": billing_party_name or billing_party,
					"debit": self.loyalty_amount,
					"remark": "Loyalty Points redeemed by the customer",
				}, item=self),
			)

	def make_pos_gl_entries(self, gl_entries):
		if cint(self.is_pos):
			billing_party_type, billing_party, billing_party_name = self.get_billing_party()

			for payment_mode in self.payments:
				if payment_mode.amount:
					# POS, make payment entries
					gl_entries.append(
						self.get_gl_dict({
							"account": self.debit_to,
							"party_type": billing_party_type,
							"party": billing_party,
							"against": payment_mode.account,
							"credit": payment_mode.base_amount,
							"credit_in_account_currency": payment_mode.base_amount
								if self.party_account_currency == self.company_currency
								else payment_mode.amount,
							"against_voucher": self.return_against if cint(self.is_return) and self.return_against else self.name,
							"against_voucher_type": self.doctype,
							"cost_center": self.cost_center,
							"reference_no": payment_mode.reference_no,
							"reference_date": payment_mode.reference_date,
						}, self.party_account_currency, item=self),
					)

					payment_mode_account_currency = get_account_currency(payment_mode.account)
					gl_entries.append(
						self.get_gl_dict({
							"account": payment_mode.account,
							"against": billing_party_name or billing_party,
							"debit": payment_mode.base_amount,
							"debit_in_account_currency": payment_mode.base_amount
								if payment_mode_account_currency == self.company_currency
								else payment_mode.amount,
							"cost_center": self.cost_center,
							"reference_no": payment_mode.reference_no,
							"reference_date": payment_mode.reference_date,
						}, payment_mode_account_currency, item=self),
					)

	def make_gle_for_change_amount(self, gl_entries):
		if cint(self.is_pos) and self.change_amount:
			billing_party_type, billing_party, billing_party_name = self.get_billing_party()

			if self.account_for_change_amount:
				gl_entries.append(
					self.get_gl_dict({
						"account": self.debit_to,
						"party_type": billing_party_type,
						"party": billing_party,
						"against": self.account_for_change_amount,
						"debit": flt(self.base_change_amount),
						"debit_in_account_currency": flt(self.base_change_amount)
							if self.party_account_currency == self.company_currency else flt(self.change_amount),
						"against_voucher": self.return_against if cint(self.is_return) and self.return_against else self.name,
						"against_voucher_type": self.doctype,
						"cost_center": self.cost_center,
						"project": self.project,
					}, self.party_account_currency, item=self),
				)

				gl_entries.append(
					self.get_gl_dict({
						"account": self.account_for_change_amount,
						"against": billing_party_name or billing_party,
						"credit": self.base_change_amount,
						"cost_center": self.cost_center,
					}, item=self),
				)
			else:
				frappe.throw(_("Select change amount account"), title="Mandatory Field")

	def make_write_off_gl_entry(self, gl_entries):
		# write off entries, applicable if only pos
		if self.write_off_account and flt(self.write_off_amount, self.precision("write_off_amount")):
			billing_party_type, billing_party, billing_party_name = self.get_billing_party()

			write_off_account_currency = get_account_currency(self.write_off_account)
			default_cost_center = frappe.get_cached_value("Company", self.company, "cost_center")

			gl_entries.append(
				self.get_gl_dict({
					"account": self.debit_to,
					"party_type": billing_party_type,
					"party": billing_party,
					"against": self.write_off_account,
					"credit": flt(self.base_write_off_amount, self.precision("base_write_off_amount")),
					"credit_in_account_currency": (flt(self.base_write_off_amount,
						self.precision("base_write_off_amount")) if self.party_account_currency == self.company_currency
						else flt(self.write_off_amount, self.precision("write_off_amount"))),
					"against_voucher": self.return_against if cint(self.is_return) else self.name,
					"against_voucher_type": self.doctype,
					"cost_center": self.cost_center,
					"project": self.project,
				}, self.party_account_currency, item=self),
			)
			gl_entries.append(
				self.get_gl_dict({
					"account": self.write_off_account,
					"against": billing_party_name or billing_party,
					"debit": flt(self.base_write_off_amount, self.precision("base_write_off_amount")),
					"debit_in_account_currency": (flt(self.base_write_off_amount,
						self.precision("base_write_off_amount")) if write_off_account_currency == self.company_currency
						else flt(self.write_off_amount, self.precision("write_off_amount"))),
					"cost_center": self.cost_center or self.write_off_cost_center or default_cost_center,
				}, write_off_account_currency, item=self),
			)

	def on_recurring(self, reference_doc, auto_repeat_doc):
		for fieldname in ("c_form_applicable", "c_form_no", "write_off_amount"):
			self.set(fieldname, reference_doc.get(fieldname))

		self.due_date = None

	def update_serial_no(self, in_cancel=False):
		""" update Sales Invoice refrence in Serial No """
		invoice = None if (in_cancel or self.is_return) else self.name
		if in_cancel and self.is_return:
			invoice = self.return_against

		for item in self.items:
			if not item.serial_no:
				continue

			for serial_no in item.serial_no.split("\n"):
				if serial_no and frappe.db.get_value("Serial No", serial_no, "item_code") == item.item_code:
					frappe.db.set_value("Serial No", serial_no, "sales_invoice", invoice)

			if item.vehicle and item.is_vehicle:
				frappe.db.set_value("Vehicle", item.vehicle, "sales_invoice", invoice)

	def validate_serial_numbers(self):
		"""
			validate serial number agains Delivery Note and Sales Invoice
		"""
		self.set_serial_no_against_delivery_note()
		self.validate_serial_against_delivery_note()
		self.validate_serial_against_sales_invoice()

	def set_serial_no_against_delivery_note(self):
		for item in self.items:
			if item.serial_no and item.delivery_note and \
				item.qty != len(get_serial_nos(item.serial_no)):
				item.serial_no = get_delivery_note_serial_no(item.item_code, item.qty, item.delivery_note)

	def validate_serial_against_delivery_note(self):
		"""
			validate if the serial numbers in Sales Invoice Items are same as in
			Delivery Note Item
		"""

		for item in self.items:
			if not item.delivery_note or not item.delivery_note_item:
				continue

			serial_nos = frappe.db.get_value("Delivery Note Item", item.delivery_note_item, "serial_no") or ""
			dn_serial_nos = set(get_serial_nos(serial_nos))

			serial_nos = item.serial_no or ""
			si_serial_nos = set(get_serial_nos(serial_nos))

			if si_serial_nos - dn_serial_nos:
				frappe.throw(_("Serial Numbers in row {0} does not match with Delivery Note").format(item.idx))

			if item.serial_no and cint(item.qty) != len(si_serial_nos):
				frappe.throw(_("Row {0}: {1} Serial numbers required for Item {2}. You have provided {3}.").format(
					item.idx, item.qty, item.item_code, len(si_serial_nos)))

	def validate_serial_against_sales_invoice(self):
		""" check if serial number is already used in other sales invoice """
		for item in self.items:
			if not item.serial_no:
				continue

			for serial_no in item.serial_no.split("\n"):
				serial_no_details = frappe.db.get_value("Serial No", serial_no,
					["sales_invoice", "item_code"], as_dict=1)

				if not serial_no_details:
					continue

				if serial_no_details.sales_invoice and serial_no_details.item_code == item.item_code \
					and self.name != serial_no_details.sales_invoice:
					sales_invoice_company = frappe.db.get_value("Sales Invoice", serial_no_details.sales_invoice, "company")
					if sales_invoice_company == self.company:
						frappe.throw(_("Serial Number: {0} is already referenced in Sales Invoice: {1}"
							.format(serial_no, serial_no_details.sales_invoice)))

	# collection of the loyalty points, create the ledger entry for that.
	def make_loyalty_point_entry(self):
		returned_amount = self.get_returned_amount()
		current_amount = flt(self.grand_total) - cint(self.loyalty_amount)
		eligible_amount = current_amount - returned_amount
		lp_details = get_loyalty_program_details_with_points(self.customer, company=self.company,
			current_transaction_amount=current_amount, loyalty_program=self.loyalty_program,
			expiry_date=self.posting_date, include_expired_entry=True)
		if lp_details and getdate(lp_details.from_date) <= getdate(self.posting_date) and \
			(not lp_details.to_date or getdate(lp_details.to_date) >= getdate(self.posting_date)):

			collection_factor = lp_details.collection_factor if lp_details.collection_factor else 1.0
			points_earned = cint(eligible_amount / collection_factor)

			doc = frappe.get_doc({
				"doctype": "Loyalty Point Entry",
				"company": self.company,
				"loyalty_program": lp_details.loyalty_program,
				"loyalty_program_tier": lp_details.tier_name,
				"customer": self.customer,
				"sales_invoice": self.name,
				"loyalty_points": points_earned,
				"purchase_amount": eligible_amount,
				"expiry_date": add_days(self.posting_date, lp_details.expiry_duration),
				"posting_date": self.posting_date,
			})
			doc.flags.ignore_permissions = 1
			doc.save()
			self.set_loyalty_program_tier()

	# valdite the redemption and then delete the loyalty points earned on cancel of the invoice
	def delete_loyalty_point_entry(self):
		lp_entry = frappe.db.sql("select name from `tabLoyalty Point Entry` where sales_invoice=%s",
			(self.name), as_dict=1)

		if not lp_entry:
			return
		against_lp_entry = frappe.db.sql("""select name, sales_invoice from `tabLoyalty Point Entry`
			where redeem_against=%s""", (lp_entry[0].name), as_dict=1)
		if against_lp_entry:
			invoice_list = ", ".join([d.sales_invoice for d in against_lp_entry])
			frappe.throw(_("""Sales Invoice can't be cancelled since the Loyalty Points earned has been redeemed.
				First cancel the Sales Invoice No {0}""").format(invoice_list))
		else:
			frappe.db.sql("""delete from `tabLoyalty Point Entry` where sales_invoice=%s""", (self.name))
			# Set loyalty program
			self.set_loyalty_program_tier()

	def set_loyalty_program_tier(self):
		lp_details = get_loyalty_program_details_with_points(self.customer, company=self.company,
				loyalty_program=self.loyalty_program, include_expired_entry=True)
		frappe.db.set_value("Customer", self.customer, "loyalty_program_tier", lp_details.tier_name)

	def get_returned_amount(self):
		returned_amount = frappe.db.sql("""
			select sum(grand_total)
			from `tabSales Invoice`
			where docstatus = 1 and is_return = 1 and return_against = %s
		""", self.name)
		return abs(flt(returned_amount[0][0])) if returned_amount else 0

	# redeem the loyalty points.
	def apply_loyalty_points(self):
		from erpnext.accounts.doctype.loyalty_point_entry.loyalty_point_entry import (
			get_loyalty_point_entries,
			get_redemption_details,
		)
		loyalty_point_entries = get_loyalty_point_entries(self.customer, self.loyalty_program, self.company, self.posting_date)
		redemption_details = get_redemption_details(self.customer, self.loyalty_program, self.company)

		points_to_redeem = self.loyalty_points
		for lp_entry in loyalty_point_entries:
			if lp_entry.sales_invoice == self.name:
				continue
			available_points = lp_entry.loyalty_points - flt(redemption_details.get(lp_entry.name))
			if available_points > points_to_redeem:
				redeemed_points = points_to_redeem
			else:
				redeemed_points = available_points
			doc = frappe.get_doc({
				"doctype": "Loyalty Point Entry",
				"company": self.company,
				"loyalty_program": self.loyalty_program,
				"loyalty_program_tier": lp_entry.loyalty_program_tier,
				"customer": self.customer,
				"sales_invoice": self.name,
				"redeem_against": lp_entry.name,
				"loyalty_points": -1 * redeemed_points,
				"purchase_amount": self.grand_total,
				"expiry_date": lp_entry.expiry_date,
				"posting_date": self.posting_date,
			})
			doc.flags.ignore_permissions = 1
			doc.save()
			points_to_redeem -= redeemed_points
			if points_to_redeem < 1:  # since points_to_redeem is integer
				break

	def validate_zero_amount_invoice(self):
		if self.get("rounded_total") or self.get("grand_total"):
			return

		restrict_zero_amount = frappe.db.get_single_value("Accounts Settings", "restrict_zero_amount_sales_invoice")
		role_allowed_for_zero_amount = frappe.db.get_single_value("Accounts Settings", "role_allowed_to_create_zero_amount_sales_invoice")

		if not restrict_zero_amount or role_allowed_for_zero_amount in frappe.get_roles():
			return
		else:
			frappe.throw(_("Sales Invoice Grand Total cannot be 0"))


def update_multi_mode_option(doc, pos_profile):
	from frappe.model import default_fields

	doc.payments = []

	if not pos_profile or not pos_profile.get("payments"):
		for payment in get_mode_of_payment(doc):
			payments = doc.append("payments", {})
			payments.mode_of_payment = payment.parent
			payments.account = payment.default_account
			payments.type = payment.type

		return

	for payment_mode in pos_profile.payments:
		payment_mode = payment_mode.as_dict()
		payment_mode.default_account = pos_profile.till_account or payment_mode.default_account

		for fieldname in default_fields:
			if fieldname in payment_mode:
				del payment_mode[fieldname]

		doc.append("payments", payment_mode)


def get_mode_of_payment(doc):
	return frappe.db.sql("""
		select mpa.default_account, mpa.parent, mp.type as type
		from `tabMode of Payment Account` mpa,`tabMode of Payment` mp
		where mpa.parent = mp.name
			and mpa.company = %(company)s
			and mp.enabled = 1
			and ifnull(mpa.default_account, '') != ''
		order by if(mp.name = 'Cash', 0, mp.creation)""",
	{"company": doc.company}, as_dict=1)


def validate_inter_company_party(doctype, party, company, inter_company_reference):
	if not party:
		return

	ref_doctype = get_intercompany_ref_doctype(doctype)

	if doctype in ["Sales Invoice", "Delivery Note", "Sales Order"]:
		partytype, ref_partytype, internal = "Customer", "Supplier", "is_internal_customer"
	else:
		partytype, ref_partytype, internal = "Supplier", "Customer", "is_internal_supplier"

	if inter_company_reference:
		doc = frappe.get_doc(ref_doctype, inter_company_reference)
		ref_party = doc.supplier if doctype in ["Sales Invoice", "Delivery Note", "Sales Order"] else doc.get("bill_to") or doc.customer
		if not frappe.db.get_value(partytype, {"represents_company": doc.company}, "name") == party:
			frappe.throw(_("Invalid {0} for Inter Company Transaction.").format(partytype))
		if not frappe.get_cached_value(ref_partytype, ref_party, "represents_company") == company:
			frappe.throw(_("Invalid Company for Inter Company Transaction."))

	elif frappe.db.get_value(partytype, {"name": party, internal: 1}, "name") == party:
		companies = frappe.get_all("Allowed To Transact With", fields=["company"], filters={"parenttype": partytype, "parent": party})
		companies = [d.company for d in companies]
		if company not in companies:
			frappe.throw(_("{0} not allowed to transact with {1}. Please change the Company.").format(partytype, company))


def update_linked_doc(doctype, name, inter_company_reference):
	ref_doctype = get_intercompany_ref_doctype(doctype)
	if inter_company_reference:
		frappe.db.set_value(ref_doctype, inter_company_reference, "inter_company_reference", name, notify=1)


def unlink_inter_company_doc(doctype, name, inter_company_reference):
	ref_doctype = get_intercompany_ref_doctype(doctype)
	if inter_company_reference:
		frappe.db.set_value(ref_doctype, inter_company_reference, "inter_company_reference", None, notify=1)


def get_intercompany_ref_doctype(doctype):
	ref_doc_map = {
		"Sales Invoice": "Purchase Invoice",
		"Sales Order": "Purchase Order",
		"Delivery Note": "Purchase Receipt",
	}
	for source, target in ref_doc_map.copy().items():
		ref_doc_map[target] = source

	ref_doc = ref_doc_map.get(doctype)
	if not ref_doc:
		frappe.throw(_("Inter Company Transaction for {0} not allowed").format(doctype))

	return ref_doc


@frappe.whitelist()
def make_delivery_note(source_name: str, target_doc: str | Document | None = None):
	def get_pending_qty(source):
		return flt(source.qty) - flt(source.delivered_qty)

	def item_condition(source, source_parent, target_parent):
		if source.name in [d.sales_invoice_item for d in target_parent.get("items") if d.sales_invoice_item]:
			return False

		if source.skip_delivery_note:
			return False
		if source.delivered_by_supplier:
			return False

		if get_pending_qty(source) <= 0:
			return False

		return True

	def set_missing_values(source, target):
		target.company_address = None
		target.ignore_pricing_rule = 1
		target.run_method("postprocess_after_mapping")

	def update_item(source, target, source_parent, target_parent):
		target.qty = get_pending_qty(source)

	mapper = {
		"Sales Invoice": {
			"doctype": "Delivery Note",
			"validation": {
				"docstatus": ["=", 1],
			},
			"field_map": {
				"remarks": "remarks",
			},
		},
		"Sales Invoice Item": {
			"doctype": "Delivery Note Item",
			"field_map": {
				"name": "sales_invoice_item",
				"parent": "sales_invoice",
				"batch_no": "batch_no",
				"serial_no": "serial_no",
				"vehicle": "vehicle",
				"sales_order": "sales_order",
				"sales_order_item": "sales_order_item",
				"quotation": "quotation",
				"quotation_item": "quotation_item",
				"cost_center": "cost_center",
			},
			"postprocess": update_item,
			"condition": item_condition,
		},
		"Sales Taxes and Charges": {
			"doctype": "Sales Taxes and Charges",
			"add_if_empty": True,
		},
		"Sales Team": {
			"doctype": "Sales Team",
			"field_map": {
				"incentives": "incentives",
			},
			"add_if_empty": True,
		},
	}

	frappe.utils.call_hook_method("update_delivery_note_from_sales_invoice_mapper", mapper, "Delivery Note")

	doclist = get_mapped_doc("Sales Invoice", source_name, mapper, target_doc, set_missing_values)

	return doclist


@frappe.whitelist()
def make_sales_return(source_name: str, target_doc: str | Document | None = None):
	from erpnext.controllers.sales_and_purchase_return import make_return_doc
	return make_return_doc("Sales Invoice", source_name, target_doc)


def get_inter_company_details(doc, doctype):
	if doctype in ["Sales Invoice", "Delivery Note", "Sales Order"]:
		customer = doc.get("bill_to") or doc.customer
		party = frappe.db.get_value("Supplier", {"disabled": 0, "is_internal_supplier": 1, "represents_company": doc.company}, "name")
		company = frappe.get_cached_value("Customer", customer, "represents_company")
	else:
		party = frappe.db.get_value("Customer", {"disabled": 0, "is_internal_customer": 1, "represents_company": doc.company}, "name")
		company = frappe.get_cached_value("Supplier", doc.supplier, "represents_company")

	return {
		"party": party,
		"company": company,
	}


def get_internal_party(parties, link_doctype, doc):
	if len(parties) == 1:
		party = parties[0].name
	else:
		# If more than one Internal Supplier/Customer, get supplier/customer on basis of address
		if doc.get("company_address") or doc.get("shipping_address"):
			party = frappe.db.get_value("Dynamic Link", {"parent": doc.get("company_address") or doc.get("shipping_address"),
			"parenttype": "Address", "link_doctype": link_doctype}, "link_name")

			if not party:
				party = parties[0].name
		else:
			party = parties[0].name

	return party


def validate_inter_company_transaction(doc, doctype):
	details = get_inter_company_details(doc, doctype)
	price_list = doc.selling_price_list if doctype in ["Sales Invoice", "Delivery Note", "Sales Order"] else doc.buying_price_list
	valid_price_list = frappe.db.get_value("Price List", {"name": price_list, "buying": 1, "selling": 1})
	if not valid_price_list:
		frappe.throw(_("Selected Price List should have buying and selling fields checked."))

	party = details.get("party")
	if not party:
		partytype = "Supplier" if doctype in ["Sales Invoice", "Delivery Note", "Sales Order"] else "Customer"
		frappe.throw(_("No {0} found for Inter Company Transactions.").format(partytype))

	# company = details.get("company")
	# default_currency = frappe.get_cached_value('Company', company, "default_currency")
	# if default_currency != doc.currency:
	# 	frappe.throw(_("Company currencies of both the companies should match for Inter Company Transactions."))
	#
	# return


@frappe.whitelist()
def make_inter_company_purchase_invoice(source_name: str, target_doc: str | Document | None = None):
	return make_inter_company_transaction("Sales Invoice", source_name, target_doc)


def make_inter_company_transaction(doctype, source_name, target_doc=None):
	target_doctype = get_intercompany_ref_doctype(doctype)

	def update_details(source, target, source_parent, target_parent):
		validate_inter_company_transaction(source, doctype)
		inter_company_details = get_inter_company_details(source, doctype)

		target.inter_company_reference = source.name
		if target.meta.has_field("set_posting_time"):
			target.set_posting_time = 1

		if target.doctype in ["Purchase Invoice", "Purchase Receipt", "Purchase Order"]:
			target.company = inter_company_details.get("company")
			target.supplier = inter_company_details.get("party")
			target.buying_price_list = source.selling_price_list
		else:
			target.company = inter_company_details.get("company")
			target.customer = inter_company_details.get("party")
			target.selling_price_list = source.buying_price_list

		# Set delivery note return against reference for intercompany return
		if target.doctype == "Delivery Note" and target.is_return and source.doctype == "Purchase Receipt" and source.return_against:
			original_delivery_note = frappe.db.get_value("Purchase Receipt", source.return_against, "inter_company_reference")
			target.return_against = original_delivery_note

		# Set sales invoice return against reference for intercompany return
		if target.doctype == "Sales Invoice" and target.is_return and source.doctype == "Purchase Invoice" and source.return_against:
			original_sales_invoice = frappe.db.get_value("Purchase Invoice", source.return_against, "inter_company_reference")
			target.return_against = original_sales_invoice

	def set_missing_values(source, target):
		target.run_method("postprocess_after_mapping")

	def update_items(source, target, source_parent, target_parent):
		if target_parent.doctype in ["Purchase Receipt", "Purchase Invoice"]:
			target.received_qty = target.qty

		if target_parent.doctype == "Purchase Receipt" and source_parent.doctype == "Delivery Note":
			# Set delivery note reference in Purchase Receipt from Delivery Note
			target.delivery_note_item = source.name

		if target_parent.doctype == "Purchase Invoice" and source_parent.doctype == "Sales Invoice":
			# Set sales invoice reference in Purchase Invoice from Sales Invoice
			target.sales_invoice_item = source.name

			# Set purchase receipt reference in Purchase Invoice from Delivery Notes of Sales Invoice
			purchase_reference = get_purchase_reference_from_delivery_note(source)
			if purchase_reference:
				target.warehouse = purchase_reference.warehouse
				target.purchase_receipt = purchase_reference.purchase_receipt
				target.purchase_receipt_item = purchase_reference.purchase_receipt_item
				target.purchase_order = purchase_reference.purchase_order
				target.purchase_order_item = purchase_reference.purchase_order_item

		if target_parent.doctype == "Delivery Note" and target_parent.return_against\
				and source_parent.doctype == "Purchase Receipt" and source_parent.return_against:
			# Set delivery note return against reference for intercompany return
			target.delivery_note_item = source.get("delivery_note_item")

		if target_parent.doctype == "Sales Invoice" and target_parent.return_against\
				and source_parent.doctype == "Purchase Invoice" and source_parent.return_against:
			# Set sales invoice return against reference for intercompany return
			target.sales_invoice_item = source.get("sales_invoice_item")

			# Set delivery note reference in Sales Invoice from Purchase Receipts of Purchase Invoice
			delivery_reference = get_delivery_reference_from_credit_note(source, source_parent)
			if delivery_reference:
				target.warehouse = delivery_reference.warehouse
				target.delivery_note = delivery_reference.delivery_note
				target.delivery_note_item = delivery_reference.delivery_note_item
				target.sales_order = delivery_reference.sales_order
				target.sales_order_item = delivery_reference.sales_order_item

	def get_purchase_reference_from_delivery_note(sales_invoice_item):
		if sales_invoice_item.get("delivery_note") and sales_invoice_item.get("delivery_note_item"):
			purchase_receipt_details = frappe.db.sql("""
				select i.warehouse,
					p.name as purchase_receipt, i.name as purchase_receipt_item,
					i.purchase_order, i.purchase_order_item
				from `tabPurchase Receipt Item` i
				inner join `tabPurchase Receipt` p on p.name = i.parent
				where p.docstatus = 1 and p.inter_company_reference = %s and i.delivery_note_item = %s
			""", (sales_invoice_item.delivery_note, sales_invoice_item.delivery_note_item), as_dict=1)

			if purchase_receipt_details:
				return purchase_receipt_details[0]

	def get_delivery_reference_from_credit_note(debit_note_item, debit_note):
		sales_invoice = None
		if debit_note.get("return_against"):
			sales_invoice = frappe.db.get_value("Purchase Invoice", debit_note.return_against, "inter_company_reference")

		if sales_invoice and debit_note_item.get("sales_invoice_item"):
			delivery_note_details = frappe.db.sql("""
				select i.warehouse,
					i.delivery_note, i.delivery_note_item,
					i.sales_order, i.sales_order_item
				from `tabSales Invoice Item` i
				inner join `tabSales Invoice` p on p.name = i.parent
				where p.docstatus = 1 and p.name = %s and i.name = %s
			""", (sales_invoice, debit_note_item.sales_invoice_item), as_dict=1)

			if delivery_note_details:
				return delivery_note_details[0]

	doclist = get_mapped_doc(doctype, source_name, {
		doctype: {
			"doctype": target_doctype,
			"postprocess": update_details,
			"field_map": {
				"posting_date": "posting_date",
				"posting_time": "posting_time",
				"transaction_date": "transaction_date",
				"is_return": "is_return",
				"update_stock": "update_stock",
			},
			"field_no_map": [
				"taxes_and_charges",
				"cost_center",
				"set_warehouse",
				"transaction_type",
				"address_display",
				"shipping_address",
			],
		},
		doctype + " Item": {
			"doctype": target_doctype + " Item",
			"postprocess": update_items,
			"field_no_map": [
				"income_account",
				"expense_account",
				"cost_center",
				"warehouse",
			],
		},

	}, target_doc, set_missing_values)

	return doclist


@frappe.whitelist()
def get_loyalty_programs(customer: str):
	""" sets applicable loyalty program to the customer or returns a list of applicable programs """
	from erpnext.selling.doctype.customer.customer import get_loyalty_programs

	customer = frappe.get_doc("Customer", customer)
	customer.check_permission("read")
	if customer.loyalty_program:
		return

	lp_details = get_loyalty_programs(customer)

	if len(lp_details) == 1:
		customer.db_set("loyalty_program", lp_details[0])
		return []
	else:
		return lp_details


def on_doctype_update():
	frappe.db.add_index("Sales Invoice", ["customer", "is_return", "return_against"])


@frappe.whitelist()
def create_invoice_discounting(source_name: str, target_doc: str | Document | None = None):
	invoice = frappe.get_doc("Sales Invoice", source_name)
	invoice.check_permission("read")
	invoice_discounting = frappe.new_doc("Invoice Discounting")
	invoice_discounting.company = invoice.company
	invoice_discounting.append("invoices", {
		"sales_invoice": source_name,
		"customer": invoice.customer,
		"posting_date": invoice.posting_date,
		"outstanding_amount": invoice.outstanding_amount,
	})

	return invoice_discounting


def get_invoice_discounting_receivable_accounts(sales_invoice):
	party_accounts = []

	all_invoice_discounting = frappe.db.sql("""
		select par.accounts_receivable_discounted, par.accounts_receivable_unpaid, par.accounts_receivable_credit
		from `tabInvoice Discounting` par
		where par.docstatus=1 and exists(
			select ch.name from `tabDiscounted Invoice` ch where par.name=ch.parent and ch.sales_invoice = %s
		)
	""", sales_invoice, as_dict=1)

	for d in all_invoice_discounting:
		if d.accounts_receivable_discounted:
			party_accounts.append(d.accounts_receivable_discounted)
		if d.accounts_receivable_unpaid:
			party_accounts.append(d.accounts_receivable_unpaid)
		if d.accounts_receivable_credit:
			party_accounts.append(d.accounts_receivable_credit)

	return list(set(party_accounts))
