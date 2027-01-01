# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import datetime
import json

import frappe
from frappe import _, scrub
from frappe.model.document import Document
from frappe.utils import cint, cstr, flt, fmt_money, get_link_to_form, get_link_to_report

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_all_dimension_fields
from erpnext.accounts.doctype.invoice_discounting.invoice_discounting import (
	get_party_account_based_on_invoice_discounting,
)
from erpnext.accounts.doctype.mode_of_payment.mode_of_payment import get_mode_of_payment_account
from erpnext.accounts.doctype.stock_accounting_repost.stock_accounting_repost import (
	has_waiting_stock_accounting_reposts,
)
from erpnext.accounts.party import get_party_account, get_party_name
from erpnext.accounts.stock_accounting_adjustment import (
	ADJUSTMENT_ENTRY_TYPE,
	get_stock_accounting_adjustment_role,
)
from erpnext.accounts.utils import (
	get_account_currency,
	get_balance_on,
	get_balance_on_voucher,
	get_stock_and_account_balance,
)
from erpnext.controllers.accounts_controller import AccountsController, has_advance_entry_reference_to_unlink
from erpnext.permissions import check_form_permission


class JournalEntry(AccountsController):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

	def get_feed(self):
		parties = set()

		for d in self.get("accounts", []):
			if d.party_type and d.party:
				parties.add((d.party_type, d.party))

		parties = list(set(parties))
		party_type = party = None
		if len(parties) == 1:
			party_type, party = parties[0]

		return {
			"subject": _("{0}: {1} {2}").format(self.voucher_type, self.company_currency, self.get_formatted("total_debit")),
			"timeline_doctype": party_type,
			"timeline_name": party,
		}

	def before_validate_links(self):
		if self.docstatus == 0:
			self.set_original_reference(unset=True)

	def validate(self):
		if not self.is_opening:
			self.is_opening = "No"

		self.validate_stock_accounting_adjustment()
		self.validate_party()
		self.validate_multi_currency()
		self.set_amounts_in_company_currency()
		self.validate_total_debit_and_credit()
		self.validate_reference_doc()
		self.set_against_account()
		self.set_print_format_fields()
		self.validate_credit_debit_note()
		self.validate_empty_accounts_table()
		self.set_account_and_party_balance()
		self.set_party_name()
		self.validate_inter_company_accounts()
		self.validate_deposit_against()
		self.set_original_reference()
		self.clear_clerance_date_details()
		self.set_title()

	def validate_stock_accounting_adjustment(self):
		if self.flags.stock_accounting_adjustment:
			return

		has_adjustment_rows = any(d.adjusted_stock_voucher for d in self.accounts)
		if self.voucher_type == ADJUSTMENT_ENTRY_TYPE or has_adjustment_rows or self.stock_adjustment_source:
			frappe.throw(_("Stock Accounting Adjustments can only be posted by the system"))

	def before_submit(self):
		if self.voucher_type == "Opening Entry":
			self.is_opening = "Yes"

		self.validate_cheque_info()
		self.validate_stock_accounts()
		self.create_remarks()

	def on_submit(self):
		self.make_gl_entries()
		self.check_credit_limit()
		self.update_expense_claim()
		self.update_loan()
		self.update_inter_company_jv()
		self.update_invoice_discounting()
		self.update_deposit_dates()
		self.add_comments_on_adjusted_stock_vouchers()

	def on_cancel(self):
		from erpnext.accounts.doctype.payment_reconciliation.payment_reconciliation import unlink_voucher_from_payments
		from erpnext.hr.doctype.salary_slip.salary_slip import unlink_voucher_from_salary_slips
		unlink_voucher_from_payments(self.doctype, self.name, validate_permission="Invoice")
		unlink_voucher_from_salary_slips(self.name)

		self.make_gl_entries(1)
		self.update_expense_claim()
		self.update_loan()
		self.unlink_advance_entry_references()
		self.unlink_asset_reference()
		self.unlink_inter_company_jv()
		self.unlink_asset_adjustment_entry()
		self.update_invoice_discounting()
		self.update_deposit_dates()
		self.update_clearance_date()
		self.add_comments_on_adjusted_stock_vouchers()
		self.warn_about_unadjusted_stock_vouchers()

	def set_title(self):
		# Keep titles set by the user or by code
		previous = self.get_doc_before_save()
		if not self.title or (previous and self.title == previous.get_title()):
			self.title = self.get_title()

	def get_title(self):
		return self.pay_to_recd_from or (self.accounts[0].account if self.accounts else None)

	def get_reference_details_for_payment(self, party_type, party, account, payment_type):
		outstanding_amount = get_balance_on_voucher("Journal Entry", self.name, party_type, party, account)

		total_amount = 0
		dr_or_cr = "debit_in_account_currency" if erpnext.get_party_account_type(party_type) == "Receivable" else "credit_in_account_currency"
		reverse_dr_or_cr = "credit_in_account_currency" if dr_or_cr == "debit_in_account_currency" else "debit_in_account_currency"

		for d in self.accounts:
			if d.party_type == party_type and d.party == party and d.account == account and not d.original_reference_name:
				total_amount += flt(d.get(dr_or_cr)) - flt(d.get(reverse_dr_or_cr))

		if self.multi_currency:
			exchange_rate = get_average_party_exchange_rate_on_journal_entry(self.name, party_type, party, account)
		else:
			exchange_rate = 1

		return {
			"total_amount": flt(total_amount, self.precision("total_amount")),
			"outstanding_amount": outstanding_amount,
			"exchange_rate": exchange_rate,
			"bill_no": self.bill_no,
			"posting_date": self.posting_date,
			"due_date": self.due_date,
		}

	def clear_clerance_date_details(self):
		if self.get("amended_from"):
			for d in self.accounts:
				d.update({
					"clearance_date": None,
					"clear_against_type": None,
					"clear_against": None,
					"clear_against_detail_type": None,
					"clear_against_detail_name": None,
				})

	def update_clearance_date(self):
		for d in self.accounts:
			if d.clear_against_type and d.clear_against:
				clear_against_doctype = d.clear_against_detail_type if d.clear_against_detail_type else d.clear_against_type
				clear_against_docname = d.clear_against_detail_name if d.clear_against_detail_name else d.clear_against
				if frappe.db.get_value(clear_against_doctype, clear_against_docname, "clearance_date"):
					frappe.db.set_value(clear_against_doctype, clear_against_docname, "clearance_date", None, notify=True)

					frappe.get_doc({
						"doctype": "Comment",
						"comment_type": "Label",
						"comment_email": frappe.session.user,
						"reference_doctype": d.clear_against_type,
						"reference_name": d.clear_against,
						"content": _("Removed Clearance Date by cancelling Bank Clearance Entry"),
					}).insert(ignore_permissions=True)

	def validate_inter_company_accounts(self):
		if self.inter_company_reference:
			doc = frappe.get_doc("Journal Entry", self.inter_company_reference)
			account_currency = frappe.get_cached_value("Company", self.company, "default_currency")
			previous_account_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
			if account_currency == previous_account_currency:
				if self.total_credit != doc.total_debit or self.total_debit != doc.total_credit:
					frappe.throw(_("Total Credit/ Debit Amount should be same as linked Journal Entry"))

	def update_inter_company_jv(self):
		if self.inter_company_reference:
			frappe.db.set_value("Journal Entry", self.inter_company_reference,
				"inter_company_reference", self.name, notify=1)

	def validate_deposit_against(self):
		for d in self.accounts:
			if not d.deposit_against_type or not d.deposit_against:
				d.deposit_against_type = None
				d.deposit_against = None
				d.deposit_against_detail_no = None
				continue

			docstatus = frappe.db.get_value(d.deposit_against_type, d.deposit_against, "docstatus")
			if docstatus != 1:
				frappe.throw(_("Row #{0}: Deposit Against Document {1} is not submitted").format(
					d.idx, frappe.get_desk_link(d.deposit_against_type, d.deposit_against),
				))

			if d.deposit_against_detail_no:
				deposit_against_detail_dt = self.get_deposit_against_child_doctype(d.deposit_against_type)
				is_deposited = frappe.db.get_value(deposit_against_detail_dt, d.deposit_against_detail_no, "deposit_date")
			else:
				is_deposited = frappe.db.get_value(d.deposit_against_type, d.deposit_against, "deposit_date")

			if is_deposited:
				frappe.throw(_("{0} is already deposited").format(
					frappe.get_desk_link(d.deposit_against_type, d.deposit_against),
				))

	def update_invoice_discounting(self):
		def _validate_invoice_discounting_status(inv_disc, id_status, expected_status, row_id):
			id_link = get_link_to_form("Invoice Discounting", inv_disc)
			if id_status != expected_status:
				frappe.throw(_("Row #{0}: Status must be {1} for Invoice Discounting {2}").format(d.idx, expected_status, id_link))

		invoice_discounting_list = list(set([d.reference_name for d in self.accounts if d.reference_type == "Invoice Discounting"]))
		for inv_disc in invoice_discounting_list:
			inv_disc_doc = frappe.get_doc("Invoice Discounting", inv_disc)
			status = None
			for d in self.accounts:
				if d.account == inv_disc_doc.short_term_loan and d.reference_name == inv_disc:
					if self.docstatus == 1:
						if d.credit > 0:
							_validate_invoice_discounting_status(inv_disc, inv_disc_doc.status, "Sanctioned", d.idx)
							status = "Disbursed"
						elif d.debit > 0:
							_validate_invoice_discounting_status(inv_disc, inv_disc_doc.status, "Disbursed", d.idx)
							status = "Settled"
					else:
						if d.credit > 0:
							_validate_invoice_discounting_status(inv_disc, inv_disc_doc.status, "Disbursed", d.idx)
							status = "Sanctioned"
						elif d.debit > 0:
							_validate_invoice_discounting_status(inv_disc, inv_disc_doc.status, "Settled", d.idx)
							status = "Disbursed"
					break
			if status:
				inv_disc_doc.set_status(status=status)

	def update_deposit_dates(self):
		deposit_against_list = set()
		for d in self.accounts:
			if d.deposit_against_type and d.deposit_against:
				is_till_transfer = False
				if d.reference_type == "POS Closing Entry" and self.voucher_type != "Deposit Entry":
					is_till_transfer = True

				deposit_against_list.add((d.deposit_against_type, d.deposit_against, d.deposit_against_detail_no or None, is_till_transfer))

		if self.docstatus == 1:
			deposit_date = self.cheque_date or self.posting_date
		else:
			deposit_date = None

		for deposit_against_type, deposit_against, deposit_against_detail_no, is_till_transfer in deposit_against_list:
			deposit_against_detail_dt = self.get_deposit_against_child_doctype(deposit_against_type)

			if deposit_against_detail_no:
				frappe.db.set_value(
					deposit_against_detail_dt,
					deposit_against_detail_no,
					"deposit_date",
					deposit_date,
				)
			else:
				frappe.db.set_value(
					deposit_against_type,
					deposit_against,
					"deposit_date",
					deposit_date,
					notify=True,
				)

			if deposit_date:
				action_label = "Transferred to Head Cashier" if is_till_transfer else "Deposited"

				comment = _("{0} on {1} by {2} {3}").format(
					_(action_label),
					frappe.utils.formatdate(deposit_date),
					frappe.get_desk_link(self.doctype, self.name),
					_("with Deposit No {0}").format(self.cheque_no) if self.cheque_no else "",
				)
			else:
				comment = _("Cancelled Deposit Entry")

			frappe.get_doc({
				"doctype": "Comment",
				"comment_type": "Label",
				"comment_email": frappe.session.user,
				"reference_doctype": deposit_against_type,
				"reference_name": deposit_against,
				"content": comment,
			}).insert(ignore_permissions=True)

	def warn_about_unadjusted_stock_vouchers(self):
		adjusted_vouchers = self.get_adjusted_stock_vouchers()
		if len(adjusted_vouchers) <= 1:
			return

		frappe.msgprint(
			_("The stock accounting of {0} vouchers is no longer adjusted by this Journal Entry. Repost or adjust them again from the {1} report.").format(
				frappe.bold(len(adjusted_vouchers)),
				get_link_to_report("Stock and Account Value Comparison", filters={"company": self.company}),
			),
			title=_("Stock Accounting Adjustment"),
			indicator="orange",
		)

	def add_comments_on_adjusted_stock_vouchers(self):
		link = frappe.get_desk_link(self.doctype, self.name)
		if self.docstatus == 1:
			comment = _("Stock accounting adjusted on {0} by {1}").format(frappe.utils.formatdate(self.posting_date), link)
		else:
			comment = _("Cancelled stock accounting adjustment by {0}").format(link)

		for voucher_type, voucher_no in self.get_adjusted_stock_vouchers():
			frappe.get_doc({
				"doctype": "Comment",
				"comment_type": "Label",
				"comment_email": frappe.session.user,
				"reference_doctype": voucher_type,
				"reference_name": voucher_no,
				"content": comment,
			}).insert(ignore_permissions=True)

	def get_adjusted_stock_vouchers(self):
		return {(d.adjusted_stock_voucher_type, d.adjusted_stock_voucher) for d in self.accounts if d.adjusted_stock_voucher}

	@staticmethod
	def get_deposit_against_child_doctype(deposit_against_type):
		deposit_against_detail_dt = deposit_against_type
		if deposit_against_type == "Sales Invoice":
			deposit_against_detail_dt = "Sales Invoice Payment"
		elif deposit_against_type == "Journal Entry":
			deposit_against_detail_dt = "Journal Entry Account"

		return deposit_against_detail_dt

	def unlink_advance_entry_references(self):
		for d in self.get("accounts"):
			if not d.reference_type or not d.reference_name:
				continue

			self.unlink_advance_entry_reference_for(
				invoice_type=d.reference_type,
				invoice_no=d.reference_name,
				reference_type=self.doctype,
				reference_name=self.name,
			)

		# payment reconcilaiton entry should have one row with invoice, one with payment
		# try to fine the remove the payment from the invoice's advance table
		if self.voucher_type == "Payment Reconciliation" and self.is_system_generated:
			references = set()
			for d in self.get("accounts"):
				if d.reference_type and d.reference_name:
					references.add((d.reference_type, d.reference_name))

			references = list(references)
			if len(references) == 2:
				self.unlink_advance_entry_reference_for(
					invoice_type=references[0][0],
					invoice_no=references[0][1],
					reference_type=references[1][0],
					reference_name=references[1][1],
				)
				self.unlink_advance_entry_reference_for(
					invoice_type=references[1][0],
					invoice_no=references[1][1],
					reference_type=references[0][0],
					reference_name=references[0][1],
				)

	def unlink_advance_entry_reference_for(self, invoice_type, invoice_no, reference_type, reference_name):
		if has_advance_entry_reference_to_unlink(
			invoice_type=invoice_type,
			invoice_no=invoice_no,
			reference_type=reference_type,
			reference_name=reference_name,
			validate_permissions=True,
		):
			doc = frappe.get_doc(invoice_type, invoice_no)
			doc.unlink_advance_entries(reference_type, reference_name)

	def unlink_asset_reference(self):
		for d in self.get("accounts"):
			if d.reference_type == "Asset" and d.reference_name:
				# restoring the asset clears the link before cancelling its scrap entry
				if frappe.db.get_value("Asset", d.reference_name, "journal_entry_for_scrap") == self.name:
					frappe.throw(_("Journal Entry for Asset scrapping cannot be cancelled. Please restore the Asset."))

				asset = frappe.get_doc("Asset", d.reference_name)
				for s in asset.get("schedules"):
					if s.journal_entry == self.name:
						s.db_set("journal_entry", None)

						idx = cint(s.finance_book_id) or 1
						finance_books = asset.get("finance_books")[idx - 1]
						finance_books.value_after_depreciation += s.depreciation_amount
						finance_books.db_update()

						asset.set_status()

	def unlink_inter_company_jv(self):
		if self.inter_company_reference:
			frappe.db.set_value("Journal Entry", self.inter_company_reference,
				"inter_company_reference", "", notify=1)
			frappe.db.set_value("Journal Entry", self.name,
				"inter_company_reference", "")

	def unlink_asset_adjustment_entry(self):
		frappe.db.sql(""" update `tabAsset Value Adjustment`
			set journal_entry = null where journal_entry = %s""", self.name)

	def validate_party(self):
		for d in self.get("accounts"):
			account_type = frappe.db.get_value("Account", d.account, "account_type")
			if account_type in ["Receivable", "Payable"]:
				if not (d.party_type and d.party):
					frappe.throw(_("Row {0}: Party Type and Party is required for Receivable / Payable account {1}").format(d.idx, d.account))

				dr_or_cr = "debit" if erpnext.get_party_account_type(d.party_type) == "Receivable" else "credit"
				reverse_dr_or_cr = "credit" if dr_or_cr == "debit" else "debit"
				flt(d.get(dr_or_cr)) - flt(d.get(reverse_dr_or_cr))

	def check_credit_limit(self):
		customers = list(set([d.party for d in self.get("accounts")
			if d.party_type == "Customer" and d.party and flt(d.debit) > 0]))
		if customers:
			from erpnext.selling.doctype.customer.customer import check_credit_limit
			for customer in customers:
				check_credit_limit(customer, self.company)

	def validate_cheque_info(self):
		for row in self.accounts:
			if not row.cheque_no:
				row.cheque_no = self.cheque_no
			if not row.cheque_date:
				row.cheque_date = self.cheque_date

			account_type = frappe.get_cached_value("Account", row.account, "account_type")
			if account_type == "Bank" and self.voucher_type in ["Bank Entry"] and (not row.cheque_no or not row.cheque_date):
				frappe.throw(_("Row #{0}: Reference No & Reference Date is required for {1}").format(row.idx, self.voucher_type))

			if row.cheque_date and not row.cheque_no:
				frappe.throw(_("Row #{0}: Reference No is mandatory if you entered Reference Date").format(row.idx))

	def validate_against_jv(self, d):
		if d.reference_name == self.name:
			frappe.throw(_("You can not enter current voucher in 'Against Journal Entry' column"))

		against_entries = frappe.db.sql("""select debit, credit from `tabJournal Entry Account`
			where account = %s and docstatus = 1 and parent = %s and (reference_type is null or reference_type = '')
			""", (d.account, d.reference_name), as_dict=True)

		if not against_entries:
			frappe.throw(_("Row {0}: Journal Entry {1} does not have account {2} or is already matched against a voucher")
				.format(d.idx, d.reference_name, d.account))
		else:
			dr_or_cr = "debit" if d.credit > 0 else "credit"
			valid = False
			for jvd in against_entries:
				if flt(jvd[dr_or_cr]) > 0:
					valid = True
			if not valid:
				frappe.throw(_("Row {0}: Against Journal Entry {1} does not have any unmatched {2} entry")
					.format(d.idx, d.reference_name, dr_or_cr))

		if d.party and d.party_type:
			acc_tuple = (d.account, d.party_type, d.party)
			if d.reference_name not in self.jv_party_references:
				self.jv_party_references[d.reference_name] = {}
			if acc_tuple not in self.jv_party_references[d.reference_name]:
				self.jv_party_references[d.reference_name][acc_tuple] = 0.0

			self.jv_party_references[d.reference_name][acc_tuple] += d.debit_in_account_currency - d.credit_in_account_currency

	def validate_reference_doc(self):
		"""Validates reference document"""
		field_dict = {
			"Sales Invoice": ["Customer", "Debit To", "Bill To"],
			"Purchase Invoice": ["Supplier", "Credit To", "Letter of Credit"],
			"Sales Order": ["Customer"],
			"Purchase Order": ["Supplier"],
			"Expense Claim": ["Employee", "Payable Account"],
			"Landed Cost Voucher": ["Party", "Credit To"],
			"Employee Advance": ["Employee", "Advance Account"],
		}

		self.reference_totals = {}
		self.reference_types = {}
		self.reference_accounts = {}
		self.jv_party_references = {}

		for d in self.get("accounts"):
			if not d.reference_type:
				d.reference_name = None
			if not d.reference_name:
				d.reference_type = None
			if d.reference_type and d.reference_name:
				if d.reference_type in list(field_dict):
					dr_or_cr = "credit_in_account_currency" \
						if d.reference_type in ("Sales Order", "Sales Invoice") else "debit_in_account_currency"
					reverse_dr_or_cr = "debit_in_account_currency" if dr_or_cr == "credit_in_account_currency" \
						else "credit_in_account_currency"

					# check debit or credit type Sales / Purchase Order
					if d.reference_type == "Sales Order" and flt(d.debit) > 0:
						frappe.throw(_("Row {0}: Debit entry can not be linked with a {1}").format(d.idx, d.reference_type))

					if d.reference_type == "Purchase Order" and flt(d.credit) > 0:
						frappe.throw(_("Row {0}: Credit entry can not be linked with a {1}").format(d.idx, d.reference_type))

					# set totals
					if d.reference_name not in self.reference_totals:
						self.reference_totals[d.reference_name] = 0.0
					self.reference_totals[d.reference_name] += flt(d.get(dr_or_cr)) - flt(d.get(reverse_dr_or_cr))
					self.reference_types[d.reference_name] = d.reference_type
					self.reference_accounts[d.reference_name] = d.account

					against_voucher = frappe.db.get_value(d.reference_type, d.reference_name,
						[scrub(dt) for dt in field_dict.get(d.reference_type)])

					if not against_voucher:
						frappe.throw(_("Row {0}: Invalid reference {1}").format(d.idx, d.reference_name))

					# check if party and account match
					if d.reference_type in ("Sales Invoice", "Purchase Invoice", "Expense Claim", "Landed Cost Voucher", "Employee Advance"):
						if d.reference_type in ("Sales Invoice", "Purchase Invoice"):
							billing_party = against_voucher[2] if against_voucher[2] else against_voucher[0]
							account = against_voucher[1]
							billing_party_type = field_dict.get(d.reference_type)[2] if d.reference_type == "Purchase Invoice" and against_voucher[2] else field_dict.get(d.reference_type)[0]
							account_field = field_dict.get(d.reference_type)[1]
						else:
							billing_party, account = against_voucher
							billing_party_type, account_field = field_dict.get(d.reference_type)

						if d.reference_type == "Sales Invoice":
							account = get_party_account_based_on_invoice_discounting(d.reference_name) or against_voucher[1]

						if billing_party != d.party or billing_party_type != d.party_type or account != d.account:
							frappe.throw(_("Row {0}: Party / Account does not match with {1} / {2} in {3} {4}")
								.format(d.idx, billing_party_type, account_field, d.reference_type, d.reference_name))

					# check if party matches for Sales / Purchase Order
					elif d.reference_type in ("Sales Order", "Purchase Order"):
						# set totals
						if against_voucher != d.party:
							frappe.throw(_("Row {0}: {1} {2} does not match with {3}")
								.format(d.idx, d.party_type, d.party, d.reference_type))

				elif d.reference_type == "Journal Entry":
					self.validate_against_jv(d)

		self.validate_orders()
		self.validate_invoices()
		self.validate_jv_party_references()

	def validate_orders(self):
		"""Validate totals, closed and docstatus for orders"""
		for reference_name, total in self.reference_totals.items():
			reference_type = self.reference_types[reference_name]
			account = self.reference_accounts[reference_name]

			if reference_type in ("Sales Order", "Purchase Order"):
				order = frappe.get_doc(reference_type, reference_name)

				if order.docstatus != 1:
					frappe.throw(_("{0} {1} is not submitted").format(reference_type, reference_name))

				if flt(order.per_billed) >= 100:
					frappe.throw(_("{0} {1} is fully billed").format(reference_type, reference_name))

				if cstr(order.status) == "Closed":
					frappe.throw(_("{0} {1} is closed").format(reference_type, reference_name))

				account_currency = get_account_currency(account)
				if account_currency == self.company_currency:
					voucher_total = order.base_grand_total
					formatted_voucher_total = fmt_money(voucher_total, order.precision("base_grand_total"),
						currency=account_currency)
				else:
					voucher_total = order.grand_total
					formatted_voucher_total = fmt_money(voucher_total, order.precision("grand_total"),
						currency=account_currency)

				if flt(voucher_total) < (flt(order.advance_paid) + total):
					frappe.throw(_("Advance paid against {0} {1} cannot be greater \
						than Grand Total {2}").format(reference_type, reference_name, formatted_voucher_total))

			elif reference_type == "Employee Advance":
				employee_advance = frappe.get_doc("Employee Advance", reference_name)
				if flt(total) > 0:
					if flt(total) + flt(employee_advance.paid_amount) > flt(employee_advance.advance_amount):
						formatted_advance_amount = fmt_money(employee_advance.advance_amount, employee_advance.precision("advance_amount"),
							currency=self.company_currency)
						frappe.throw(_("Advance paid against {0} {1} cannot be greater \
							than the Advance Amount {2}").format(reference_type, reference_name, formatted_advance_amount))
				elif flt(total) < 0:
					if abs(flt(total)) > flt(employee_advance.balance_amount):
						formatted_balance = fmt_money(employee_advance.balance_amount, employee_advance.precision("balance_amount"),
							currency=self.company_currency)
						frappe.throw(_("Advance returned against {0} {1} cannot be greater \
							than the Balance Amount {2}").format(reference_type, reference_name, formatted_balance))

	def validate_invoices(self):
		"""Validate totals and docstatus for invoices"""
		for reference_name, total in self.reference_totals.items():
			reference_type = self.reference_types[reference_name]

			if reference_type in ("Sales Invoice", "Purchase Invoice", "Landed Cost Voucher", "Expense Claim"):
				invoice = frappe.db.get_value(reference_type, reference_name,
					["docstatus", "outstanding_amount"], as_dict=1)

				if invoice.docstatus != 1:
					frappe.throw(_("{0} {1} is not submitted").format(reference_type, reference_name))

				if total:
					if flt(invoice.outstanding_amount) >= 0:
						if total > flt(invoice.outstanding_amount):
							frappe.throw(_("Payment against {0} cannot be greater than Outstanding Amount {1}")
								.format(frappe.get_desk_link(reference_type, reference_name), frappe.format(invoice.outstanding_amount)))
					else:
						if total < flt(invoice.outstanding_amount):
							frappe.throw(_("Payment against {0} cannot be greater than Outstanding Amount {1}")
								.format(frappe.get_desk_link(reference_type, reference_name), frappe.format(invoice.outstanding_amount)))

	def validate_jv_party_references(self):
		for reference_name, acc_amounts in self.jv_party_references.items():
			for (account, party_type, party), amount in acc_amounts.items():
				if amount == 0:
					continue

				if amount > 0:
					bal_dr_or_cr = "credit_in_account_currency - debit_in_account_currency"
					dr_or_cr = "credit"
				else:
					bal_dr_or_cr = "debit_in_account_currency - credit_in_account_currency"
					dr_or_cr = "debit"

				jv_balance = get_balance_on_voucher("Journal Entry", reference_name, party_type, party, account,
					dr_or_cr=bal_dr_or_cr)
				if jv_balance <= 0:
					frappe.throw(_("Journal Entry {0} does not have any {1} outstanding balance for party {2}")
						.format(reference_name, dr_or_cr, party))
				else:
					amount = abs(amount)
					if amount > jv_balance:
						frappe.throw(_("Referenced amount {0} to Journal Entry {1} for party {2} is greater than the outstanding balance {3}")
							.format(amount, reference_name, party, jv_balance))

	def set_against_account(self):
		accounts_debited, accounts_credited = [], []
		for d in self.get("accounts"):
			if flt(d.debit > 0):
				accounts_debited.append(d.party_name or d.party or d.account)
			if flt(d.credit) > 0:
				accounts_credited.append(d.party_name or d.party or d.account)

		for d in self.get("accounts"):
			if flt(d.debit > 0):
				d.against_account = ", ".join(list(set(accounts_credited)))
			if flt(d.credit > 0):
				d.against_account = ", ".join(list(set(accounts_debited)))

	def validate_total_debit_and_credit(self):
		self.set_total_debit_credit()
		if self.difference:
			frappe.throw(_("Total Debit must be equal to Total Credit. The difference is {0}").format(
				self.get_formatted("difference"),
			))

	def set_total_debit_credit(self):
		self.total_debit, self.total_credit, self.difference = 0, 0, 0
		for d in self.get("accounts"):
			if d.debit and d.credit:
				frappe.throw(_("You cannot credit and debit same account at the same time"))

			self.total_debit = flt(self.total_debit) + flt(d.debit, d.precision("debit"))
			self.total_credit = flt(self.total_credit) + flt(d.credit, d.precision("credit"))

		self.difference = flt(self.total_debit, self.precision("total_debit")) - \
			flt(self.total_credit, self.precision("total_credit"))

	def validate_stock_accounts(self):
		"""With perpetual inventory, stock accounts follow the stock ledger. A Journal Entry may only post to one whose
		balance differs from its warehouses' stock value, to bring the two back in line."""
		from erpnext.accounts.general_ledger import StockAccountInvalidTransaction

		if self.flags.stock_accounting_adjustment or not cint(erpnext.is_perpetual_inventory_enabled(self.company)):
			return

		stock_accounts = {d.account for d in self.get("accounts")
			if d.account and frappe.get_cached_value("Account", d.account, "account_type") == "Stock"}

		role = get_stock_accounting_adjustment_role()
		if stock_accounts and role and role not in frappe.get_roles():
			frappe.throw(_("Only users with the role {0} can post a Journal Entry to stock account {1}. "
				"To correct a difference with the stock value, use the report {2}.").format(
					frappe.bold(_(role)),
					frappe.bold(", ".join(sorted(stock_accounts))),
					get_link_to_report("Stock and Account Value Comparison"),
				), StockAccountInvalidTransaction)

		if stock_accounts and has_waiting_stock_accounting_reposts(self.company):
			frappe.throw(_("Accounting entries of stock transactions are being updated in the background. Please try again once they are done."),
				StockAccountInvalidTransaction)

		for account in sorted(stock_accounts):
			account_balance, stock_value, _warehouses = get_stock_and_account_balance(account, self.posting_date,
				self.company)
			if account_balance == stock_value:
				frappe.throw(_("Account {0} can only be updated through stock transactions").format(
					frappe.bold(account),
				), StockAccountInvalidTransaction)

	def validate_multi_currency(self):
		alternate_currency = []
		for d in self.get("accounts"):
			account = frappe.db.get_value("Account", d.account, ["account_currency", "account_type"], as_dict=1)
			if account:
				d.account_currency = account.account_currency
				d.account_type = account.account_type

			if not d.account_currency:
				d.account_currency = self.company_currency

			if d.account_currency != self.company_currency and d.account_currency not in alternate_currency:
				alternate_currency.append(d.account_currency)

		if alternate_currency:
			if not self.multi_currency:
				frappe.throw(_("Please check Multi Currency option to allow accounts with other currency"))

		self.set_exchange_rate()

	def set_amounts_in_company_currency(self):
		for d in self.get("accounts"):
			if self.is_base_currency_only_row(d):
				continue

			d.debit_in_account_currency = flt(d.debit_in_account_currency, d.precision("debit_in_account_currency"))
			d.credit_in_account_currency = flt(d.credit_in_account_currency, d.precision("credit_in_account_currency"))

			d.debit = flt(d.debit_in_account_currency * flt(d.exchange_rate), d.precision("debit"))
			d.credit = flt(d.credit_in_account_currency * flt(d.exchange_rate), d.precision("credit"))

	def is_base_currency_only_row(self, d):
		# Exchange Rate Revaluation clears a balance left only in base currency with a row that has no amount in
		# the account's currency, so its base amounts can't be worked out from that amount
		return (
			self.voucher_type == "Exchange Rate Revaluation"
			and d.account_currency != self.company_currency
			and not flt(d.debit_in_account_currency)
			and not flt(d.credit_in_account_currency)
			and (flt(d.debit) or flt(d.credit))
		)

	def set_exchange_rate(self):
		for d in self.get("accounts"):
			if d.account_currency == self.company_currency or not d.account:
				d.exchange_rate = 1
			elif not d.exchange_rate or d.exchange_rate == 1:
				# or (d.reference_type in ("Sales Invoice", "Purchase Invoice") and d.reference_name and self.posting_date) \
				# or (d.reference_type == "Journal Entry" and d.reference_name and d.party_type and d.party and d.account):
				# Modified to include the posting date for which to retreive the exchange rate
				d.exchange_rate = get_exchange_rate(self.posting_date, d.account, d.account_currency,
					self.company, d.reference_type, d.reference_name, d.debit, d.credit, d.exchange_rate,
					d.party_type, d.party)

			if not d.exchange_rate:
				frappe.throw(_("Row {0}: Exchange Rate is mandatory").format(d.idx))

	def create_remarks(self):
		self.remark = self.user_remark

	def set_original_reference(self, unset=False):
		if self.docstatus == 0:
			for d in self.accounts:
				d.original_reference_type = None if unset else d.reference_type
				d.original_reference_name = None if unset else d.reference_name

	def set_print_format_fields(self):
		bank_amount = party_amount = total_amount = 0.0
		currency = bank_account_currency = party_account_currency = pay_to_recd_from = first_party = None
		for d in self.get("accounts"):
			if d.party_type in ["Customer", "Supplier", "Letter of Credit", "Employee"] and d.party:
				if not first_party:
					first_party = (d.party_type, d.party)
					if d.party_type == "Letter of Credit":
						name_field = "name"
					elif d.party_type == "Employee":
						name_field = "employee_name"
					else:
						name_field = "customer_name" if d.party_type == "Customer" else "supplier_name"
					pay_to_recd_from = frappe.db.get_value(d.party_type, d.party, name_field)

				if (d.party_type, d.party) == first_party:
					party_amount += (d.debit_in_account_currency or d.credit_in_account_currency)
					party_account_currency = d.account_currency

			elif frappe.db.get_value("Account", d.account, "account_type") in ["Bank", "Cash"]:
				bank_amount += (d.debit_in_account_currency or d.credit_in_account_currency)
				bank_account_currency = d.account_currency

		if pay_to_recd_from:
			self.pay_to_recd_from = pay_to_recd_from
			if bank_amount:
				total_amount = bank_amount
				currency = bank_account_currency
			else:
				total_amount = party_amount
				currency = party_account_currency

		self.set_total_amount(total_amount, currency)

	def set_total_amount(self, amt, currency):
		self.total_amount = amt
		self.total_amount_currency = currency
		from frappe.utils import money_in_words
		self.total_amount_in_words = money_in_words(amt, currency)

	def make_gl_entries(self, cancel=0, adv_adj=0):
		from erpnext.accounts.general_ledger import make_gl_entries

		gl_map = self.get_gl_entries()
		if gl_map:
			make_gl_entries(
				gl_map,
				cancel=cancel,
				adv_adj=adv_adj,
				merge_entries=False,
				from_repost=bool(self.flags.stock_accounting_adjustment),
				ignore_mandatory_dimension=self.flags.ignore_mandatory_dimension,
			)

	def get_gl_entries(self):
		gl_map = []
		# adjustments post each row's own dimensions, even if empty
		own_dimensions = get_all_dimension_fields() if self.voucher_type == ADJUSTMENT_ENTRY_TYPE else []
		for d in self.get("accounts"):
			if d.debit or d.credit:
				gl_map.append(
					self.get_gl_dict({
						"account": d.account,
						"party_type": d.party_type,
						"due_date": self.due_date,
						"party": d.party,
						"against": d.against_account,
						"debit": flt(d.debit, d.precision("debit")),
						"credit": flt(d.credit, d.precision("credit")),
						"account_currency": d.account_currency,
						"debit_in_account_currency": flt(d.debit_in_account_currency,
							d.precision("debit_in_account_currency")),
						"credit_in_account_currency": flt(d.credit_in_account_currency,
							d.precision("credit_in_account_currency")),
						"against_voucher_type": d.reference_type,
						"against_voucher": d.reference_name,
						"original_against_voucher_type": d.original_reference_type,
						"original_against_voucher": d.original_reference_name,
						"remarks": d.user_remark or self.user_remark or self.remark,
						"reference_no": d.cheque_no or self.bill_no,
						"reference_date": d.cheque_date or self.bill_date,
						"cost_center": d.cost_center or self.get("cost_center"),
						"project": d.project or self.get("project"),
						"finance_book": self.finance_book,
						**{fieldname: d.get(fieldname) for fieldname in own_dimensions},
					}, item=d),
				)
		return gl_map

	@frappe.whitelist()
	def get_balance(self):
		if not self.get("accounts"):
			frappe.msgprint(_("'Entries' cannot be empty"), raise_exception=True)
		else:
			self.total_debit, self.total_credit = 0, 0
			diff = flt(self.difference, self.precision("difference"))

			# If any row without amount, set the diff on that row
			if diff:
				blank_row = None
				for d in self.get("accounts"):
					if not d.credit_in_account_currency and not d.debit_in_account_currency and diff != 0:
						blank_row = d

				if not blank_row:
					blank_row = self.append("accounts", {})

				blank_row.exchange_rate = 1
				if diff > 0:
					blank_row.credit_in_account_currency = diff
					blank_row.credit = diff
				elif diff < 0:
					blank_row.debit_in_account_currency = abs(diff)
					blank_row.debit = abs(diff)

			self.validate_total_debit_and_credit()

	def get_outstanding_invoices(self):
		self.set("accounts", [])
		total = 0
		for d in self.get_values():
			total += flt(d.outstanding_amount, self.precision("credit", "accounts"))
			jd1 = self.append("accounts", {})
			jd1.account = d.account
			jd1.party = d.party

			if self.write_off_based_on == "Accounts Receivable":
				jd1.party_type = "Customer"
				jd1.credit_in_account_currency = flt(d.outstanding_amount, self.precision("credit", "accounts"))
				jd1.reference_type = "Sales Invoice"
				jd1.reference_name = cstr(d.name)
			elif self.write_off_based_on == "Accounts Payable":
				jd1.party_type = "Supplier"
				jd1.debit_in_account_currency = flt(d.outstanding_amount, self.precision("debit", "accounts"))
				jd1.reference_type = "Purchase Invoice"
				jd1.reference_name = cstr(d.name)

		jd2 = self.append("accounts", {})
		if self.write_off_based_on == "Accounts Receivable":
			jd2.debit_in_account_currency = total
		elif self.write_off_based_on == "Accounts Payable":
			jd2.credit_in_account_currency = total

		self.validate_total_debit_and_credit()

	def get_values(self):
		cond = " and outstanding_amount <= {0}".format(flt(self.write_off_amount)) \
			if flt(self.write_off_amount) > 0 else ""

		if self.write_off_based_on == "Accounts Receivable":
			return frappe.db.sql("""select name, debit_to as account, customer as party, outstanding_amount
				from `tabSales Invoice` where docstatus = 1 and company = %s
				and outstanding_amount > 0 %s""" % ("%s", cond), self.company, as_dict=True)
		elif self.write_off_based_on == "Accounts Payable":
			return frappe.db.sql("""select name, credit_to as account, supplier as party, outstanding_amount
				from `tabPurchase Invoice` where docstatus = 1 and company = %s
				and outstanding_amount > 0 %s""" % ("%s", cond), self.company, as_dict=True)

	def update_expense_claim(self):
		from erpnext.hr.doctype.expense_claim.expense_claim import update_reimbursed_amount
		for d in self.accounts:
			if d.reference_type == "Expense Claim" and d.reference_name:
				doc = frappe.get_doc("Expense Claim", d.reference_name)
				update_reimbursed_amount(doc)

	def update_loan(self):
		if self.paid_loan:
			paid_loan = json.loads(self.paid_loan)
			is_paid = 1 if self.docstatus < 2 else 0
			for name in paid_loan:
				frappe.db.set_value("Repayment Schedule", name, "paid", is_paid)

		for d in self.accounts:
			if d.reference_type == "Loan":
				doc = frappe.get_doc("Loan", d.reference_name)
				doc.update_total_amount_paid()
				doc.set_status(update=True)
				doc.validate_disbursement_date()
				doc.notify_update()

	def validate_credit_debit_note(self):
		if self.stock_entry:
			if frappe.db.get_value("Stock Entry", self.stock_entry, "docstatus") != 1:
				frappe.throw(_("Stock Entry {0} is not submitted").format(self.stock_entry))

			if frappe.db.exists({"doctype": "Journal Entry", "stock_entry": self.stock_entry, "docstatus": 1}):
				frappe.msgprint(_("Warning: Another {0} # {1} exists against stock entry {2}".format(self.voucher_type, self.name, self.stock_entry)))

	def validate_empty_accounts_table(self):
		if not self.get("accounts"):
			frappe.throw(_("Accounts table cannot be blank."))

	def set_account_and_party_balance(self):
		# slow for many adjustments
		if self.flags.stock_accounting_adjustment:
			return

		account_balance = {}
		party_balance = {}
		for d in self.get("accounts"):
			if d.account not in account_balance:
				account_balance[d.account] = get_balance_on(
					account=d.account,
					date=self.posting_date,
					ignore_account_permission=self.flags.ignore_permissions,
				)

			if (d.party_type, d.party) not in party_balance:
				party_balance[d.party_type, d.party] = get_balance_on(party_type=d.party_type,
					party=d.party, date=self.posting_date, company=self.company)

			d.account_balance = account_balance[d.account]
			d.party_balance = flt(party_balance[d.party_type, d.party])

	def set_party_name(self):
		for d in self.get("accounts"):
			if d.party_type and d.party:
				d.party_name = get_party_name(d.party_type, d.party)


