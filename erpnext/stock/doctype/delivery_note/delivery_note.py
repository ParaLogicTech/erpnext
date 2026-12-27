# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


from collections.abc import Callable

import frappe
from frappe import _
from frappe.desk.notifications import clear_doctype_notifications
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.utils import cint, flt

import erpnext
from erpnext.accounts.general_ledger import process_gl_map
from erpnext.controllers.selling_controller import (
	SellingController,
	add_depreciation_type_qty,
	is_depreciation_billing_complete,
)
from erpnext.stock.doctype.bundled_item.bundled_item import (
	is_product_bundle,
	make_bundled_item_list,
)
from erpnext.stock.doctype.serial_no.serial_no import get_delivery_note_serial_no
from erpnext.stock.stock_ledger import get_current_sles

form_grid_templates = {
	"items": "templates/form_grid/item_grid.html",
}


class DeliveryNote(SellingController):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self.status_map = [
			["Draft", None],
			["To Bill", "eval:self.billing_status == 'To Bill' and self.docstatus == 1"],
			["Completed", "eval:self.billing_status != 'To Bill' and self.docstatus == 1"],
			["Return", "eval:self.is_return and self.docstatus == 1"],
			["Closed", "eval:self.status == 'Closed'"],
			["Cancelled", "eval:self.docstatus == 2"],
		]

	def validate(self):
		self.validate_posting_time()
		super().validate()
		self.validate_order_required()
		self.check_order_on_hold_or_closed()
		self.validate_project()
		self.validate_warehouse()
		self.validate_batches()
		self.validate_campaign()
		self.set_unbilled_stock_account()

		from erpnext.accounts.doctype.sales_invoice.sales_invoice import validate_inter_company_party
		validate_inter_company_party(self.doctype, self.customer, self.company, self.inter_company_reference)

		self.validate_with_previous_doc()

		self.sort_items()

		self.set_billing_status()
		self.set_proforma_status()
		self.set_installation_status()
		self.set_status()
		self.set_title()

	def before_submit(self):
		super().before_submit()
		self.remove_partial_packing_slip_for_return()

	def on_submit(self):
		super().on_submit()
		self.validate_packed_qty()

		# Check for Approving Authority
		frappe.get_doc("Authorization Control").validate_approving_authority(self.doctype, self.company, self.base_grand_total, self)

		# update delivered qty in sales order
		self.validate_previous_docstatus()
		self.update_billing_status()
		self.update_previous_doc_status()

		if not self.is_return:
			self.check_credit_limit()

		from erpnext.accounts.doctype.sales_invoice.sales_invoice import update_linked_doc
		update_linked_doc(self.doctype, self.name, self.inter_company_reference)

		# Updating stock ledger should always be called after updating prevdoc status,
		# because updating reserved qty in bin depends upon updated delivered qty in SO
		self.update_stock_ledger()
		self.update_packing_slips()
		self.make_gl_entries()

		self.update_project_billing_and_sales(material_cost_of_sales=True)

	def on_cancel(self):
		self.check_next_docstatus()
		self.update_status_on_cancel()

		self.update_billing_status()
		self.update_previous_doc_status()

		# Updating stock ledger should always be called after updating prevdoc status,
		# because updating reserved qty in bin depends upon updated delivered qty in SO
		self.update_stock_ledger()
		self.update_packing_slips()
		self.make_gl_entries_on_cancel()

		self.update_project_billing_and_sales(material_cost_of_sales=True)

		if self.is_return:
			from erpnext.accounts.doctype.sales_invoice.sales_invoice import unlink_inter_company_doc
			unlink_inter_company_doc(self.doctype, self.name, self.inter_company_reference)

	def before_print(self, print_settings=None):
		def toggle_print_hide(meta, fieldname):
			df = meta.get_field(fieldname)
			if self.get("print_without_amount"):
				df.set("__print_hide", 1)
			else:
				df.delete_key("__print_hide")

		item_meta = frappe.get_meta("Delivery Note Item")
		print_hide_fields = {
			"parent": ["grand_total", "rounded_total", "in_words", "currency", "total", "taxes"],
			"items": ["rate", "amount", "discount_amount", "price_list_rate", "discount_percentage"],
		}

		for key, fieldname in print_hide_fields.items():
			for f in fieldname:
				toggle_print_hide(self.meta if key == "parent" else item_meta, f)

		super().before_print(print_settings=print_settings)

	def set_company_address_doc_before_print(self):
		doc_dict = self.as_dict()
		doc_dict["is_shipping_address"] = 1
		self.company_address_doc = erpnext.get_company_address_doc(doc_dict)

	def set_missing_values(self, for_validate=False):
		super().set_missing_values(for_validate=for_validate)
		self.set_skip_sales_invoice()

	def set_skip_sales_invoice(self, update=False, update_modified=True):
		for d in self.get("items"):
			self.set_skip_sales_invoice_for_row(d, update=update, update_modified=update_modified)

		self.set_skip_sales_invoice_for_delivery_note(update=update, update_modified=update_modified)

	def set_skip_sales_invoice_for_row(self, row, update=False, update_modified=True):
		if row.item_code:
			hooked_skip_sales_invoice = self.run_method("get_skip_sales_invoice", row)
			if hooked_skip_sales_invoice is not None:
				row.skip_sales_invoice = 1 if hooked_skip_sales_invoice else 0
			else:
				row.skip_sales_invoice = 0
		else:
			row.skip_sales_invoice = 0

		if update:
			row.db_set("skip_sales_invoice", row.skip_sales_invoice, update_modified=update_modified)

	def get_skip_sales_invoice(self, row):
		return None

	def set_skip_sales_invoice_for_delivery_note(self, update=False, update_modified=True):
		all_skip_sales_invoice = all(d.skip_sales_invoice for d in self.get("items"))
		self.skip_sales_invoice = cint(all_skip_sales_invoice)

		if update:
			self.db_set("skip_sales_invoice", self.skip_sales_invoice, update_modified=update_modified)

	def postprocess_after_mapping(self, reset_taxes=False):
		self.set_missing_values()
		make_bundled_item_list(self)
		self.sort_items()

		if reset_taxes:
			self.reset_taxes_and_charges()
		else:
			self.set_taxes_and_charges()

		self.set_po_nos()
		self.calculate_taxes_and_totals()

	def validate_previous_docstatus(self):
		for d in self.get("items"):
			if d.sales_order and frappe.db.get_value("Sales Order", d.sales_order, "docstatus", cache=1) != 1:
				frappe.throw(_("Row #{0}: Sales Order {1} is not submitted").format(d.idx, d.sales_order))

			if d.sales_invoice and frappe.db.get_value("Sales Invoice", d.sales_invoice, "docstatus", cache=1) != 1:
				frappe.throw(_("Row #{0}: Sales Invoice {1} is not submitted").format(d.idx, d.sales_invoice))

		if self.return_against and frappe.db.get_value("Delivery Note", self.return_against, "docstatus", cache=1) != 1:
			frappe.throw(_("Return Against Delivery Note {0} is not submitted").format(self.return_against))

	def update_previous_doc_status(self):
		sales_orders = set()
		sales_invoices = set()
		so_row_names_without_packing_slip = set()
		so_row_names_with_packing_slip = set()
		sales_invoice_row_names = set()
		delivery_note_row_names = set()

		for d in self.items:
			if d.sales_order:
				sales_orders.add(d.sales_order)
			if d.sales_invoice:
				sales_invoices.add(d.sales_invoice)
			if d.sales_order_item:
				if d.packing_slip:
					so_row_names_with_packing_slip.add(d.sales_order_item)
				else:
					so_row_names_without_packing_slip.add(d.sales_order_item)
			if d.sales_invoice_item:
				sales_invoice_row_names.add(d.sales_invoice_item)
			if d.delivery_note_item:
				delivery_note_row_names.add(d.delivery_note_item)

		# Update Returned Against Delivery Note
		if self.is_return and self.return_against:
			doc = frappe.get_doc("Delivery Note", self.return_against)
			doc.update_billing_status()
			doc.validate_returned_qty(from_doctype=self.doctype, row_names=delivery_note_row_names)

			if not frappe.get_cached_value("Stock Settings", None, "allow_delivery_returns_after_billing"):
				doc.validate_billed_qty(from_doctype=self.doctype, row_names=delivery_note_row_names)
				doc.validate_proforma_qty(from_doctype=self.doctype, row_names=delivery_note_row_names)

			if self.reopen_order:
				return_against_packing_slips = set([d.packing_slip for d in doc.items
					if d.packing_slip and d.name in delivery_note_row_names])
				return_against_packing_slip_row_names = [d.packing_slip_item for d in doc.items
					if d.packing_slip_item and d.name in delivery_note_row_names]

				for packing_slip in return_against_packing_slips:
					ps_doc = frappe.get_doc("Packing Slip", packing_slip)
					ps_doc.set_unpacked_return_status(update=True, row_names=return_against_packing_slip_row_names)
					ps_doc.notify_update()

			doc.notify_update()

		# Update Sales Orders
		for name in sales_orders:
			doc = frappe.get_doc("Sales Order", name)
			doc.set_delivery_status(update=True)
			doc.validate_delivered_qty(from_doctype=self.doctype, row_names=so_row_names_without_packing_slip)
			doc.validate_delivered_qty(from_doctype=self.doctype, row_names=so_row_names_with_packing_slip,
				check_packed_qty=True)
			doc.set_billing_status(update=True)

			# Update packed qty for unpacked returns
			if self.is_return and self.reopen_order:
				doc.set_production_packing_status(update=True)

			doc.set_status(update=True)
			doc.notify_update()

		# Update Sales Invoices
		for name in sales_invoices:
			doc = frappe.get_doc("Sales Invoice", name)
			doc.set_delivery_status(update=True)
			doc.validate_delivered_qty(from_doctype=self.doctype, row_names=sales_invoice_row_names)
			doc.set_status(update=True)
			doc.notify_update()

	def update_sales_order_billing_status(self):
		sales_orders = set([d.sales_order for d in self.items if d.sales_order])
		for name in sales_orders:
			doc = frappe.get_doc("Sales Order", name)
			doc.set_billing_status(update=True)
			doc.set_status(update=True)
			doc.notify_update()

	def update_billing_status(self, update_modified=True):
		visited_sales_order_items = set()
		updated_delivery_notes = [self.name]

		for d in self.get("items"):
			# If Delivery Note is against Sales Invoice
			if d.sales_invoice_item:
				d.db_set("billed_qty", d.qty if self.docstatus == 1 else 0, update_modified=update_modified)
				d.db_set("billed_amt", d.amount if self.docstatus == 1 else 0, update_modified=update_modified)
			else:
				# If Delivery Note is against Sales Order but not a return
				if d.sales_order_item and not self.is_return:
					if d.sales_order_item not in visited_sales_order_items:
						updated_delivery_notes += update_indirectly_billed_qty_for_dn_against_so(d.sales_order_item,
							update_modified=update_modified)
						visited_sales_order_items.add(d.sales_order_item)
				else:
					update_directly_billed_qty_for_dn(self, d.name, update_modified=update_modified)

				d.load_from_db()

		for dn in set(updated_delivery_notes):
			dn_doc = self if (dn == self.name) else frappe.get_doc("Delivery Note", dn)
			dn_doc.set_billing_status(update=True, update_modified=update_modified)
			dn_doc.set_status(update=True)
			dn_doc.notify_update()

	def set_billing_status(self, update=False, update_modified=True):
		delivery_return_qty_map = self.get_delivery_return_qty_map()

		# update values in rows
		for d in self.items:
			if self.docstatus == 0:
				d.billed_qty = 0
				d.billed_amt = 0

			d.returned_qty = flt(delivery_return_qty_map.get(d.name), d.precision("returned_qty"))
			if update:
				d.db_set({
					"returned_qty": d.returned_qty,
				}, update_modified=update_modified)

		# update percentage in parent
		billable_rows = [d for d in self.items if not d.skip_sales_invoice]

		self.per_returned = flt(self.calculate_status_percentage("returned_qty", "qty", self.items))
		self.per_billed = self.calculate_status_percentage("billed_qty", "qty", billable_rows)
		self.per_completed = self.calculate_status_percentage(["billed_qty", "returned_qty"], "qty", billable_rows)
		if self.per_completed is None:
			total_billed_qty = flt(sum([flt(d.billed_qty) for d in billable_rows]), self.precision("total_qty"))
			self.per_billed = 100 if total_billed_qty else 0
			self.per_completed = 100 if total_billed_qty else 0

		# update billing_status
		self.billing_status = self.get_completion_status("per_completed", "Bill",
			not_applicable=self.skip_sales_invoice or self.status == "Closed" or self.per_returned == 100
				or (self.is_return and not self.returns_delivery_against_invoice()),
			not_applicable_based_on="per_billed")

		if update:
			self.db_set({
				"per_billed": self.per_billed,
				"per_returned": self.per_returned,
				"per_completed": self.per_completed,
				"billing_status": self.billing_status,
			}, update_modified=update_modified)

	def returns_delivery_against_invoice(self):
		# goods delivered against a Sales Invoice were billed by it, so their return is billed by a credit note
		returned_rows = [d.delivery_note_item for d in self.items if d.delivery_note_item]
		return bool(returned_rows) and frappe.db.exists("Delivery Note Item", {
			"name": ["in", returned_rows],
			"sales_invoice_item": ["is", "set"],
		})

	def set_proforma_status(self, update=False, update_modified=True):
		proforma_qty_map = self.get_proforma_qty_map()

		for d in self.items:
			d.proforma_qty = flt(proforma_qty_map.get(d.name))
			if update:
				d.db_set({
					"proforma_qty": d.proforma_qty,
				}, update_modified=update_modified)

	def set_installation_status(self, update=False, update_modified=True):
		get_installed_qty_map = self.get_installed_qty_map()

		# update values in rows
		for d in self.items:
			d.installed_qty = flt(get_installed_qty_map.get(d.name))
			if update:
				d.db_set({
					"installed_qty": d.installed_qty,
				}, update_modified=update_modified)

		# update percentage in parent
		self.per_installed = self.calculate_status_percentage("installed_qty", "qty", self.items)
		if self.per_installed is None:
			total_installed_qty = flt(sum([flt(d.installed_qty) for d in self.items]), self.precision("total_qty"))
			self.per_installed = 100 if total_installed_qty else 0

		# update installation_status
		self.installation_status = self.get_completion_status("per_installed", "Installed", not_applicable=True)

		if update:
			self.db_set({
				"per_installed": self.per_installed,
				"installation_status": self.installation_status,
			}, update_modified=update_modified)

	def get_delivery_return_qty_map(self):
		delivery_return_qty_map = {}
		if self.docstatus == 1:
			row_names = [d.name for d in self.items]
			if row_names:
				# returns can be in another UOM, so convert their stock qty to the UOM of the returned row
				delivery_return_qty_map = dict(frappe.db.sql("""
					select i.delivery_note_item, -1 * sum(i.stock_qty / o.conversion_factor)
					from `tabDelivery Note Item` i
					inner join `tabDelivery Note` p on p.name = i.parent
					inner join `tabDelivery Note Item` o on o.name = i.delivery_note_item
					where p.docstatus = 1 and p.is_return = 1 and i.delivery_note_item in %s
					group by i.delivery_note_item
				""", [row_names]))

		return delivery_return_qty_map

	def get_proforma_qty_map(self):
		proforma_qty_map = {}
		if self.docstatus == 1:
			row_names = [d.name for d in self.items]
			if row_names:
				billed_by_pfinv = frappe.db.sql("""
					select i.delivery_note_item, i.qty, i.amount,
						p.customer, p.bill_to,
						p.depreciation_type, i.ignore_depreciation, i.depreciation_percentage, i.underinsurance_percentage
					from `tabProforma Invoice Item` i
					inner join `tabProforma Invoice` p on p.name = i.parent
					where p.docstatus = 1 and i.delivery_note_item in %s and p.status != 'Closed'
				""", [row_names], as_dict=1)

				billed_by_sinv = []
				if any(d.depreciation_type and not d.ignore_depreciation for d in billed_by_pfinv):
					billed_by_sinv = frappe.db.sql("""
						select i.delivery_note_item, i.qty, i.amount, p.is_return, p.reopen_order,
							p.customer, p.bill_to,
							p.depreciation_type, i.ignore_depreciation, i.depreciation_percentage,
							i.underinsurance_percentage, 1 as for_depreciation_qty
						from `tabSales Invoice Item` i
						inner join `tabSales Invoice` p on p.name = i.parent
						where p.docstatus = 1 and (p.is_return = 0 or p.reopen_order = 1)
							and i.delivery_note_item in %s
					""", [row_names], as_dict=1)

				proforma_qty_map = self.get_billed_qty_map(billed_by_pfinv + billed_by_sinv, "delivery_note_item")

		return proforma_qty_map

	def get_installed_qty_map(self):
		installled_qty_map = {}
		if self.docstatus == 1:
			row_names = [d.name for d in self.items]
			if row_names:
				installled_qty_map = dict(frappe.db.sql("""
					select i.prevdoc_detail_docname, sum(i.qty)
					from `tabInstallation Note Item` i
					inner join `tabInstallation Note` p on p.name = i.parent
					where p.docstatus = 1 and i.prevdoc_doctype = 'Delivery Note' and i.prevdoc_detail_docname in %s
					group by i.prevdoc_detail_docname
				""", [row_names]))

		return installled_qty_map

	def validate_returned_qty(self, from_doctype=None, row_names=None):
		self.validate_completed_qty("returned_qty", "qty", self.items,
			allowance_type=None, from_doctype=from_doctype, row_names=row_names)

	def validate_billed_qty(self, from_doctype=None, row_names=None):
		self.validate_completed_qty(["billed_qty", "returned_qty"], "qty", self.items,
			allowance_type=lambda row: None if row.unbilled_stock_account else "billing",
			from_doctype=from_doctype, row_names=row_names)

		if frappe.get_cached_value("Accounts Settings", None, "validate_over_billing_in_sales_invoice"):
			self.validate_completed_qty("billed_amt", "amount", self.items,
				allowance_type="billing", from_doctype=from_doctype, row_names=row_names)

	def validate_proforma_qty(self, from_doctype=None, row_names=None):
		self.validate_completed_qty(["proforma_qty", "returned_qty"], "qty", self.items,
			allowance_type=lambda row: None if row.unbilled_stock_account else "billing",
			from_doctype=from_doctype, row_names=row_names)

	def validate_unbilled_stock_before_closing(self):
		# A closed Delivery Note isn't billed, so the cost held in the unbilled stock account would stay there
		for d in self.items:
			if not d.unbilled_stock_account:
				continue

			unbilled_qty = flt(flt(d.qty) - flt(d.returned_qty) - flt(d.billed_qty), d.precision("qty"))
			if unbilled_qty > 0:
				frappe.throw(_("Row #{0}: {1} of Item {2} is not invoiced, its cost is held in {3}. Invoice or return it before closing").format(
					d.idx,
					frappe.bold(frappe.format(unbilled_qty, df=d.meta.get_field("qty"))),
					frappe.bold(d.item_code),
					frappe.bold(d.unbilled_stock_account),
				))

	def validate_installed_qty(self, from_doctype=None, row_names=None):
		self.validate_completed_qty("installed_qty", "qty", self.items,
			allowance_type=None, from_doctype=from_doctype, row_names=row_names)

	def update_status(self, status):
		if status == "Closed":
			self.validate_unbilled_stock_before_closing()

		self.set_status(status=status)
		self.set_installation_status(update=True)
		self.set_billing_status(update=True)
		self.set_status(update=True, status=status)
		self.update_sales_order_billing_status()
		self.update_project_billing_and_sales()
		self.notify_update()
		clear_doctype_notifications(self)

	def set_actual_qty(self):
		for d in self.get("items"):
			if d.item_code and d.warehouse:
				actual_qty = frappe.db.sql("""select actual_qty from `tabBin`
					where item_code = %s and warehouse = %s""", (d.item_code, d.warehouse))
				d.actual_qty = (actual_qty and flt(actual_qty[0][0])) or 0

	def validate_order_required(self):
		"""check in manage account if sales order required or not"""
		if self.is_return:
			return

		so_required = frappe.get_cached_value("Selling Settings", None, "so_required") == "Yes"
		sinv_required = frappe.get_cached_value("Selling Settings", None, "dn_required") == "Required after Sales Invoice"
		if self.get("transaction_type"):
			tt_so_required = frappe.get_cached_value("Transaction Type", self.get("transaction_type"), "so_required")
			tt_dn_required = frappe.get_cached_value("Transaction Type", self.get("transaction_type"), "dn_required")
			if tt_so_required:
				so_required = tt_so_required == "Yes"
			if tt_dn_required:
				sinv_required = tt_dn_required == "Required after Sales Invoice"

		if so_required:
			for d in self.get("items"):
				if not d.sales_order:
					frappe.throw(_("Row #{0}: Sales Order is required for Item {1}").format(
						d.idx, frappe.bold(d.item_code),
					))

		if sinv_required:
			for d in self.get("items"):
				if not d.sales_invoice:
					frappe.throw(_("Row #{0}: Sales Invoice is required for Item {1}").format(
						d.idx, frappe.bold(d.item_code),
					))

	def validate_with_previous_doc(self):
		super().validate_with_previous_doc({
			"Sales Order": {
				"ref_dn_field": "sales_order",
				"compare_fields": [["customer", "="], ["company", "="], ["branch", "="], ["project", "="], ["currency", "="]],
			},
			"Sales Order Item": {
				"ref_dn_field": "sales_order_item",
				"compare_fields": [["item_code", "="], ["uom", "="], ["conversion_factor", "="]],
				"is_child_table": True,
				"allow_duplicate_prev_row_id": True,
			},
			"Sales Invoice": {
				"ref_dn_field": "sales_invoice",
				"compare_fields": [["customer", "="], ["company", "="], ["branch", "="], ["project", "="], ["currency", "="]],
			},
			"Sales Invoice Item": {
				"ref_dn_field": "sales_invoice_item",
				"compare_fields": [["item_code", "="], ["uom", "="], ["conversion_factor", "="], ["vehicle", "="]],
				"is_child_table": True,
				"allow_duplicate_prev_row_id": True,
			},
			"Delivery Note Item": {
				"ref_dn_field": "delivery_note_item",
				"compare_fields": [["item_code", "="]],
				"is_child_table": True,
				"allow_duplicate_prev_row_id": True,
			},
			"Quotation": {
				"ref_dn_field": "quotation",
				"compare_fields": [["company", "="], ["branch", "="]],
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

		if cint(frappe.get_cached_value("Selling Settings", None, "maintain_same_sales_rate")) and not self.is_return:
			self.validate_rate_with_reference_doc([["Sales Order", "sales_order", "sales_order_item"],
				["Sales Invoice", "sales_invoice", "sales_invoice_item"]])

	def validate_return_against(self, against_doc):
		return_against_label = self.meta.get_label("return_against")

		if self.customer != against_doc.customer:
			frappe.throw(_("Customer must be same as {0} {1} ({2})").format(
				return_against_label, against_doc.name, frappe.bold(against_doc.customer),
			))

	def validate_warehouse(self):
		self.validate_warehouse_mandatory()
		super().validate_warehouse()

	def check_credit_limit(self):
		from erpnext.selling.doctype.customer.customer import check_credit_limit

		extra_amount = 0
		validate_against_credit_limit = False
		bypass_credit_limit_check_at_sales_order = cint(frappe.db.get_value("Customer Credit Limit",
			filters={"parent": self.customer, "parenttype": "Customer", "company": self.company},
			fieldname="bypass_credit_limit_check"))

		if bypass_credit_limit_check_at_sales_order:
			validate_against_credit_limit = True
			extra_amount = self.base_grand_total
		else:
			for d in self.get("items"):
				if not (d.sales_order or d.sales_invoice):
					validate_against_credit_limit = True
					break

		if validate_against_credit_limit:
			check_credit_limit(self.customer, self.company,
				bypass_credit_limit_check_at_sales_order, extra_amount)

	def validate_packed_qty(self):
		"""
			Validate that if packed qty exists, it should be equal to qty
		"""
		if not any([flt(d.get("packed_qty")) for d in self.get("items")]):
			return
		has_error = False
		for d in self.get("items"):
			if flt(d.get("qty")) != flt(d.get("packed_qty")):
				frappe.msgprint(_("Packed quantity must equal quantity for Item {0} in row {1}").format(d.item_code, d.idx))
				has_error = True
		if has_error:
			raise frappe.ValidationError

	def check_next_docstatus(self):
		submit_rv = frappe.db.sql("""select t1.name
			from `tabSales Invoice` t1,`tabSales Invoice Item` t2
			where t1.name = t2.parent and t2.delivery_note = %s and t1.docstatus = 1""",
			(self.name))
		if submit_rv:
			frappe.throw(_("Sales Invoice {0} has already been submitted").format(submit_rv[0][0]))

		submit_in = frappe.db.sql("""select t1.name
			from `tabInstallation Note` t1, `tabInstallation Note Item` t2
			where t1.name = t2.parent and t2.prevdoc_docname = %s and t1.docstatus = 1""",
			(self.name))
		if submit_in:
			frappe.throw(_("Installation Note {0} has already been submitted").format(submit_in[0][0]))

	def get_gl_entries(self):
		gl_entries = self.get_stock_ledger_gl_entries(use_unbilled_stock_account=True)
		if self.is_return:
			gl_entries += self.get_unbilled_stock_return_difference_gl_entries()

		return gl_entries

	def get_unbilled_stock_return_difference_gl_entries(self):
		"""A return brings stock back at its own rate, which can differ from the rate it was delivered at (e.g. a bundle's
		components). The unbilled stock account is cleared at the delivered rate, and the difference goes to the stock
		adjustment account, as a Purchase Receipt does with its stock value difference"""
		rows = [d for d in self.get("items") if d.get("unbilled_stock_account") and d.get("delivery_note_item")]
		if not rows:
			return []

		delivered_rates = get_delivered_stock_rates([d.delivery_note_item for d in rows])

		# each entry rounded, as the stock entries post it
		precision = frappe.get_precision("GL Entry", "debit")
		sles = get_current_sles(
			{"voucher_type": self.doctype, "voucher_no": self.name, "is_cancelled": ["!=", "Yes"]},
			["voucher_detail_no", "stock_value_difference"], find_with_lock=self.flags.for_update)

		returned_values = {}
		for sle in sles:
			returned_values[sle.voucher_detail_no] = (flt(returned_values.get(sle.voucher_detail_no))
				+ flt(sle.stock_value_difference, precision))

		stock_adjustment_account = None
		gl_entries = []
		for d in rows:
			if d.delivery_note_item not in delivered_rates or d.name not in returned_values:
				continue

			delivered_value = delivered_rates[d.delivery_note_item] * abs(flt(d.stock_qty))
			difference = flt(returned_values[d.name] - delivered_value, precision)
			if not difference:
				continue

			stock_adjustment_account = stock_adjustment_account or self.get_company_default("stock_adjustment_account")
			gl_entries.append(self.get_gl_dict({
				"account": d.unbilled_stock_account,
				"against": stock_adjustment_account,
				"debit": difference,
				"cost_center": d.get("cost_center") or self.get("cost_center"),
				"project": d.get("project") or self.get("project"),
				"remarks": self.get("remarks") or "Accounting Entry for Stock",
			}, item=d))
			gl_entries.append(self.get_gl_dict({
				"account": stock_adjustment_account,
				"against": d.unbilled_stock_account,
				"credit": difference,
				"cost_center": d.get("cost_center") or self.get("cost_center"),
				"project": d.get("project") or self.get("project"),
				"remarks": self.get("remarks") or "Accounting Entry for Stock",
			}, item=d))

		return process_gl_map(gl_entries)

	def set_unbilled_stock_account(self):
		if self.is_return:
			delivery_note_items = list(set([d.delivery_note_item for d in self.get("items") if d.delivery_note_item]))

			unbilled_stock_account_map = {}
			if delivery_note_items:
				unbilled_stock_account_map = dict(frappe.db.sql("""
					select name, unbilled_stock_account
					from `tabDelivery Note Item`
					where name in %s
				""", [delivery_note_items]))

			for d in self.get("items"):
				if d.delivery_note_item:
					d.unbilled_stock_account = unbilled_stock_account_map.get(d.delivery_note_item)
				else:
					d.unbilled_stock_account = None
		else:
			sales_order_item_to_check = []

			stock_delivered_but_not_billed = frappe.get_cached_value("Company", self.company, "stock_delivered_but_not_billed")
			for d in self.get("items"):
				is_stock_item = frappe.get_cached_value("Item", d.item_code, "is_stock_item")
				if d.skip_sales_invoice or (not is_stock_item and not is_product_bundle(d.item_code)):
					d.unbilled_stock_account = None
				elif d.sales_invoice_item:
					# Delivered after it was invoiced: the cost goes to cost of goods sold, apart from the invoice's revenue
					d.unbilled_stock_account = None
				else:
					sales_order_item_to_check.append(d.sales_order_item)
					d.unbilled_stock_account = stock_delivered_but_not_billed

			sales_order_item_to_check = list(set(sales_order_item_to_check))
			sales_order_items_indirectly_billed = []

			if sales_order_item_to_check:
				sales_order_items_indirectly_billed = frappe.db.sql_list("""
					select distinct sales_order_item
					from `tabSales Invoice Item`
					where docstatus = 1 and sales_order_item in %s and ifnull(delivery_note_item, '') = ''
				""", [sales_order_item_to_check])

			if sales_order_items_indirectly_billed:
				for d in self.get("items"):
					if d.sales_order_item and d.sales_order_item in sales_order_items_indirectly_billed:
						d.unbilled_stock_account = None


def get_delivered_stock_rates(delivery_note_items, lock=True):
	"""The stock value each Delivery Note row delivered, per unit of its stock qty, so a return or invoice in another UOM
	clears the same value"""
	if not delivery_note_items:
		return {}

	def get_stock_qtys(names, lock=False):
		return dict(frappe.db.sql(f"""
			select name, stock_qty
			from `tabDelivery Note Item`
			where name in %s and docstatus = 1
			{"lock in share mode" if lock else ""}
		""", [names])) if names else {}

	def get_sles(names, find_with_lock=False):
		if not names:
			return []

		filters = {"voucher_type": "Delivery Note", "voucher_detail_no": ["in", names]}
		fields = ["voucher_detail_no", "stock_value_difference"]
		if not lock:
			return frappe.get_all("Stock Ledger Entry", filters=filters, fields=fields, order_by=None)
		return get_current_sles(filters, fields, find_with_lock=find_with_lock)

	delivered_stock_qtys = get_stock_qtys(delivery_note_items)
	sles = get_sles(list(delivered_stock_qtys))

	# of deliveries others submitted since this transaction started
	concurrent_items = [d for d in delivery_note_items if d not in delivered_stock_qtys] if lock else []
	delivered_stock_qtys.update(get_stock_qtys(concurrent_items, lock=True))
	sles += get_sles(concurrent_items, find_with_lock=True)

	# each entry rounded, as the Delivery Note's stock entries post it
	precision = frappe.get_precision("GL Entry", "debit")
	delivered_values = {}
	for sle in sles:
		delivered_values[sle.voucher_detail_no] = (flt(delivered_values.get(sle.voucher_detail_no))
			- flt(sle.stock_value_difference, precision))

	return {name: value / flt(delivered_stock_qtys[name]) for name, value in delivered_values.items()
		if flt(delivered_stock_qtys.get(name))}


def update_directly_billed_qty_for_dn(delivery_note, delivery_note_item, update_modified=True):
	if isinstance(delivery_note, str):
		is_delivery_return = frappe.db.get_value("Delivery Note", delivery_note, "is_return", cache=1)
	else:
		is_delivery_return = delivery_note.get("is_return")

	billed = frappe.db.sql("""
		select i.qty, i.amount, inv.is_return, inv.update_stock, inv.reopen_order, inv.bill_to,
			inv.depreciation_type, i.ignore_depreciation, i.depreciation_percentage, i.underinsurance_percentage
		from `tabSales Invoice Item` i
		inner join `tabSales Invoice` inv on inv.name = i.parent
		where i.delivery_note_item=%s and inv.docstatus = 1
	""", delivery_note_item, as_dict=1)

	billed_qty, billed_amt = calculate_billed_qty_and_amount(billed,
		delivery_note_item=delivery_note_item, for_delivery_return=is_delivery_return)
	frappe.db.set_value("Delivery Note Item", delivery_note_item, {"billed_qty": billed_qty, "billed_amt": billed_amt},
		None, update_modified=update_modified)


def update_indirectly_billed_qty_for_dn_against_so(sales_order_item, update_modified=True):
	# Billed against Sales Order directly
	billed_against_so = frappe.db.sql("""
		select item.qty, item.amount, inv.is_return, inv.update_stock, inv.reopen_order, inv.bill_to,
			inv.depreciation_type, item.ignore_depreciation, item.depreciation_percentage, item.underinsurance_percentage
		from `tabSales Invoice Item` item, `tabSales Invoice` inv
		where inv.name = item.parent and inv.docstatus = 1
			and item.sales_order_item = %s and (item.delivery_note_item is null or item.delivery_note_item = '')
	""", sales_order_item, as_dict=1)

	billed_qty_against_so, billed_amt_against_so = calculate_billed_qty_and_amount(billed_against_so,
		sales_order_item=sales_order_item)

	# Get all Delivery Note Item rows against the Sales Order Item row
	dn_details = frappe.db.sql("""
		select dn_item.name, dn_item.amount, dn_item.qty, dn_item.returned_qty,
			dn_item.sales_invoice_item, dn_item.parent
		from `tabDelivery Note Item` dn_item, `tabDelivery Note` dn
		where dn.name = dn_item.parent and dn_item.sales_order_item = %s and ifnull(dn_item.sales_invoice_item, '') = ''
			and dn.docstatus = 1 and dn.is_return = 0
		order by dn_item.billed_qty, dn.posting_date, dn.posting_time, dn.creation
	""", sales_order_item, as_dict=1)

	updated_dn = []
	for dnd in dn_details:
		billed_qty_against_dn = 0
		billed_amt_against_dn = 0

		# If delivered against Sales Invoice
		if dnd.sales_invoice_item:
			billed_qty_against_dn = flt(dnd.qty)
			billed_amt_against_dn = flt(dnd.amount)
			billed_qty_against_so -= billed_qty_against_dn
			billed_amt_against_so -= billed_amt_against_dn
		else:
			# Get billed qty directly against Delivery Note
			billed_against_dn = frappe.db.sql("""
				select item.qty, item.amount, inv.is_return, inv.update_stock, inv.reopen_order, inv.bill_to,
					inv.depreciation_type, item.ignore_depreciation, item.depreciation_percentage, item.underinsurance_percentage
				from `tabSales Invoice Item` item, `tabSales Invoice` inv
				where inv.name = item.parent and item.delivery_note_item = %s and item.docstatus = 1
			""", dnd.name, as_dict=1)

			billed_qty_against_dn, billed_amt_against_dn = calculate_billed_qty_and_amount(billed_against_dn,
				delivery_note_item=dnd.name)

		# Distribute billed qty and amt directly against SO between DNs based on FIFO
		pending_qty_to_bill = flt(dnd.qty) - flt(dnd.returned_qty) - billed_qty_against_dn
		if billed_qty_against_so and pending_qty_to_bill > 0:
			billed_qty_against_dn += min(billed_qty_against_so, pending_qty_to_bill)
			billed_qty_against_so -= min(billed_qty_against_so, pending_qty_to_bill)

		pending_amt_to_bill = flt(dnd.amount) - billed_amt_against_dn
		pending_amt_to_bill -= flt(dnd.amount) / flt(dnd.qty) * flt(dnd.returned_qty) if dnd.qty else 0
		if billed_amt_against_so and pending_amt_to_bill > 0:
			billed_amt_against_dn += min(billed_amt_against_so, pending_amt_to_bill)
			billed_amt_against_so -= min(billed_amt_against_so, pending_amt_to_bill)

		frappe.db.set_value("Delivery Note Item", dnd.name, {
			"billed_qty": billed_qty_against_dn, "billed_amt": billed_amt_against_dn,
		}, None, update_modified=update_modified)

		updated_dn.append(dnd.parent)

	return list(set(updated_dn))


def calculate_billed_qty_and_amount(billed_data, for_delivery_return=False, delivery_note_item=None, sales_order_item=None):
	billed_qty = 0
	billed_amt = 0

	depreciation_type_qty = {}

	claim_customer = None
	if delivery_note_item:
		claim_customer = frappe.db.get_value("Delivery Note Item", delivery_note_item, "claim_customer", cache=1)
	elif sales_order_item:
		claim_customer = frappe.db.get_value("Sales Order Item", sales_order_item, "claim_customer", cache=1)

	for d in billed_data:
		if for_delivery_return or not d.is_return or (d.reopen_order and not d.update_stock):
			billed_amt += d.amount

			depreciation_type = add_depreciation_type_qty(depreciation_type_qty, d)

			if depreciation_type != "Depreciation Amount Only" and (not claim_customer or d.bill_to == claim_customer):
				billed_qty += d.qty

	if not is_depreciation_billing_complete(depreciation_type_qty):
		billed_qty = 0

	return billed_qty, billed_amt


@frappe.whitelist()
def make_sales_invoice(
	source_name: str,
	target_doc: str | Document | None = None,
	only_items: bool | None = None,
	skip_postprocess: bool = False,
	item_condition: Callable | None = None,
	update_item: Callable | None = None,
):
	if frappe.flags.args and only_items is None:
		only_items = cint(frappe.flags.args.only_items)

	def postprocess(source, target):
		target.company_address = None
		target.ignore_pricing_rule = 1
		target.update_stock = 0
		target.run_method("postprocess_after_mapping", reset_taxes=True)

	mapping = {
		"Delivery Note": {
			"doctype": "Sales Invoice",
			"field_map": {
				"is_return": "is_return",
				"remarks": "remarks",
			},
			"field_no_map": [
				"has_stin",
				"group_same_items",
			],
			"validation": {
				"docstatus": ["=", 1],
			},
		},
		"Delivery Note Item": get_item_mapper_for_invoice(
			additional_item_condition=item_condition,
			additional_update_item=update_item,
		),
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

	frappe.utils.call_hook_method("update_sales_invoice_from_delivery_note_mapper", mapping, "Sales Invoice")

	if only_items:
		mapping = {dt: dt_mapping for dt, dt_mapping in mapping.items() if dt == "Delivery Note Item"}

	doc = get_mapped_doc("Delivery Note", source_name, mapping, target_doc,
		postprocess=postprocess if not skip_postprocess else None,
		explicit_child_tables=only_items)

	return doc


@frappe.whitelist()
def make_proforma_invoice(
	source_name: str,
	target_doc: str | Document | None = None,
	only_items: bool | None = None,
	skip_postprocess: bool = False,
	item_condition: Callable | None = None,
	update_item: Callable | None = None,
):
	if frappe.flags.args and only_items is None:
		only_items = cint(frappe.flags.args.only_items)

	def postprocess(source, target):
		target.ignore_pricing_rule = 1
		target.run_method("postprocess_after_mapping", reset_taxes=True)

	mapping = {
		"Delivery Note": {
			"doctype": "Proforma Invoice",
			"field_map": {
				"remarks": "remarks",
			},
			"field_no_map": [
				"has_stin",
				"group_same_items",
			],
			"validation": {
				"docstatus": ["=", 1],
				"is_return": ["=", 0],
			},
		},
		"Delivery Note Item": get_item_mapper_for_invoice(
			target_doctype="Proforma Invoice Item",
			additional_item_condition=item_condition,
			additional_update_item=update_item,
		),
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

	frappe.utils.call_hook_method("update_proforma_invoice_from_delivery_note_mapper", mapping, "Proforma Invoice")

	if only_items:
		mapping = {dt: dt_mapping for dt, dt_mapping in mapping.items() if dt == "Delivery Note Item"}

	doc = get_mapped_doc("Delivery Note", source_name, mapping, target_doc,
		postprocess=postprocess if not skip_postprocess else None,
		explicit_child_tables=only_items)

	return doc


def get_item_mapper_for_invoice(
	allow_duplicate=False,
	target_doctype="Sales Invoice Item",
	additional_item_condition=None,
	additional_update_item=None,
):
	def get_pending_qty(source_doc):
		to_bill_qty = flt(source_doc.qty) - flt(source_doc.billed_qty) - flt(source_doc.returned_qty)
		if target_doctype == "Proforma Invoice Item":
			to_proforma_qty = flt(source_doc.qty) - flt(source_doc.proforma_qty) - flt(source_doc.returned_qty)
			return min(to_proforma_qty, to_bill_qty)
		else:
			return to_bill_qty

	def item_condition(source, source_parent, target_parent):
		if not allow_duplicate:
			if source.name in [d.delivery_note_item for d in target_parent.get("items") if d.delivery_note_item]:
				return False

		if cint(target_parent.get("claim_billing")):
			target_bill_to = target_parent.get("bill_to") or target_parent.get("customer")
			if target_bill_to:
				if source.claim_customer != target_bill_to:
					return False
			else:
				if not source.claim_customer:
					return False

		if source.skip_sales_invoice:
			return False

		if source_parent.get("is_return"):
			if get_pending_qty(source) > 0:
				return False
		else:
			if get_pending_qty(source) <= 0:
				return False

		if additional_item_condition and not additional_item_condition(source, source_parent, target_parent):
			return False

		return True

	def update_item(source, target, source_parent, target_parent):
		target.project = source_parent.get("project")
		target.qty = get_pending_qty(source)
		target.delivered_qty = source.qty
		target.depreciation_percentage = None

		if target.meta.has_field("branch") and source_parent.get("branch"):
			target.branch = source_parent.get("branch")

		if target_parent:
			target_parent.adjust_rate_for_claim_item(source, target)

		if source.serial_no and source_parent.per_billed > 0:
			target.serial_no = get_delivery_note_serial_no(source.item_code,
				target.qty, source_parent.name)

		if additional_update_item:
			additional_update_item(source, target, source_parent, target_parent)

	return {
		"doctype": target_doctype,
		"field_map": {
			"name": "delivery_note_item",
			"parent": "delivery_note",
			"sales_order": "sales_order",
			"sales_order_item": "sales_order_item",
			"quotation": "quotation",
			"quotation_item": "quotation_item",
			"packing_slip": "packing_slip",
			"packing_slip_item": "packing_slip_item",
			"batch_no": "batch_no",
			"serial_no": "serial_no",
			"vehicle": "vehicle",
			"cost_center": "cost_center",
		},
		"postprocess": update_item,
		"condition": item_condition,
	}


@frappe.whitelist()
def make_inter_company_purchase_receipt(source_name: str, target_doc: str | Document | None = None):
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_inter_company_transaction
	return make_inter_company_transaction("Delivery Note", source_name, target_doc)


@frappe.whitelist()
def make_delivery_trip(source_name: str, target_doc: str | Document | None = None):
	def update_stop_details(source_doc, target_doc, source_parent, target_parent):
		target_doc.customer = source_parent.customer
		target_doc.address = source_parent.shipping_address_name
		target_doc.customer_address = source_parent.shipping_address
		target_doc.contact = source_parent.contact_person
		target_doc.customer_contact = source_parent.contact_display
		target_doc.grand_total = source_parent.grand_total

		# Append unique Delivery Notes in Delivery Trip
		delivery_notes.append(target_doc.delivery_note)

	delivery_notes = []

	doclist = get_mapped_doc("Delivery Note", source_name, {
		"Delivery Note": {
			"doctype": "Delivery Trip",
			"validation": {
				"docstatus": ["=", 1],
			},
		},
		"Delivery Note Item": {
			"doctype": "Delivery Stop",
			"field_map": {
				"parent": "delivery_note",
			},
			"condition": lambda item, source, target: item.parent not in delivery_notes,
			"postprocess": update_stop_details,
		},
	}, target_doc)

	return doclist


@frappe.whitelist()
def make_installation_note(source_name: str, target_doc: str | Document | None = None):
	def update_item(obj, target, source_parent, target_parent):
		target.qty = flt(obj.qty) - flt(obj.installed_qty)
		target.serial_no = obj.serial_no

	doclist = get_mapped_doc("Delivery Note", source_name, {
		"Delivery Note": {
			"doctype": "Installation Note",
			"validation": {
				"docstatus": ["=", 1],
			},
		},
		"Delivery Note Item": {
			"doctype": "Installation Note Item",
			"field_map": {
				"name": "prevdoc_detail_docname",
				"parent": "prevdoc_docname",
				"parenttype": "prevdoc_doctype",
			},
			"postprocess": update_item,
			"condition": lambda doc, source, target: doc.installed_qty < doc.qty,
		},
	}, target_doc)

	return doclist


@frappe.whitelist()
def make_sales_return(source_name: str, target_doc: str | Document | None = None):
	from erpnext.controllers.sales_and_purchase_return import make_return_doc
	return make_return_doc("Delivery Note", source_name, target_doc)


@frappe.whitelist()
def update_delivery_note_status(docname: str, status: str):
	dn = frappe.get_doc("Delivery Note", docname)
	dn.check_permission("submit")
	dn.run_method("update_status", status)