@frappe.whitelist()
def get_default_bank_cash_account(
	company: str,
	account_type: str | None = None,
	mode_of_payment: str | None = None,
	pos_profile: str | None = None,
	account: str | None = None,
	direction: str = "incoming",
):
	if mode_of_payment:
		account = get_mode_of_payment_account(mode_of_payment, company, pos_profile=pos_profile, direction=direction)

	if not account:
		if account_type == "Bank":
			account = frappe.get_cached_value("Company", company, "default_bank_account")
		elif account_type == "Cash":
			account = frappe.get_cached_value("Company", company, "default_cash_account")

	if account:
		account_details = frappe.get_cached_value("Account", account, [
			"account_currency", "account_type",
		], as_dict=1)

		return frappe._dict({
			"account": account,
			"account_currency": account_details.account_currency,
			"account_type": account_details.account_type,
		})
	else:
		return frappe._dict()


@frappe.whitelist()
def get_payment_entry_against_order(
	dt: str,
	dn: str,
	amount: float | None = None,
	debit_in_account_currency: float | None = None,
	journal_entry: bool = False,
	bank_account: str | None = None,
):
	from erpnext.accounts.doctype.payment_entry.payment_entry import validate_payment_reference_doctype

	validate_payment_reference_doctype(dt)
	frappe.has_permission("Journal Entry", "create", throw=True)

	ref_doc = frappe.get_doc(dt, dn)

	if flt(ref_doc.per_billed, 2) > 0:
		frappe.throw(_("Can only make payment against unbilled {0}").format(dt))

	party_type, party, _party_name = ref_doc.get_billing_party()
	party_account = ref_doc.get_party_account_for_payment()
	party_account_currency = get_account_currency(party_account)
	party_account_type = erpnext.get_party_account_type(party_type)
	payment_type = "Receive" if party_account_type == "Receivable" else "Pay"
	reference_details = ref_doc.get_reference_details_for_payment(party_type, party, party_account, payment_type)

	if party_account_type == "Receivable":
		amount_field_party = "credit_in_account_currency"
		amount_field_bank = "debit_in_account_currency"
	else:
		amount_field_party = "debit_in_account_currency"
		amount_field_bank = "credit_in_account_currency"

	if not amount:
		amount = flt(reference_details.get("outstanding_amount"))

	return get_payment_journal_entry(ref_doc, {
		"party_type": party_type,
		"party_account": party_account,
		"party_account_currency": party_account_currency,
		"amount_field_party": amount_field_party,
		"amount_field_bank": amount_field_bank,
		"amount": amount,
		"debit_in_account_currency": debit_in_account_currency,
		"remarks": "Advance Payment received against {0} {1}".format(dt, dn),
		"bank_account": bank_account,
		"journal_entry": journal_entry,
	})


@frappe.whitelist()
def get_payment_entry_against_invoice(
	dt: str,
	dn: str,
	amount: float | None = None,
	debit_in_account_currency: float | None = None,
	journal_entry: bool = False,
	bank_account: str | None = None,
):
	from erpnext.accounts.doctype.payment_entry.payment_entry import validate_payment_reference_doctype

	validate_payment_reference_doctype(dt)
	frappe.has_permission("Journal Entry", "create", throw=True)

	ref_doc = frappe.get_doc(dt, dn)

	party_type, party, _party_name = ref_doc.get_billing_party()
	party_account = ref_doc.get_party_account_for_payment()
	party_account_currency = get_account_currency(party_account)
	party_account_type = erpnext.get_party_account_type(party_type)

	payment_type = "Receive" if party_account_type == "Receivable" else "Pay"
	if dt == "Sales Invoice" and ref_doc.outstanding_amount < 0:
		payment_type = "Pay"
	if dt == "Purchase Invoice" and ref_doc.outstanding_amount < 0:
		payment_type = "Receive"

	reference_details = ref_doc.get_reference_details_for_payment(party_type, party, party_account, payment_type)
	outstanding_amount = flt(reference_details.get("outstanding_amount"))
	if not amount:
		amount = abs(outstanding_amount)

	if payment_type == "Receive":
		amount_field_party = "credit_in_account_currency"
		amount_field_bank = "debit_in_account_currency"
	else:
		amount_field_party = "debit_in_account_currency"
		amount_field_bank = "credit_in_account_currency"

	return get_payment_journal_entry(ref_doc, {
		"party_type": party_type,
		"party_account": party_account,
		"party_account_currency": party_account_currency,
		"amount_field_party": amount_field_party,
		"amount_field_bank": amount_field_bank,
		"amount": amount,
		"debit_in_account_currency": debit_in_account_currency,
		"remarks": "Payment received against {0} {1}. {2}".format(dt, dn, ref_doc.remarks),
		"bank_account": bank_account,
		"journal_entry": journal_entry,
	})


def get_payment_journal_entry(ref_doc, args):
	cost_center = ref_doc.get("cost_center") or frappe.get_cached_value("Company", ref_doc.company, "cost_center")
	exchange_rate = 1
	if args.get("party_account"):
		# Modified to include the posting date for which the exchange rate is required.
		# Assumed to be the posting date in the reference document
		exchange_rate = get_exchange_rate(ref_doc.get("posting_date") or ref_doc.get("transaction_date"),
			args.get("party_account"), args.get("party_account_currency"),
			ref_doc.company, ref_doc.doctype, ref_doc.name)

	je = frappe.new_doc("Journal Entry")
	je.update({
		"voucher_type": "Bank Entry",
		"company": ref_doc.company,
		"branch": ref_doc.get("branch"),
		"remark": args.get("remarks"),
	})

	party_row = je.append("accounts", {
		"account": args.get("party_account"),
		"party_type": args.get("party_type"),
		"party": ref_doc.get("bill_to") or ref_doc.get(scrub(args.get("party_type"))),
		"cost_center": cost_center,
		"account_type": frappe.db.get_value("Account", args.get("party_account"), "account_type"),
		"account_currency": args.get("party_account_currency") or
							get_account_currency(args.get("party_account")),
		"balance": get_balance_on(args.get("party_account")),
		"party_balance": get_balance_on(party=args.get("party"), party_type=args.get("party_type")),
		"exchange_rate": exchange_rate,
		args.get("amount_field_party"): args.get("amount"),
		"reference_type": ref_doc.doctype,
		"reference_name": ref_doc.name,
	})

	bank_row = je.append("accounts")

	# Make it bank_details
	bank_account = get_default_bank_cash_account(ref_doc.company, "Bank", account=args.get("bank_account"))
	if bank_account:
		bank_row.update(bank_account)
		# Modified to include the posting date for which the exchange rate is required.
		# Assumed to be the posting date of the reference date
		bank_row.exchange_rate = get_exchange_rate(ref_doc.get("posting_date")
			or ref_doc.get("transaction_date"), bank_account["account"],
			bank_account["account_currency"], ref_doc.company)

	bank_row.cost_center = cost_center

	amount = args.get("debit_in_account_currency") or args.get("amount")

	if bank_row.account_currency == args.get("party_account_currency"):
		bank_row.set(args.get("amount_field_bank"), amount)
	else:
		bank_row.set(args.get("amount_field_bank"), amount * exchange_rate)

	# Multi currency check again
	if party_row.account_currency != ref_doc.company_currency \
		or (bank_row.account_currency and bank_row.account_currency != ref_doc.company_currency):
			je.multi_currency = 1

	frappe.utils.call_hook_method("get_payment_journal_entry", ref_doc, args, je)

	je.set_amounts_in_company_currency()
	je.set_total_debit_credit()
	je.set_party_name()

	return je if args.get("journal_entry") else je.as_dict()


@frappe.whitelist()
def get_opening_accounts(company: str):
	"""get all balance sheet accounts for opening entry"""
	check_form_permission("Journal Entry")

	accounts = frappe.db.sql_list("""select
			name from tabAccount
		where
			is_group=0 and report_type='Balance Sheet' and company={0} and
			name not in (select distinct account from tabWarehouse where
			account is not null and account != '')
		order by name asc""".format(frappe.db.escape(company)))

	return [{"account": a, "balance": get_balance_on(a)} for a in accounts]


def get_outstanding_journal_entries(party_account, party_type, party, txt, start, page_len):
	if erpnext.get_party_account_type(party_type) == "Receivable":
		bal_dr_or_cr = "gle_je.credit_in_account_currency - gle_je.debit_in_account_currency"
		payment_dr_or_cr = "gle_payment.debit_in_account_currency - gle_payment.credit_in_account_currency"
	else:
		bal_dr_or_cr = "gle_je.debit_in_account_currency - gle_je.credit_in_account_currency"
		payment_dr_or_cr = "gle_payment.credit_in_account_currency - gle_payment.debit_in_account_currency"

	return frappe.db.sql("""
		select je.name, je.posting_date, je.user_remark,
			ifnull(sum({bal_dr_or_cr}), 0) - (
				select ifnull(sum({payment_dr_or_cr}), 0)
				from `tabGL Entry` gle_payment
				where
					gle_payment.against_voucher_type = gle_je.voucher_type
					and gle_payment.against_voucher = gle_je.voucher_no
					and gle_payment.party_type = gle_je.party_type
					and gle_payment.party = gle_je.party
					and gle_payment.account = gle_je.account
					and abs({payment_dr_or_cr}) > 0
			) as balance
		from `tabGL Entry` gle_je
		inner join `tabJournal Entry` je on je.name = gle_je.voucher_no
		where
			gle_je.party_type = %(party_type)s and gle_je.party = %(party)s and gle_je.account = %(account)s
			and gle_je.voucher_type = 'Journal Entry' and (gle_je.against_voucher = '' or gle_je.against_voucher is null)
			and abs({bal_dr_or_cr}) > 0
			and je.name like %(txt)s
		group by gle_je.voucher_no
		having abs(balance) > 0.005
		order by gle_je.posting_date limit %(start)s, %(page_len)s""".format(
	bal_dr_or_cr=bal_dr_or_cr,
	payment_dr_or_cr=payment_dr_or_cr,
	), {
		"party_type": party_type,
		"party": party,
		"account": party_account,
		"txt": "%{0}%".format(txt),
		"start": start,
		"page_len": page_len,
	}, as_dict=1)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_against_jv(doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None):
	check_form_permission("Journal Entry", "Payment Entry")

	if filters.get("account") and filters.get("party_type") and filters.get("party"):
		res = get_outstanding_journal_entries(filters.get("account"), filters.get("party_type"), filters.get("party"), txt, start, page_len)
		return [[jv.name, jv.posting_date, _("Balance: {0}").format(jv.balance), jv.user_remark] for jv in res]
	else:
		return frappe.db.sql("""
			select jv.name, jv.posting_date, jv.user_remark
			from `tabJournal Entry` jv, `tabJournal Entry Account` jv_detail
			where jv_detail.parent = jv.name and jv_detail.account = %s and ifnull(jv_detail.party, '') = %s
			and (jv_detail.reference_type is null or jv_detail.reference_type = '')
			and jv.docstatus = 1 and jv.`{0}` like %s
			order by jv.name desc
			limit %s, %s
		""".format(searchfield), (
			filters.get("account"), cstr(filters.get("party")), "%{0}%".format(txt), start, page_len),
		)


@frappe.whitelist()
def get_outstanding(
	doctype: str,
	docname: str,
	company: str | None = None,
	account: str | None = None,
	account_currency: str | None = None,
	party_type: str | None = None,
	party: str | None = None,
):
	if not frappe.has_permission("Account"):
		frappe.msgprint(_("No Permission"), raise_exception=1)

	company_currency = erpnext.get_company_currency(company)

	if doctype == "Journal Entry":
		against_jv_amount = get_balance_on_voucher("Journal Entry", docname, party_type,
			party, account, dr_or_cr="debit_in_account_currency - credit_in_account_currency")

		amount_field = "credit_in_account_currency" if against_jv_amount >= 0 else "debit_in_account_currency"
		return {
			amount_field: abs(against_jv_amount),
		}

	elif doctype in ("Sales Invoice", "Purchase Invoice", "Landed Cost Voucher"):
		fields = ["outstanding_amount", "conversion_rate"]
		if doctype == "Landed Cost Voucher":
			party_type = "Supplier"
			party_field = "party"
			fields.append("party_type")
		else:
			party_type = "Customer" if doctype == "Sales Invoice" else "Supplier"
			party_field = scrub(party_type)

		account_field = "debit_to" if doctype == "Sales Invoice" else "credit_to"
		fields.append(account_field)
		fields.append(party_field)
		if doctype == "Purchase Invoice":
			fields.append("letter_of_credit")
		if doctype == "Sales Invoice":
			fields.append("bill_to")

		invoice = frappe.db.get_value(doctype, docname, fields, as_dict=1)
		if invoice.get("party_type"):
			party_type = invoice.get("party_type")
		if invoice.get("letter_of_credit"):
			party_type = "Letter of Credit"
			party_field = "letter_of_credit"
		if invoice.get("bill_to"):
			party_field = "bill_to"

		exchange_rate = invoice.conversion_rate if (account_currency != company_currency) else 1

		if doctype == "Sales Invoice":
			amount_field = "credit_in_account_currency" \
				if flt(invoice.outstanding_amount) > 0 else "debit_in_account_currency"
		else:
			amount_field = "debit_in_account_currency" \
				if flt(invoice.outstanding_amount) > 0 else "credit_in_account_currency"

		return {
			amount_field: abs(flt(invoice.outstanding_amount)),
			"exchange_rate": exchange_rate,
			"party_type": party_type,
			"party": invoice.get(party_field),
			"account": invoice.get(account_field),
		}

	elif doctype in ("Employee Advance", "Expense Claim"):
		account_field = "advance_account" if doctype == "Employee Advance" else "payable_account"
		balance_field = "balance_amount" if doctype == "Employee Advance" else "outstanding_amount"
		details = frappe.db.get_value(doctype, docname, ["employee", account_field, balance_field], as_dict=1)

		balance_amount = details.get(balance_field) if doctype == "Expense Claim" \
			else -1 * flt(details.get(balance_field))
		amount_field = "debit_in_account_currency" \
			if flt(balance_amount) > 0 else "credit_in_account_currency"

		return {
			amount_field: abs(balance_amount),
			"party_type": "Employee",
			"party": details.get("employee"),
			"account": details.get(account_field),
		}


@frappe.whitelist()
def get_party_account_and_balance(
	company: str,
	party_type: str,
	party: str,
	date: str | datetime.date | None,
	cost_center: str | None = None,
	account: str | None = None,
):
	if not frappe.has_permission("Account"):
		frappe.msgprint(_("No Permission"), raise_exception=1)

	if not account:
		account = get_party_account(party_type, party, company)

	account_currency = get_account_currency(account)

	account_balance = get_balance_on(account=account, cost_center=cost_center, date=date)
	party_balance = get_balance_on(party_type=party_type, party=party, company=company, cost_center=cost_center, date=date)
	party_name = get_party_name(party_type, party)

	out = {
		"account": account,
		"balance": account_balance,
		"party_balance": party_balance,
		"party_name": party_name,
		"account_currency": account_currency,
	}
	return out


@frappe.whitelist()
def get_account_balance_and_party_type(
	account: str,
	date: str | datetime.date | None,
	company: str,
	debit: float | None = None,
	credit: float | None = None,
	exchange_rate: float | None = None,
	cost_center: str | None = None,
):
	"""Returns dict of account balance and party type to be set in Journal Entry on selection of account."""
	if not frappe.has_permission("Account"):
		frappe.msgprint(_("No Permission"), raise_exception=1)

	company_currency = erpnext.get_company_currency(company)
	account_details = frappe.db.get_value("Account", account, ["account_type", "account_currency", "party_type"], as_dict=1)

	if not account_details:
		return

	letter_of_credit_accounts = frappe.get_cached_value("Company", {"company_name": company},
		["default_letter_of_credit_account"])
	employee_accounts = [frappe.get_cached_value("Company", {"company_name": company}, "default_employee_advance_account")]
	employee_accounts += frappe.get_all("Loan Type", filters={"loan_account": ["is", "set"]}, pluck="loan_account")

	# An account set for a party type keeps it, even if it's also a loan type's account
	if account_details.party_type:
		party_type = account_details.party_type
	elif account in employee_accounts:
		party_type = "Employee"
	elif account in letter_of_credit_accounts:
		party_type = "Letter of Credit"
	elif account_details.account_type == "Receivable":
		party_type = "Customer"
	elif account_details.account_type == "Payable":
		party_type = "Supplier"
	else:
		party_type = ""

	grid_values = {
		"balance": get_balance_on(account, date, cost_center=cost_center),
		"party_type": party_type,
		"account_type": account_details.account_type,
		"account_currency": account_details.account_currency or company_currency,

		# The date used to retreive the exchange rate here is the date passed in
		# as an argument to this function. It is assumed to be the date on which the balance is sought
		"exchange_rate": get_exchange_rate(date, account, account_details.account_currency,
			company, debit=debit, credit=credit, exchange_rate=exchange_rate),
	}

	# un-set party if not party type
	if not party_type:
		grid_values["party"] = ""

	return grid_values


@frappe.whitelist()
def get_exchange_rate(
	posting_date: str | datetime.date | None,
	account: str | None = None,
	account_currency: str | None = None,
	company: str | None = None,
	reference_type: str | None = None,
	reference_name: str | None = None,
	debit: float | None = None,
	credit: float | None = None,
	exchange_rate: float | None = None,
	party_type: str | None = None,
	party: str | None = None,
):
	from erpnext.setup.utils import get_exchange_rate
	account_details = frappe.db.get_value("Account", account,
		["account_type", "root_type", "account_currency", "company"], as_dict=1)

	if not account_details:
		frappe.throw(_("Please select correct account"))

	if not company:
		company = account_details.company

	if not account_currency:
		account_currency = account_details.account_currency

	company_currency = erpnext.get_company_currency(company)

	if account_currency != company_currency:
		if reference_type in ("Sales Invoice", "Purchase Invoice", "Landed Cost Voucher") and reference_name:
			exchange_rate = frappe.db.get_value(reference_type, reference_name, "conversion_rate")
		elif reference_type == "Journal Entry" and reference_name and party_type and party:
			exchange_rate = get_average_party_exchange_rate_on_journal_entry(reference_name, party_type, party, account)

		# The date used to retreive the exchange rate here is the date passed
		# in as an argument to this function.
		elif (not exchange_rate or flt(exchange_rate) == 1) and account_currency and posting_date:
			exchange_rate = get_exchange_rate(account_currency, company_currency, posting_date)
	else:
		exchange_rate = 1

	# don't return None or 0 as it is multipled with a value and that value could be lost
	return exchange_rate or 1


def get_average_party_exchange_rate_on_journal_entry(jv_name, party_type, party, account):
	res = frappe.db.sql("""
		select ifnull(
			sum(jv_detail.debit - jv_detail.credit) / sum(jv_detail.debit_in_account_currency - jv_detail.credit_in_account_currency),
			avg(jv_detail.exchange_rate)
		)
		from `tabJournal Entry` jv, `tabJournal Entry Account` jv_detail
		where
			jv_detail.parent = jv.name
			and jv.name = %(jv_name)s
			and jv_detail.account = %(account)s
			and jv_detail.party_type = %(party_type)s
			and jv_detail.party = %(party)s
			and (jv_detail.reference_type is null or jv_detail.reference_type = '')
		""", {
		"jv_name": jv_name,
		"account": account,
		"party_type": party_type,
		"party": party,
	})
	return flt(res[0][0]) if res else 1.0


@frappe.whitelist()
def get_average_exchange_rate(
	account: str,
	from_currency: str,
	to_currency: str,
	transaction_date: str | datetime.date | None,
):
	from erpnext.setup.utils import get_exchange_rate

	exchange_rate = 0
	bank_balance_in_account_currency = get_balance_on(account)
	if bank_balance_in_account_currency > 0:
		bank_balance_in_company_currency = get_balance_on(account, in_account_currency=False)
		exchange_rate = bank_balance_in_company_currency / bank_balance_in_account_currency
	else:
		exchange_rate = get_exchange_rate(from_currency, to_currency, transaction_date)

	return exchange_rate


@frappe.whitelist()
def make_inter_company_journal_entry(name: str, voucher_type: str, company: str):
	from frappe.model.mapper import get_mapped_doc

	def postprocess(source, target):
		target.set_amounts_in_company_currency()
		target.set_total_debit_credit()
		target.set_party_name()

	def set_company(source, target, source_parent, target_parent):
		target.posting_date = source.posting_date
		target.company = company
		target.voucher_type = voucher_type

	def update_accounts(source, target, source_parent, target_parent):
		source_company = frappe.get_cached_doc("Company", source_parent.company)
		target_company = frappe.get_cached_doc("Company", target_parent.company)

		other_company_account = get_other_company_account(source.account, target_company.name)
		if other_company_account:
			target.account = other_company_account

		if source.party:
			if source.party_type == "Customer":
				source_customer = frappe.get_cached_doc("Customer", source.party)
				if source_customer.is_internal_customer and source_customer.represents_company == target_company.name:
					supplier = frappe.db.get_value("Supplier",
						{"disabled": 0, "is_internal_supplier": 1, "represents_company": source_company.name}, "name")
					if supplier:
						target.party_type = "Supplier"
						target.party = supplier
						target.account = get_party_account(target.party_type, target.party, target_company.name, currency=source.account_currency)

			elif source.party_type == "Supplier":
				source_supplier = frappe.get_cached_doc("Supplier", source.party)
				if source_supplier.is_internal_supplier and source_supplier.represents_company == target_company.name:
					customer = frappe.db.get_value("Customer",
						{"disabled": 0, "is_internal_customer": 1, "represents_company": source_company.name}, "name")
					if customer:
						target.party_type = "Customer"
						target.party = customer
						target.account = get_party_account(target.party_type, target.party, target_company.name, currency=source.account_currency)

	doclist = get_mapped_doc("Journal Entry", name, {
		"Journal Entry": {
			"doctype": "Journal Entry",
			"validation": {
				"docstatus": ["=", 1],
			},
			"field_map": {
				"name": "inter_company_reference",
				"posting_date": "posting_date",
			},
			"field_no_map": [
				"company",
				"cost_center",
				"letter_head",
			],
			"postprocess": set_company,
		},
		"Journal Entry Account": {
			"doctype": "Journal Entry Account",
			"field_map": {
				"debit_in_account_currency": "credit_in_account_currency",
				"credit_in_account_currency": "debit_in_account_currency",
				"party_type": "party_type",
				"party": "party",
			},
			"field_no_map": [
				"account",
				"account_balance",
				"account_currency",
				"cost_center",
				"party_balance",
				"reference_type",
				"reference_name",
				"bank_account",
				"cheque_no",
				"cheque_date",
				"debit",
				"credit",
			],
			"postprocess": update_accounts,
		},
	}, None, postprocess)

	return doclist


@frappe.whitelist()
def make_reverse_journal_entry(source_name: str, target_doc: str | Document | None = None):
	from frappe.model.mapper import get_mapped_doc

	def update_accounts(source, target, source_parent, target_parent):
		target.reference_type = "Journal Entry"
		target.reference_name = source_parent.name

	doclist = get_mapped_doc("Journal Entry", source_name, {
		"Journal Entry": {
			"doctype": "Journal Entry",
			"validation": {
				"docstatus": ["=", 1],
			},
			"field_no_map": ["inter_company_reference"],
		},
		"Journal Entry Account": {
			"doctype": "Journal Entry Account",
			"field_map": {
				"account_currency": "account_currency",
				"exchange_rate": "exchange_rate",
				"debit_in_account_currency": "credit_in_account_currency",
				"debit": "credit",
				"credit_in_account_currency": "debit_in_account_currency",
				"credit": "debit",
			},
			"postprocess": update_accounts,
		},
	}, target_doc)

	return doclist


@frappe.whitelist()
def get_other_company_accounts_and_cost_centers(
	target_company: str,
	accounts: str | list | None = None,
	cost_centers: str | list | None = None,
):
	out = frappe._dict({
		"accounts": {},
		"cost_centers": {},
		"default_cost_center": frappe.get_cached_value("Company", target_company, "cost_center"),
	})

	if not accounts:
		accounts = []
	if not cost_centers:
		cost_centers = []

	if isinstance(accounts, str):
		accounts = json.loads(accounts)
	if isinstance(cost_centers, str):
		cost_centers = json.loads(cost_centers)

	accounts = set(accounts)
	cost_centers = set(cost_centers)

	for source_account in accounts:
		target_account = get_other_company_account(source_account, target_company)
		if target_account:
			out.accounts[source_account] = target_account

	for source_cost_center in cost_centers:
		target_cost_center = get_other_company_cost_center(source_cost_center, target_company)
		if target_cost_center:
			out.cost_centers[source_cost_center] = target_cost_center

	return out


@frappe.whitelist()
def get_other_company_account(source_account: str | None, target_company: str | None):
	if not source_account or not target_company:
		return None

	source_account_doc = frappe.get_cached_doc("Account", source_account)
	if source_account_doc.company == target_company:
		return source_account

	source_company_doc = frappe.get_cached_doc("Company", source_account_doc.company)
	target_company_doc = frappe.get_cached_doc("Company", target_company)

	# Look for company linked account in target company
	for df in source_company_doc.meta.fields:
		if df.fieldtype != "Link" or df.options != "Account":
			continue
		if source_company_doc.get(df.fieldname) != source_account:
			continue

		company_field = df.fieldname
		target_company_linked_account = target_company_doc.get(company_field)
		if target_company_linked_account:
			return target_company_linked_account

	# Look for same name and type in other company
	return frappe.db.get_value("Account", {
		"account_name": source_account_doc.account_name,
		"company": target_company,
		"account_type": source_account_doc.account_type,
		"is_group": source_account_doc.is_group,
	})


@frappe.whitelist()
def get_other_company_cost_center(source_cost_center: str | None, target_company: str | None):
	if not source_cost_center or not target_company:
		return None

	source_cost_center_doc = frappe.get_cached_doc("Cost Center", source_cost_center)
	if source_cost_center_doc.company == target_company:
		return source_cost_center

	# Look for same name and type in other company
	similar_cost_center = frappe.db.get_value("Cost Center", {
		"cost_center_name": source_cost_center_doc.cost_center_name,
		"company": target_company,
		"is_group": source_cost_center_doc.is_group,
	})
	if similar_cost_center:
		return similar_cost_center

	return frappe.get_cached_value("Company", target_company, "cost_center")
