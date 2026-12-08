# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import datetime

import frappe
from crm.crm.utils import get_primary_address, get_primary_contact, render_address
from frappe import _, scrub
from frappe.model.document import Document
from frappe.model.naming import make_autoname
from frappe.utils import cint, comma_or, cstr, flt, getdate, nowdate

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
	get_accounting_dimensions,
	get_all_dimension_fields,
	get_all_valid_dimension_fields,
)
from erpnext.accounts.doctype.bank_account.bank_account import get_bank_account_details, get_party_bank_account
from erpnext.accounts.doctype.journal_entry.journal_entry import get_default_bank_cash_account
from erpnext.accounts.doctype.mode_of_payment.mode_of_payment import get_mode_of_payment_account
from erpnext.accounts.doctype.payment_reconciliation.payment_reconciliation import get_outstanding_invoices
from erpnext.accounts.doctype.pos_profile.pos_profile import get_pos_profile, is_cashier
from erpnext.accounts.general_ledger import make_gl_entries
from erpnext.accounts.party import _get_contact_details, get_party_account, get_party_name
from erpnext.accounts.utils import get_account_currency, get_advance_against_voucher_types, get_balance_on
from erpnext.controllers.accounts_controller import (
	AccountsController,
	get_supplier_block_status,
	has_advance_entry_reference_to_unlink,
)
from erpnext.controllers.transaction_controller import validate_taxes_and_charges
from erpnext.permissions import check_form_permission
from erpnext.setup.utils import get_exchange_rate


class InvalidPaymentEntry(frappe.ValidationError):
	pass


class PaymentEntry(AccountsController):
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self.setup_party_account_field()

	def get_feed(self):
		currency = self.paid_to_account_currency if self.payment_type == "Receive" else self.paid_from_account_currency
		amount_field = "received_amount" if self.payment_type == "Receive" else "paid_amount"
		return _("{0}: {1} {2}").format(self.payment_type, currency, self.get_formatted(amount_field))

	def setup_party_account_field(self):
		self.party_account_field = None
		self.party_account = None
		self.party_account_currency = None

		if self.payment_type == "Receive":
			self.party_account_field = "paid_from"
			self.party_account = self.paid_from
			self.party_account_currency = self.paid_from_account_currency

		elif self.payment_type == "Pay":
			self.party_account_field = "paid_to"
			self.party_account = self.paid_to
			self.party_account_currency = self.paid_to_account_currency

	def before_validate_links(self):
		if self.docstatus == 0:
			self.set_original_reference(unset=True)

	def before_validate(self):
		self.set_cashier(force=True)

	def validate(self):
		self.setup_party_account_field()
		self.set_missing_values(for_validate=True)
		self.validate_payment_type()
		self.validate_pos()
		self.validate_party_details()
		self.validate_bank_accounts()
		self.validate_company_and_party_bank_accounts()
		self.set_exchange_rate()
		self.validate_mandatory()
		self.validate_reference_documents()
		self.set_refund_amount()
		self.set_amounts()
		self.clear_unallocated_reference_document_rows()
		self.validate_payment_against_negative_invoice()
		self.set_title()
		self.validate_duplicate_entry()
		self.validate_allocated_amount()
		self.ensure_supplier_is_not_blocked(is_payment=True)
		self.set_status()
		self.set_original_reference()

	def before_submit(self):
		self.auto_generate_reference_no()
		self.validate_transaction_reference()
		self.set_remarks()

	def on_submit(self):
		if self.difference_amount:
			frappe.throw(_("Difference Amount must be zero"))
		self.make_gl_entries()
		self.update_expense_claim()
		self.set_missing_reference_details()
		self.update_payment_schedule()
		self.update_project()
		self.update_payment_request_status()
		self.set_status()

	def on_cancel(self):
		self.make_gl_entries(cancel=1)
		self.update_expense_claim()
		self.set_missing_reference_details()
		self.unlink_advance_entry_references()
		self.update_payment_schedule(cancel=1)
		self.update_project()
		self.update_payment_request_status()
		self.set_status(update=True)
		self.db_set("clearance_date", None)

	def on_gl_against_voucher(self, account, party_type, party, on_cancel):
		if not party_type or not party:
			return

		self.setup_party_account_field()
		self.set_refund_amount()
		self.set_unallocated_amount()

		self.db_set({
			"refund_amount": self.refund_amount,
			"unallocated_amount": self.unallocated_amount,
		})
		self.notify_update()

	def get_party_account(self):
		self.setup_party_account_field()
		return self.party_account

	def get_party_account_for_taxes(self):
		if self.payment_type == "Receive":
			return self.paid_to
		elif self.payment_type in ("Pay", "Internal Transfer"):
			return self.paid_from

	def get_reference_details_for_payment(self, party_type, party, account, payment_type):
		self.setup_party_account_field()

		total_amount = self.paid_amount_after_tax if self.payment_type == "Receive" else self.received_amount_after_tax
		outstanding_amount = self.unallocated_amount

		party_account_type = erpnext.get_party_account_type(self.party_type)
		negative_payment_type = "Receive" if party_account_type == "Receivable" else "Pay"
		if self.payment_type == negative_payment_type:
			total_amount *= -1
			outstanding_amount *= -1

		return {
			"total_amount": total_amount,
			"outstanding_amount": outstanding_amount,
			"exchange_rate": self.get_party_exchange_rate(),
			"posting_date": self.posting_date,
		}

	def postprocess_after_mapping(self, reset_taxes=False):
		if is_cashier():
			self.is_pos = 1

		self.setup_party_account_field()
		self.set_missing_values()

		if reset_taxes:
			self.reset_taxes_and_charges()

		self.set_exchange_rate()
		self.set_amounts()

	def update_payment_request_status(self):
		payment_requests = set()
		if self.payment_request:
			payment_requests.add(self.payment_request)

		reference_documents = set()
		for ref in self.references:
			if ref.reference_doctype and ref.reference_name:
				reference_documents.add((ref.reference_doctype, ref.reference_name))

		if reference_documents:
			payment_request_by_reference = frappe.db.sql_list("""
				select name
				from `tabPayment Request`
				where (reference_doctype, reference_name) in %s and docstatus = 1
			""", [reference_documents])

			for payment_request in payment_request_by_reference:
				payment_requests.add(payment_request)

		for payment_request_name in payment_requests:
			pay_req_doc = frappe.get_doc("Payment Request", payment_request_name)
			pay_req_doc.set_status(update=True)
			pay_req_doc.notify_update()

	def validate_duplicate_entry(self):
		reference_names = []
		for d in self.get("references"):
			if (d.reference_doctype, d.reference_name, cstr(d.payment_term)) in reference_names:
				frappe.throw(_("Row #{0}: Duplicate entry in References {1} {2}")
					.format(d.idx, d.reference_doctype, d.reference_name))
			reference_names.append((d.reference_doctype, d.reference_name, cstr(d.payment_term)))

	def set_bank_account_data(self):
		if self.bank_account:
			bank_data = get_bank_account_details(self.bank_account)

			field = "paid_from" if self.payment_type == "Pay" else "paid_to"

			self.bank = bank_data.bank
			self.bank_account_no = bank_data.bank_account_no

			if not self.get(field):
				self.set(field, bank_data.account)

	def validate_allocated_amount(self):
		for d in self.get("references"):
			invalid = False
			if flt(d.outstanding_amount) >= 0:
				if flt(d.allocated_amount) > flt(d.outstanding_amount):
					invalid = True
			else:
				if flt(d.allocated_amount) < flt(d.outstanding_amount):
					invalid = True

			if invalid:
				frappe.throw(_("Row #{0}: Allocated Amount of {1} against {2} is greater than its Outstanding Amount {3}.")
					.format(d.idx, flt(d.allocated_amount), d.reference_name, flt(d.outstanding_amount)))

	def unlink_advance_entry_references(self):
		for ref in self.references:
			if not ref.reference_doctype or not ref.reference_name:
				continue

			if has_advance_entry_reference_to_unlink(
				invoice_type=ref.reference_doctype,
				invoice_no=ref.reference_name,
				reference_type=self.doctype,
				reference_name=self.name,
				validate_permissions=True,
			):
				doc = frappe.get_doc(ref.reference_doctype, ref.reference_name)
				doc.unlink_advance_entries(self.doctype, self.name)

	@frappe.whitelist()
	def set_missing_values(self, for_validate: bool | None = False):
		if self.payment_type == "Internal Transfer":
			for field in ("party", "party_balance", "total_allocated_amount", "base_total_allocated_amount", "unallocated_amount"):
				self.set(field, None)
			self.references = []

		self.set_pos_fields(for_validate=for_validate)
		self.set_missing_party_details()
		self.set_missing_account_details()
		self.set_missing_reference_details()

	def set_pos_fields(self, for_validate=False):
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
		if pos:
			force_fields = ["tax_category", "company_address", "branch"]
			missing_fields = ["letter_head", "company", "cost_center"]

			for fieldname in force_fields:
				if pos.get(fieldname):
					self.set(fieldname, pos.get(fieldname))

			for fieldname in missing_fields:
				if pos.get(fieldname) and not self.get(fieldname):
					self.set(fieldname, pos.get(fieldname))

			# fetch taxes
			if pos.taxes_and_charges and not self.sales_taxes_and_charges_template:
				self.sales_taxes_and_charges_template = pos.taxes_and_charges
			if self.sales_taxes_and_charges_template and not len(self.get("taxes")):
				self.set_taxes_and_charges()

			if self.mode_of_payment:
				account = get_mode_of_payment_account(
					self.mode_of_payment,
					self.company,
					pos_profile=self.pos_profile,
					direction="incoming" if self.payment_type == "Receive" else "outgoing",
				)
				if for_validate and not account:
					frappe.throw(_("Please configure account for Mode of Payment {0}").format(self.mode_of_payment))

				if self.payment_type == "Receive":
					self.paid_to = account
				else:
					self.paid_from = account

	def validate_pos(self):
		# cashier = self.cashier or frappe.session.user
		# if is_cashier(cashier) and not self.is_pos:
		# 	frappe.throw(_("User {0} is cashier, payment must be a POS payment").format(frappe.bold(cashier)))

		if self.is_pos and not self.pos_profile:
			frappe.throw(_("POS Profile is mandatory for POS Payment"))

		self.validate_pos_is_open(throw=True)

		if self.is_pos and not self.mode_of_payment:
			frappe.throw(_("Mode of Payment is mandatory for POS Payment"))

	def validate_pos_is_open(self, throw=True):
		if frappe.flags.from_payment_gateway and not throw:
			return

		try:
			self.defer_pos_closing = 0
			super().validate_pos_is_open(throw=throw)
		except frappe.ValidationError:
			if frappe.flags.from_payment_gateway:
				self.defer_pos_closing = 1
			else:
				raise

	def set_missing_party_details(self):
		if self.party_type and self.party:
			self.party_name = get_party_name(self.party_type, self.party)

			if not self.get("party_balance"):
				self.party_balance = get_balance_on(
					party_type=self.party_type,
					party=self.party,
					date=self.posting_date,
					company=self.company,
				)

			if not self.get("party_account"):
				party_account = get_party_account(self.party_type, self.party, self.company)
				self.set(self.party_account_field, party_account)
				self.party_account = party_account

			if self.party_type in ("Customer", "Supplier"):
				self.tax_id = frappe.get_cached_value(self.party_type, self.party, "tax_id")
				self.tax_cnic = frappe.get_cached_value(self.party_type, self.party, "tax_cnic")
			else:
				self.tax_id = None
				self.tax_cnic = None

			if not self.contact_person:
				self.contact_person = get_primary_contact(self.party_type, self.party)

			if not self.party_address:
				self.party_address = get_primary_address(self.party_type, self.party)

		if self.contact_person:
			contact_details = _get_contact_details(self.contact_person, project=self.project)
			for k, v in contact_details.items():
				if self.meta.has_field(k):
					self.set(k, v)

		if self.party_address:
			self.address_display = render_address(self.party_address)

	def set_missing_account_details(self):
		if self.paid_from:
			acc = get_account_details(self.paid_from, self.posting_date, self.cost_center)
			self.paid_from_account_currency = acc.account_currency
			self.paid_from_account_balance = acc.account_balance
			self.accoount_paid_from_type = acc.account_type

		if self.paid_to:
			acc = get_account_details(self.paid_to, self.posting_date, self.cost_center)
			self.paid_to_account_currency = acc.account_currency
			self.paid_to_account_balance = acc.account_balance
			self.accoount_paid_to_type = acc.account_type

		self.party_account_currency = self.paid_from_account_currency if self.payment_type == "Receive" else self.paid_to_account_currency

		self.mode_of_payment_type = frappe.get_cached_value("Mode of Payment", self.mode_of_payment, "type")

	def set_missing_reference_details(self):
		if not self.party_type or not self.party:
			return

		for d in self.get("references"):
			if d.allocated_amount:
				self.set_reference_row_details(d)

	def set_reference_row_details(self, row):
		ref_details = get_reference_details(
			row.reference_doctype,
			row.reference_name,
			self.party_account_currency,
			self.party_type,
			self.party,
			self.paid_from if self.payment_type == "Receive" else self.paid_to,
			self.payment_type,
		)

		for field, value in ref_details.items():
			if row.meta.has_field(field):
				row.set(field, value)

	def validate_payment_type(self):
		if self.payment_type not in ("Receive", "Pay", "Internal Transfer"):
			frappe.throw(_("Payment Type must be one of Receive, Pay and Internal Transfer"))

		if self.payment_type != "Internal Transfer":
			if not self.party_type:
				frappe.throw(_("Party Type is mandatory"))
			if not self.party:
				frappe.throw(_("Party is mandatory"))

	def validate_party_details(self):
		if self.party:
			if not frappe.db.exists(self.party_type, self.party):
				frappe.throw(_("Invalid {0}: {1}").format(self.party_type, self.party))

			if self.party_account and self.party_type in ("Customer", "Supplier", "Letter of Credit"):
				self.validate_account_type(self.party_account,
					[erpnext.get_party_account_type(self.party_type)], raise_exception=True)

	def validate_bank_accounts(self):
		if self.payment_type in ("Pay", "Internal Transfer"):
			self.validate_account_type(self.paid_from, ["Bank", "Cash", "Loan", "Equity"], raise_exception=False)

		if self.payment_type in ("Receive", "Internal Transfer"):
			self.validate_account_type(self.paid_to, ["Bank", "Cash", "Loan", "Equity"], raise_exception=False)

	def validate_company_and_party_bank_accounts(self):
		# The form only offers matching accounts, but their details (e.g. account number) are copied into the entry
		if self.bank_account:
			is_company_account, company = frappe.db.get_value("Bank Account", self.bank_account,
				["is_company_account", "company"])
			if not is_company_account or company != self.company:
				frappe.throw(_("Company Bank Account {0} is not a bank account of {1}").format(
					frappe.bold(self.bank_account), frappe.bold(self.company),
				))

		if self.party_bank_account:
			party_type, party = frappe.db.get_value("Bank Account", self.party_bank_account, ["party_type", "party"])
			if not party or party_type != self.party_type or party != self.party:
				frappe.throw(_("Party Bank Account {0} is not a bank account of {1} {2}").format(
					frappe.bold(self.party_bank_account), _(self.party_type), frappe.bold(self.party),
				))

	def validate_account_type(self, account, account_types, raise_exception=True):
		account_type = frappe.db.get_value("Account", account, "account_type")
		if account_type not in account_types:
			frappe.msgprint(_("Account Type for {0} is not one of {1}").format(account, comma_or(account_types)),
				raise_exception=raise_exception)

	def set_exchange_rate(self):
		if self.paid_from_account_currency == self.company_currency or not self.paid_from:
			self.source_exchange_rate = 1
		elif self.paid_from and not self.source_exchange_rate:
			self.source_exchange_rate = get_exchange_rate(self.paid_from_account_currency,
				self.company_currency, self.posting_date)

		if self.paid_to_account_currency == self.company_currency or not self.paid_to:
			self.target_exchange_rate = 1
		elif self.paid_to and not self.target_exchange_rate:
			self.target_exchange_rate = get_exchange_rate(self.paid_to_account_currency,
				self.company_currency, self.posting_date)

	def validate_mandatory(self):
		for field in ("paid_amount", "received_amount", "source_exchange_rate", "target_exchange_rate"):
			if not self.get(field):
				frappe.throw(_("{0} is mandatory").format(self.meta.get_label(field)))

	def validate_reference_documents(self):
		self.clean_remarks()

		valid_reference_doctypes = get_valid_payment_reference_doctypes(self.party_type)

		for d in self.get("references"):
			if not d.allocated_amount:
				continue

			if d.reference_doctype not in valid_reference_doctypes:
				frappe.throw(_("Reference DocType must be one of {0}").format(comma_or(valid_reference_doctypes)))

			if not d.reference_name:
				continue

			if not frappe.db.exists(d.reference_doctype, d.reference_name):
				frappe.throw(_("{0} {1} does not exist").format(d.reference_doctype, d.reference_name))

			ref_doc = frappe.get_doc(d.reference_doctype, d.reference_name)
			if ref_doc.docstatus != 1:
				frappe.throw(_("{0} {1} must be submitted").format(d.reference_doctype, d.reference_name))

			if d.reference_doctype == "Journal Entry":
				self.validate_reference_journal_entry(d)
			else:
				self.validate_reference_document_row(d, ref_doc)

	def validate_reference_document_row(self, row, ref_doc):
		# Validate Party and Party Type
		ref_party_type, ref_party, _ref_party_name = ref_doc.get_billing_party()
		if self.party != ref_party or self.party_type != ref_party_type:
			frappe.throw(_("{0} {1} is not associated with {2} {3} for payments").format(
				row.reference_doctype, row.reference_name, self.party_type, self.party,
			))

		# Validate Party Account
		ref_party_account = ref_doc.get_party_account_for_payment(fallback_default_account=False)
		if ref_party_account:
			if ref_party_account != self.party_account:
				frappe.throw(_("{0} {1} is associated with Account {2}, but Payment Party Account is {3}").format(
					row.reference_doctype, row.reference_name, ref_party_account, self.party_account,
				))

		# Validate Payment Entry Refund
		if row.reference_doctype == "Payment Entry":
			if row.reference_name == self.name:
				frappe.throw(_("Cannot reference same Payment Entry {0}").format(row.reference_name))

			reverse_payment_type = "Pay" if self.payment_type == "Receive" else "Receive"
			if ref_doc.payment_type != reverse_payment_type:
				frappe.throw(
					_("Payment Entry {0} is of type {1}. Can only {2} against Payment Entry of type {3}").format(
						row.reference_name, ref_doc.payment_type, self.payment_type, reverse_payment_type,
					))

	def validate_reference_journal_entry(self, d):
		je_accounts = frappe.db.sql("""
			select debit, credit
			from `tabJournal Entry Account`
			where account = %s and party_type = %s and party = %s and parent = %s and docstatus = 1
				and (reference_type is null or reference_type in ('', 'Sales Order', 'Purchase Order', 'Proforma Invoice'))
		""", (self.party_account, self.party_type, self.party, d.reference_name), as_dict=True)

		if not je_accounts:
			frappe.throw(_("Row #{0}: Journal Entry {1} does not have account {2} or is already matched against a voucher")
				.format(d.idx, d.reference_name, self.party_account))

		# dr_or_cr = "debit" if self.payment_type == "Receive" else "credit"

		# valid = False
		# for jvd in je_accounts:
		# 	if flt(jvd[dr_or_cr]) > 0:
		# 		valid = True
		# if not valid:
		# 	frappe.throw(_("Against Journal Entry {0} does not have any unmatched {1} entry")
		# 		.format(d.reference_name, dr_or_cr))

	def update_payment_schedule(self, cancel=0):
		invoice_payment_amount_map = {}
		invoice_paid_amount_map = {}

		for reference in self.get("references"):
			if reference.payment_term and reference.reference_name:
				key = (reference.payment_term, reference.reference_name)
				invoice_payment_amount_map.setdefault(key, 0.0)
				invoice_payment_amount_map[key] += reference.allocated_amount

				if not invoice_paid_amount_map.get(key):
					payment_schedule = frappe.get_all("Payment Schedule", filters={"parent": reference.reference_name},
						fields=["paid_amount", "payment_amount", "payment_term"])
					for term in payment_schedule:
						invoice_key = (term.payment_term, reference.reference_name)
						invoice_paid_amount_map.setdefault(invoice_key, {})
						invoice_paid_amount_map[invoice_key]["outstanding"] = term.payment_amount - term.paid_amount

		for key, amount in invoice_payment_amount_map.items():
			if cancel:
				frappe.db.sql(""" UPDATE `tabPayment Schedule` SET paid_amount = `paid_amount` - %s
					WHERE parent = %s and payment_term = %s""", (amount, key[1], key[0]))
			else:
				outstanding = flt(invoice_paid_amount_map.get(key, {}).get("outstanding"))

				if amount > outstanding:
					frappe.throw(_("Cannot allocate more than {0} against payment term {1}").format(outstanding, key[0]))

				if amount and outstanding:
					frappe.db.sql(""" UPDATE `tabPayment Schedule` SET paid_amount = `paid_amount` + %s
							WHERE parent = %s and payment_term = %s""", (amount, key[1], key[0]))

	def set_refund_amount(self):
		self.refund_amount = 0

		if self.docstatus == 1 and self.payment_type != "Internal Transfer":
			if erpnext.get_party_account_type(self.party_type) == "Receivable":
				dr_or_cr = "debit_in_account_currency - credit_in_account_currency"
			else:
				dr_or_cr = "credit_in_account_currency - debit_in_account_currency"

			refund_amount = frappe.db.sql(f"""
				select sum({dr_or_cr})
				from `tabGL Entry` gle
				where
					gle.against_voucher_type = 'Payment Entry'
					and gle.against_voucher = %(name)s
					and gle.account = %(account)s
					and gle.party_type = %(party_type)s
					and gle.party = %(party)s
			""", {
				"name": self.name,
				"party_type": self.party_type,
				"party": self.party,
				"account": self.party_account,
			})

			self.refund_amount = flt(refund_amount[0][0]) if refund_amount else 0

	def set_status(self, update=False):
		if self.docstatus == 2:
			self.status = "Cancelled"
		elif self.docstatus == 1:
			self.status = "Submitted"
		else:
			self.status = "Draft"

		if update:
			self.db_set("status", self.status)

	def set_amounts(self):
		self.apply_taxes()
		self.set_amounts_in_company_currency()
		self.set_total_allocated_amount()
		self.set_unallocated_amount()
		self.set_difference_amount()

	def apply_taxes(self):
		self.initialize_taxes()
		self.determine_exclusive_rate()
		self.calculate_taxes()

	def set_amounts_in_company_currency(self):
		self.base_paid_amount, self.base_received_amount, self.difference_amount = 0, 0, 0

		self.base_paid_amount = flt(
			flt(self.paid_amount) * flt(self.source_exchange_rate), self.precision("base_paid_amount"),
		)

		self.base_received_amount = flt(
			flt(self.received_amount) * flt(self.target_exchange_rate),
			self.precision("base_received_amount"),
		)

		self.base_paid_amount_before_tax = flt(
			flt(self.paid_amount_before_tax) * flt(self.source_exchange_rate), self.precision("base_paid_amount"),
		)

		self.base_received_amount_before_tax = flt(
			flt(self.received_amount_before_tax) * flt(self.target_exchange_rate),
			self.precision("base_received_amount"),
		)

	def set_total_allocated_amount(self):
		if self.payment_type == "Internal Transfer":
			self.total_allocated_amount = 0
			self.base_total_allocated_amount = 0

		# An advance against an order is at the payment's rate, as when an invoice takes it later.
		# An invoice reference keeps the invoice's rate, so a payment at another rate has an exchange difference.
		advance_against_voucher_types = get_advance_against_voucher_types()

		total_allocated_amount, base_total_allocated_amount = 0, 0
		for d in self.get("references"):
			if d.reference_doctype in advance_against_voucher_types:
				d.exchange_rate = self.get_party_exchange_rate()

			d.allocated_amount = flt(d.allocated_amount, self.precision("paid_amount"))
			if flt(d.allocated_amount):
				total_allocated_amount += flt(d.allocated_amount)
				base_total_allocated_amount += flt(flt(d.allocated_amount) * flt(d.exchange_rate),
					self.precision("base_paid_amount"))

		self.total_allocated_amount = abs(total_allocated_amount)
		self.base_total_allocated_amount = abs(base_total_allocated_amount)

	def set_unallocated_amount(self):
		self.unallocated_amount = 0
		if not self.party:
			return

		deductions_to_consider = sum(
			flt(d.amount) for d in self.get("deductions") if not d.is_exchange_gain_loss
		)

		# The rate is 0 when none is on record for the date, until the user enters it (saving requires it)
		party_exchange_rate = self.get_party_exchange_rate()
		deductions_in_party_currency = deductions_to_consider / party_exchange_rate if party_exchange_rate else 0

		# In the party's currency: references are valued at their own exchange rates, so comparing company
		# currency amounts would count the exchange difference of a payment at another rate as unallocated
		if self.payment_type == "Receive":
			self.unallocated_amount = max(0.0, (
				flt(self.paid_amount_before_tax)
				+ deductions_in_party_currency
				- flt(self.total_allocated_amount)
			))
		elif self.payment_type == "Pay":
			self.unallocated_amount = max(0.0, (
				flt(self.received_amount_before_tax)
				- deductions_in_party_currency
				- flt(self.total_allocated_amount)
			))

		self.unallocated_amount -= flt(self.refund_amount)
		self.unallocated_amount = flt(self.unallocated_amount, self.precision("unallocated_amount"))

	def set_exchange_gain_loss(self, exchange_gain_loss_account=None):
		if not self.paid_from or not self.paid_to:
			return

		exchange_gain_loss_rows = [row for row in self.get("deductions") if row.is_exchange_gain_loss]

		# the difference is net of the existing exchange gain/loss rows, which this replaces
		self.set_difference_amount()
		exchange_gain_loss = flt(
			self.difference_amount + sum(flt(row.amount) for row in exchange_gain_loss_rows),
			self.precision("amount", "deductions"),
		)
		exchange_gain_loss_row = exchange_gain_loss_rows.pop(0) if exchange_gain_loss_rows else None

		for row in exchange_gain_loss_rows:
			self.remove(row)

		if not exchange_gain_loss:
			if exchange_gain_loss_row:
				self.remove(exchange_gain_loss_row)
				self.set_difference_amount()
			return

		if not exchange_gain_loss_account:
			exchange_gain_loss_account = frappe.get_cached_value("Company", self.company, "exchange_gain_loss_account")

		cost_center = self.cost_center
		if not cost_center:
			cost_center = erpnext.get_default_cost_center(self.company)

		if not exchange_gain_loss_row:
			if not exchange_gain_loss_account:
				label = _(frappe.get_meta("Company").get_label("exchange_gain_loss_account"))
				frappe.msgprint(
					_("Please set {0} in Company {1} to account for Exchange Gain / Loss").format(
						label, frappe.utils.get_link_to_form("Company", self.company),
					),
					title=_("Missing Default in Company"),
					indicator="red" if self.docstatus.is_submitted() else "yellow",
					raise_exception=self.docstatus.is_submitted(),
				)
				return

			exchange_gain_loss_row = self.append("deductions", {
				"account": exchange_gain_loss_account,
				"cost_center": cost_center,
				"is_exchange_gain_loss": 1,
			})

		exchange_gain_loss_row.amount = exchange_gain_loss
		self.set_difference_amount()

	def set_difference_amount(self):
		unallocated_amount = flt(self.unallocated_amount) + flt(self.refund_amount)
		base_unallocated_amount = unallocated_amount * self.get_party_exchange_rate()

		base_party_amount = flt(self.base_total_allocated_amount) + flt(base_unallocated_amount)
		included_taxes = self.get_included_taxes()

		if self.payment_type == "Receive":
			self.difference_amount = base_party_amount - self.base_received_amount + included_taxes
		elif self.payment_type == "Pay":
			self.difference_amount = self.base_paid_amount - base_party_amount - included_taxes
		else:
			self.difference_amount = self.base_paid_amount - flt(self.base_received_amount) - included_taxes

		total_deductions = sum(flt(d.amount) for d in self.get("deductions"))

		self.difference_amount = flt(
			self.difference_amount - total_deductions, self.precision("difference_amount"),
		)

	def get_included_taxes(self):
		included_taxes = 0
		for tax in self.get("taxes"):
			if not tax.included_in_paid_amount:
				continue

			# Deducted taxes are negative already
			included_taxes += flt(tax.base_tax_amount)

		return included_taxes

	# Paid amount is auto allocated in the reference document by default.
	# Clear the reference document which doesn't have allocated amount on validate so that form can be loaded fast
	def clear_unallocated_reference_document_rows(self, update=False):
		to_remove = [d for d in self.references if not flt(d.allocated_amount)]
		if not to_remove:
			return

		for d in to_remove:
			self.remove(d)

		if update:
			self.update_child_table("references")
			frappe.db.sql("""
				delete from `tabPayment Entry Reference`
				where parent = %s and allocated_amount = 0
			""", self.name)

	def validate_payment_against_negative_invoice(self):
		if (
			(self.payment_type == "Pay" and self.party_type == "Customer")
			or (self.payment_type == "Receive" and self.party_type in ("Supplier", "Letter of Credit"))
		):
			total_negative_outstanding = sum([abs(flt(d.outstanding_amount))
				for d in self.get("references") if flt(d.outstanding_amount) < 0])

			paid_amount = self.paid_amount_before_tax if self.payment_type == "Receive" else self.received_amount_before_tax
			additional_charges = sum([flt(d.amount) for d in self.deductions])

			if flt(paid_amount - additional_charges, self.precision("paid_amount")) > flt(total_negative_outstanding, self.precision("paid_amount")):
				if total_negative_outstanding:
					frappe.throw(_("Paid Amount cannot be greater than total negative outstanding amount {0}").format(
						frappe.format(total_negative_outstanding),
					), InvalidPaymentEntry)
				else:
					frappe.throw(_("Cannot {0} {1} {2} without any negative outstanding amount").format(
						self.payment_type, ("to" if self.party_type == "Customer" else "from"), self.party_type,
					), InvalidPaymentEntry)

			if any(flt(d.allocated_amount) > 0 for d in self.get("references")):
				frappe.throw(_("Cannot {0} {1} {2} against positive outstanding invoice").format(
					self.payment_type, ("to" if self.party_type == "Customer" else "from"), self.party_type,
				))

	def set_title(self):
		if self.payment_type in ("Receive", "Pay"):
			self.title = self.party_name or self.party
		else:
			self.title = self.paid_from + " - " + self.paid_to

	def validate_transaction_reference(self):
		bank_account = self.paid_to if self.payment_type == "Receive" else self.paid_from
		bank_account_type = frappe.get_cached_value("Account", bank_account, "account_type")

		if bank_account_type == "Bank":
			if not self.reference_no:
				frappe.throw(_("Reference No is mandatory for Bank transaction"))
			if not self.reference_date:
				frappe.throw(_("Reference Date is mandatory for Bank transaction"))

		mode = frappe.get_cached_doc("Mode of Payment", self.mode_of_payment) if self.mode_of_payment else frappe._dict()

		if not self.reference_no and mode.reference_no_mandatory:
			frappe.throw(_("Reference No is mandatory for Mode of Payment {0}").format(
				frappe.bold(self.mode_of_payment),
			))

		if not self.reference_date and mode.reference_date_mandatory:
			frappe.throw(_("Reference Date is mandatory for Mode of Payment {0}").format(
				frappe.bold(self.mode_of_payment),
			))

		if not self.card_type and self.mode_of_payment_type == "Card" and mode.card_type_mandatory:
			frappe.throw(_("Card Type is mandatory for Mode of Payment {0}").format(
				frappe.bold(self.mode_of_payment),
			))

		if not self.party_bank and self.mode_of_payment_type in ("Bank", "Cheque") and mode.party_bank_mandatory:
			frappe.throw(_("Party Bank is mandatory for Mode of Payment {0}").format(
				frappe.bold(self.mode_of_payment),
			))

	def auto_generate_reference_no(self):
		reference_no_series = get_reference_no_series(self.payment_type, self.mode_of_payment)
		if reference_no_series:
			self.reference_no = make_autoname(reference_no_series, self.doctype, self)

	def set_remarks(self):
		if self.user_remark:
			self.remarks = self.user_remark
			return

		remarks = []

		if self.payment_type == "Internal Transfer":
			remarks.append(_("{0} transferred from {1} to {2}").format(
				self.get_formatted("paid_amount_after_tax"), self.paid_from, self.paid_to,
			))
		else:
			remarks.append(_("{0} {1} {2}").format(
				self.get_formatted("paid_amount_after_tax") if self.payment_type == "Receive" else self.get_formatted("received_amount_after_tax"),
				_("received from") if self.payment_type == "Receive" else _("paid to"),
				self.party_name or self.party,
			))

		self.set("remarks", "\n".join(remarks))

	def set_original_reference(self, unset=False):
		if self.docstatus == 0:
			for d in self.references:
				d.original_reference_doctype = None if unset else d.reference_doctype
				d.original_reference_name = None if unset else d.reference_name

	def make_gl_entries(self, cancel=0, adv_adj=0):
		self.setup_party_account_field()
		gl_entries = self.get_gl_entries()
		make_gl_entries(gl_entries, cancel=cancel, adv_adj=adv_adj)

	def get_gl_entries(self):
		gl_entries = []
		self.add_party_gl_entries(gl_entries)
		self.add_bank_gl_entries(gl_entries)
		self.add_deductions_gl_entries(gl_entries)
		self.add_tax_gl_entries(gl_entries)
		return gl_entries

	def add_party_gl_entries(self, gl_entries):
		party_account_type = erpnext.get_party_account_type(self.party_type)

		if self.party_account:
			if self.payment_type == "Receive":
				against_account = self.paid_to
			else:
				against_account = self.paid_from

			party_gl_dict = self.get_gl_dict({
				"account": self.party_account,
				"party_type": self.party_type,
				"party": self.party,
				"against": against_account,
				"account_currency": self.party_account_currency,
				"cost_center": self.cost_center,
				"reference_no": self.reference_no,
				"reference_date": self.reference_date,
				"remarks": self.user_remark or self.remarks,
			}, item=self)

			for d in self.get("references"):
				dr_or_cr = "credit" if party_account_type == "Receivable" else "debit"
				gle = party_gl_dict.copy()
				gle.update({
					"against_voucher_type": d.reference_doctype,
					"against_voucher": d.reference_name,
					"original_against_voucher_type": d.original_reference_doctype,
					"original_against_voucher": d.original_reference_name,
					"remarks": d.user_remark or self.user_remark or self.remarks,
				})

				allocated_amount_in_company_currency = flt(flt(d.allocated_amount) * flt(d.exchange_rate),
					self.precision("paid_amount"))

				gle.update({
					dr_or_cr + "_in_account_currency": flt(d.allocated_amount),
					dr_or_cr: allocated_amount_in_company_currency,
				})

				gl_entries.append(gle)

			unallocated_amount = self.unallocated_amount + self.refund_amount
			if unallocated_amount:
				dr_or_cr = "credit" if self.payment_type == "Receive" else "debit"
				exchange_rate = self.get_party_exchange_rate()
				base_unallocated_amount = unallocated_amount * exchange_rate

				gle = party_gl_dict.copy()

				gle.update({
					dr_or_cr + "_in_account_currency": unallocated_amount,
					dr_or_cr: base_unallocated_amount,
				})

				gl_entries.append(gle)

	def add_bank_gl_entries(self, gl_entries):
		if self.payment_type in ("Pay", "Internal Transfer"):
			gl_entries.append(
				self.get_gl_dict({
					"account": self.paid_from,
					"account_currency": self.paid_from_account_currency,
					"against": self.party_name or self.party if self.payment_type == "Pay" else self.paid_to,
					"credit_in_account_currency": self.paid_amount,
					"credit": self.base_paid_amount,
					"cost_center": self.cost_center,
					"reference_no": self.reference_no,
					"reference_date": self.reference_date,
					"remarks": self.user_remark or self.remarks,
				}, item=self),
			)

		if self.payment_type in ("Receive", "Internal Transfer"):
			gl_entries.append(
				self.get_gl_dict({
					"account": self.paid_to,
					"account_currency": self.paid_to_account_currency,
					"against": self.party_name or self.party if self.payment_type == "Receive" else self.paid_from,
					"debit_in_account_currency": self.received_amount,
					"debit": self.base_received_amount,
					"cost_center": self.cost_center,
					"reference_no": self.deposit_no or self.reference_no if self.payment_type == "Internal Transfer" else self.reference_no,
					"reference_date": self.reference_date,
					"remarks": self.user_remark or self.remarks,
				}, item=self),
			)

	def add_tax_gl_entries(self, gl_entries):
		# Taxes are in the party account's currency, base amounts in the company's
		payment_account = self.get_party_account_for_taxes()
		payment_account_currency = get_account_currency(payment_account)
		payment_account_exchange_rate = flt(
			self.target_exchange_rate if self.payment_type == "Receive" else self.source_exchange_rate,
		)

		for d in self.get("taxes"):
			account_currency = get_account_currency(d.account_head)
			if account_currency != self.company_currency:
				frappe.throw(_("Currency for {0} must be {1}").format(d.account_head, self.company_currency))

			# Deducted taxes are negative, and post the other way
			if self.payment_type == "Receive":
				dr_or_cr, rev_dr_or_cr = "credit", "debit"
				against = self.party_name or self.party or self.paid_to
			else:
				dr_or_cr, rev_dr_or_cr = "debit", "credit"
				against = self.party_name or self.party or self.paid_from

			gl_entries.append(
				self.get_gl_dict(
					{
						"account": d.account_head,
						"against": against,
						dr_or_cr: d.base_tax_amount,
						dr_or_cr + "_in_account_currency": d.base_tax_amount,
						"cost_center": d.cost_center or self.cost_center,
						"post_net_value": True,
					},
					account_currency,
					item=d,
				),
			)

			# A tax not included in the paid amount is paid through the bank or cash account too
			if not d.included_in_paid_amount:
				if payment_account_currency == self.company_currency:
					tax_amount_in_account_currency = d.base_tax_amount
				else:
					tax_amount_in_account_currency = flt(
						d.base_tax_amount / payment_account_exchange_rate if payment_account_exchange_rate else 0,
						self.precision("paid_amount"),
					)

				gl_entries.append(
					self.get_gl_dict(
						{
							"account": payment_account,
							"against": against,
							rev_dr_or_cr: d.base_tax_amount,
							rev_dr_or_cr + "_in_account_currency": tax_amount_in_account_currency,
							"cost_center": self.cost_center,
							"post_net_value": True,
						},
						payment_account_currency,
						item=d,
					),
				)

	def add_deductions_gl_entries(self, gl_entries):
		for d in self.get("deductions"):
			if d.amount:
				account_currency = get_account_currency(d.account)
				if account_currency != self.company_currency:
					frappe.throw(_("Currency for {0} must be {1}").format(d.account, self.company_currency))

				gl_entries.append(
					self.get_gl_dict({
						"account": d.account,
						"account_currency": account_currency,
						"against": self.party_name or self.party or self.paid_from,
						"debit_in_account_currency": d.amount,
						"debit": d.amount,
						"cost_center": d.cost_center or self.cost_center,
						"project": self.project,
						"reference_no": self.reference_no,
						"reference_date": self.reference_date,
						"remarks": d.user_remark or self.user_remark or self.remarks,
					}, item=d),
				)

	def update_project(self):
		is_advance = not [d for d in self.references if d.original_reference_name and d.original_reference_doctype not in ("Sales Order", "Proforma Invoice")]
		if self.get("project") and self.party_type == "Customer" and is_advance:
			project = frappe.get_doc("Project", self.project)
			project.set_advance_received_amount(update=True)

			project.validate_project_status_for_transaction(self)
			if self.docstatus == 1:
				project.validate_for_transaction(self)

			project.set_status(update=True, from_doctype=self.doctype, action=self.get("_action"))
			project.notify_update()

	def update_expense_claim(self):
		from erpnext.hr.doctype.expense_claim.expense_claim import update_reimbursed_amount
		if self.payment_type in ("Pay") and self.party:
			for d in self.get("references"):
				if d.reference_doctype == "Expense Claim" and d.reference_name:
					doc = frappe.get_doc("Expense Claim", d.reference_name)
					update_reimbursed_amount(doc)

	def on_recurring(self, reference_doc, auto_repeat_doc):
		self.reference_no = reference_doc.name
		self.reference_date = nowdate()

	def calculate_deductions(self, tax_details):
		return {
			"account": tax_details["tax"]["account_head"],
			"cost_center": self.cost_center or frappe.get_cached_value("Company", self.company, "cost_center"),
			"amount": self.total_allocated_amount * (tax_details["tax"]["rate"] / 100),
		}

	def get_party_exchange_rate(self):
		return flt(self.source_exchange_rate if self.payment_type == "Receive" else self.target_exchange_rate)

	def initialize_taxes(self):
		for tax in self.get("taxes"):
			validate_taxes_and_charges(tax)
			validate_inclusive_tax(tax, self)

			tax_fields = ["total", "tax_fraction_for_current_item", "grand_total_fraction_for_current_item"]

			if tax.charge_type != "Actual":
				tax_fields.append("tax_amount")

			for fieldname in tax_fields:
				tax.set(fieldname, 0.0)

		self.paid_amount_after_tax = self.paid_amount
		self.paid_amount_before_tax = self.paid_amount

		self.base_paid_amount_before_tax = flt(
			flt(self.paid_amount_before_tax) * flt(self.source_exchange_rate), self.precision("base_paid_amount"),
		)
		self.base_paid_amount_after_tax = flt(
			flt(self.paid_amount_after_tax) * flt(self.source_exchange_rate), self.precision("base_paid_amount"),
		)

		self.received_amount_after_tax = self.received_amount
		self.received_amount_before_tax = self.received_amount

		self.base_received_amount_after_tax = flt(
			flt(self.received_amount_after_tax) * flt(self.target_exchange_rate),
			self.precision("base_received_amount"),
		)

		self.base_received_amount_before_tax = flt(
			flt(self.received_amount_before_tax) * flt(self.target_exchange_rate),
			self.precision("base_received_amount"),
		)

	def determine_exclusive_rate(self):
		if not any(cint(tax.included_in_paid_amount) for tax in self.get("taxes")):
			return

		cumulated_tax_fraction = 0
		for i, tax in enumerate(self.get("taxes")):
			tax.tax_fraction_for_current_item = self.get_current_tax_fraction(tax)
			if i == 0:
				tax.grand_total_fraction_for_current_item = 1 + tax.tax_fraction_for_current_item
			else:
				tax.grand_total_fraction_for_current_item = (
					self.get("taxes")[i - 1].grand_total_fraction_for_current_item
					+ tax.tax_fraction_for_current_item
				)

			cumulated_tax_fraction += tax.tax_fraction_for_current_item

		if self.payment_type == "Receive":
			self.paid_amount_before_tax = flt(self.paid_amount) / (1 + cumulated_tax_fraction)
		else:
			self.received_amount_before_tax = flt(self.received_amount) / (1 + cumulated_tax_fraction)

	def calculate_taxes(self):
		amount_before_tax_field = "paid_amount_before_tax" if self.payment_type == "Receive" else "received_amount_before_tax"
		amount_after_tax_field = "paid_amount_after_tax" if self.payment_type == "Receive" else "received_amount_after_tax"

		exchange_rate = self.get_party_exchange_rate()

		self.total_taxes_and_charges = 0.0
		self.base_total_taxes_and_charges = 0.0

		for i, tax in enumerate(self.get("taxes")):
			current_tax_amount = self.get_current_tax_amount(tax)
			current_tax_amount *= -1.0 if tax.add_deduct_tax == "Deduct" else 1.0

			if i == 0:
				amount_before_tax = flt(self.get(amount_before_tax_field))
				tax.total = flt(amount_before_tax + current_tax_amount, tax.precision("total"))

				amount_before_tax = flt(amount_before_tax, self.precision(amount_before_tax_field))
				current_tax_amount = flt(tax.total - amount_before_tax, tax.precision("tax_amount"))

				self.set(amount_before_tax_field, amount_before_tax)
			else:
				tax.total = flt(
					self.get("taxes")[i - 1].total + current_tax_amount,
					self.precision("total", tax),
				)

				current_tax_amount = flt(
					tax.total - self.taxes[i - 1].total,
					tax.precision("tax_amount"),
				)

			tax.tax_amount = current_tax_amount

			tax.base_tax_amount = flt(tax.tax_amount * exchange_rate, tax.precision("base_tax_amount"))
			tax.base_total = flt(tax.total * exchange_rate, tax.precision("base_total"))

			self.total_taxes_and_charges += tax.tax_amount
			self.base_total_taxes_and_charges += tax.base_tax_amount

		self.total_taxes_and_charges = flt(self.total_taxes_and_charges, self.precision("total_taxes_and_charges"))
		self.base_total_taxes_and_charges = flt(self.base_total_taxes_and_charges, self.precision("base_total_taxes_and_charges"))

		if self.get("taxes"):
			self.set(amount_after_tax_field, self.get("taxes")[-1].total)
			self.set("base_" + amount_after_tax_field, self.get("taxes")[-1].base_total)

	def get_current_tax_amount(self, tax):
		tax_rate = tax.rate
		current_tax_amount = 0

		# To set row_id by default as previous row.
		if tax.charge_type in ["On Previous Row Amount", "On Previous Row Total"]:
			if tax.idx == 1:
				frappe.throw(
					_(
						"Cannot select charge type as 'On Previous Row Amount' or 'On Previous Row Total' for first row",
					),
				)

			if not tax.row_id:
				tax.row_id = tax.idx - 1

		amount_before_tax = self.paid_amount_before_tax if self.payment_type == "Receive" else self.received_amount_before_tax

		if tax.charge_type == "Actual":
			current_tax_amount = flt(tax.tax_amount, self.precision("tax_amount", tax))
			# A deduction is stored negative after the first calculation, and made negative again below
			if tax.add_deduct_tax == "Deduct":
				current_tax_amount = abs(current_tax_amount)
		elif tax.charge_type == "On Paid Amount":
			current_tax_amount = (tax_rate / 100.0) * amount_before_tax
		elif tax.charge_type == "On Previous Row Amount":
			current_tax_amount = (tax_rate / 100.0) * self.get("taxes")[cint(tax.row_id) - 1].tax_amount
		elif tax.charge_type == "On Previous Row Total":
			current_tax_amount = (tax_rate / 100.0) * self.get("taxes")[cint(tax.row_id) - 1].total

		return current_tax_amount

	def get_current_tax_fraction(self, tax):
		current_tax_fraction = 0

		if cint(tax.included_in_paid_amount):
			tax_rate = tax.rate

			if tax.charge_type == "On Paid Amount":
				current_tax_fraction = tax_rate / 100.0
			elif tax.charge_type == "On Previous Row Amount":
				current_tax_fraction = (tax_rate / 100.0) * self.get("taxes")[
					cint(tax.row_id) - 1
				].tax_fraction_for_current_item
			elif tax.charge_type == "On Previous Row Total":
				current_tax_fraction = (tax_rate / 100.0) * self.get("taxes")[
					cint(tax.row_id) - 1
				].grand_total_fraction_for_current_item

		if getattr(tax, "add_deduct_tax", None) and tax.add_deduct_tax == "Deduct":
			current_tax_fraction *= -1.0

		return current_tax_fraction

	def reset_taxes_and_charges(self):
		self.set("taxes", [])
		self.set_taxes_and_charges()

	def set_taxes_and_charges(self):
		tax_template_field = self.get_taxes_and_charges_template_field()
		if not tax_template_field:
			self.set("taxes", [])
			return

		if not self.get("taxes") and self.company:
			from erpnext.accounts.party import set_taxes

			customer_group = None
			supplier_group = None
			if self.party_type == "Customer" and self.party:
				customer_group = frappe.get_cached_value("Customer", self.party, "customer_group")
			elif self.party_type == "Supplier" and self.party:
				supplier_group = frappe.get_cached_value("Supplier", self.party, "supplier_group")

			self.set(tax_template_field, set_taxes(
				company=self.company,
				party=self.party,
				party_type=self.party_type,
				posting_date=self.get("transaction_date") or self.get("posting_date"),
				customer_group=customer_group,
				supplier_group=supplier_group,
				cost_center=self.get("cost_center"),
				tax_id=self.get("tax_id"),
				tax_cnic=self.get("tax_cnic"),
				tax_strn=self.get("tax_strn"),
				has_stin=1,
				billing_address=self.get("party_address"),
				doctype=self.doctype,
			))

			self.append_taxes_from_master()

	def append_taxes_from_master(self):
		from erpnext.controllers.transaction_controller import get_taxes_and_charges

		tax_template_field = self.get_taxes_and_charges_template_field()
		if not tax_template_field:
			self.set("taxes", [])
			return

		if self.get(tax_template_field):
			tax_master_doctype = self.meta.get_field(tax_template_field).options
			taxes = get_taxes_and_charges(tax_master_doctype, self.get(tax_template_field), for_payment_entry=True)
			self.extend("taxes", taxes)

	def get_taxes_and_charges_template_field(self):
		tax_template_field = None
		if self.party_type == "Customer":
			tax_template_field = "sales_taxes_and_charges_template"
		elif self.party_type == "Supplier":
			tax_template_field = "purchase_taxes_and_charges_template"

		return tax_template_field


def validate_inclusive_tax(tax, doc):
	def _on_previous_row_error(row_range):
		frappe.throw(
			_("To include tax in row {0} in Item rate, taxes in rows {1} must also be included").format(
				tax.idx, row_range,
			),
		)

	if cint(getattr(tax, "included_in_paid_amount", None)):
		if tax.charge_type == "Actual":
			# inclusive tax cannot be of type Actual
			frappe.throw(
				_("Charge of type 'Actual' in row {0} cannot be included in Item Rate or Paid Amount").format(
					tax.idx,
				),
			)
		elif tax.charge_type == "On Previous Row Amount" and not cint(
			doc.get("taxes")[cint(tax.row_id) - 1].included_in_paid_amount,
		):
			# referred row should also be inclusive
			_on_previous_row_error(tax.row_id)
		elif tax.charge_type == "On Previous Row Total" and not all(
			[cint(t.included_in_paid_amount) for t in doc.get("taxes")[: cint(tax.row_id) - 1]],
		):
			# all rows about the referred tax should be inclusive
			_on_previous_row_error("1 - %d" % (cint(tax.row_id),))
		elif tax.get("category") == "Valuation":
			frappe.throw(_("Valuation type charges can not be marked as Inclusive"))


@frappe.whitelist()
def get_outstanding_reference_documents(filters: str | dict):
	check_form_permission("Payment Entry")

	filters = frappe.parse_json(filters)

	party_type = filters.get("party_type")
	party = filters.get("party")
	party_account = filters.get("party_account")
	company = filters.get("company") or frappe.get_cached_value("Account", party_account, "company")

	if not party_type or not party or not party_account:
		return []

	# confirm that Supplier is not blocked
	if party_type == "Supplier":
		supplier_status = get_supplier_block_status(party)
		if supplier_status["on_hold"]:
			if supplier_status["hold_type"] == "All":
				return []
			elif supplier_status["hold_type"] == "Payments":
				if not supplier_status["release_date"] or getdate(nowdate()) <= supplier_status["release_date"]:
					return []

	payment_type = filters.get("payment_type")
	party_account_type = erpnext.get_party_account_type(party_type)

	is_refund_payment = (
		(party_account_type == "Receivable" and payment_type == "Pay")
		or (party_account_type == "Payable" and payment_type == "Receive")
	)

	# Filters
	voucher_filters = frappe._dict({
		"from_posting_date": filters.get("from_posting_date"),
		"to_posting_date": filters.get("to_posting_date"),
		"from_due_date": filters.get("from_due_date"),
		"to_due_date": filters.get("to_due_date"),
		"voucher_type": filters.get("voucher_type"),
		"voucher_no": filters.get("voucher_no"),
		"min_outstanding_amount": filters.get("min_outstanding_amount"),
		"max_outstanding_amount": filters.get("max_outstanding_amount"),
	})

	dimension_fields = get_all_dimension_fields()
	for f in dimension_fields:
		if filters.get(f):
			voucher_filters[f] = filters.get(f)

	# Get outstanding invoices
	outstanding_invoices = get_outstanding_invoices(
		party_type,
		party,
		party_account,
		include_negative_outstanding=True,
		include_negative_payments=is_refund_payment,
		filters=voucher_filters,
	)

	# Post filter
	if is_refund_payment:
		outstanding_invoices = [i for i in outstanding_invoices if i["outstanding_amount"] < 0]

	# Unpaid, unbilled Orders (SO/PO)
	include_orders = cint(filters.get("include_orders"))
	if include_orders and not is_refund_payment:
		include_orders = True
	else:
		include_orders = False

	orders_to_be_billed = []
	if include_orders:
		orders_to_be_billed = get_outstanding_orders_for_payment(
			party_type,
			party,
			party_account=party_account,
			company=company,
			filters=voucher_filters,
		)

	# Employee Advances
	outstanding_employee_advances = []
	if party_type == "Employee":
		outstanding_employee_advances = get_outstanding_employee_advances(
			party,
			party_account,
			is_return=payment_type == "Receive",
			filters=voucher_filters,
		)

	# Output
	data = outstanding_invoices + orders_to_be_billed + outstanding_employee_advances
	if not data:
		frappe.msgprint(_("No outstanding invoices found for {0} {1} which qualify the filters you have specified.").format(
			party_type, frappe.bold(party),
		))

	return data


def get_outstanding_orders_for_payment(
	party_type,
	party,
	party_account=None,
	company=None,
	filters=None,
):
	if party_type == "Customer":
		voucher_type = "Sales Order"
		party_field = "bill_to"
	elif party_type == "Supplier":
		voucher_type = "Purchase Order"
		party_field = "supplier"
	else:
		return []

	if not party:
		return []

	company = company or frappe.get_cached_value("Account", party_account, "company")
	if not company:
		return []

	company_currency = erpnext.get_company_currency(company)
	party_account_currency = get_account_currency(party_account) if party_account else company_currency

	rounded_total_field = "base_rounded_total" if party_account_currency == company_currency else "rounded_total"
	valid_dimension_fields = get_all_valid_dimension_fields(voucher_type)

	# prepare conditions
	filters = frappe._dict(filters or {})
	filters.update({
		"party_type": party_type,
		"party": party,
		"account": party_account,
		"company": company,
	})
	if not filters:
		filters = {}

	filter_conditions = []
	having_conditions = []

	if filters.get("voucher_type") and filters.get("voucher_type") != voucher_type:
		return []
	if filters.get("voucher_no"):
		filter_conditions.append("name = %(voucher_no)s")

	if filters.get("from_posting_date"):
		filter_conditions.append("transaction_date >= %(from_posting_date)s")
	if filters.get("to_posting_date"):
		filter_conditions.append("transaction_date <= %(to_posting_date)s")

	if filters.get("from_due_date"):
		filter_conditions.append("transaction_date >= %(from_due_date)s")
	if filters.get("to_due_date"):
		filter_conditions.append("transaction_date <= %(to_due_date)s")

	# The same amount filters as invoices
	if flt(filters.get("min_outstanding_amount")):
		having_conditions.append("outstanding_amount >= %(min_outstanding_amount)s")
	if flt(filters.get("max_outstanding_amount")):
		having_conditions.append("outstanding_amount <= %(max_outstanding_amount)s")

	for f in valid_dimension_fields:
		if filters.get(f):
			filter_conditions.append(f"`{f}` = %({f})s")

	filter_conditions_str = "and " + " and ".join(filter_conditions) if filter_conditions else ""
	having_conditions_str = "having " + " and ".join(having_conditions) if having_conditions else ""

	dimension_fields_str = ", ".join([f"`{f}`" for f in valid_dimension_fields])
	dimension_fields_str = ", " + dimension_fields_str if dimension_fields_str else ""

	orders = frappe.db.sql(f"""
		select
			'{voucher_type}' as voucher_type,
			name as voucher_no,
			{rounded_total_field} as invoice_amount,
			({rounded_total_field} - advance_paid) as outstanding_amount,
			transaction_date as posting_date,
			conversion_rate as exchange_rate
			{dimension_fields_str}
		from `tab{voucher_type}`
		where docstatus = 1
			and company = %(company)s
			and {party_field} = %(party)s
			and status != 'Closed'
			and {rounded_total_field} > 0
			and advance_paid < {rounded_total_field}
			and per_billed = 0
			{filter_conditions_str}
		{having_conditions_str}
		order by transaction_date, creation
	""", filters, as_dict=True)

	order_list = []
	for d in orders:
		d.currency = company_currency if party_account_currency == company_currency else party_account_currency
		d.exchange_rate = 1 if party_account_currency == company_currency else d.exchange_rate
		order_list.append(d)

	return order_list


def get_outstanding_employee_advances(employee, account, is_return, filters=None):
	if is_return:
		advances = frappe.db.sql("""
			select
				posting_date, 'Employee Advance' as voucher_type, name as voucher_no,
				paid_amount as invoice_amount, -balance_amount as outstanding_amount
			from `tabEmployee Advance`
			where advance_account = %s and employee = %s and balance_amount > 0
			order by posting_date, name
		""", [account, employee], as_dict=1)
	else:
		advances = frappe.db.sql("""
			select
				posting_date, 'Employee Advance' as voucher_type, name as voucher_no,
				advance_amount as invoice_amount, advance_amount - paid_amount as outstanding_amount
			from `tabEmployee Advance`
			where advance_account = %s and employee = %s and paid_amount < advance_amount
			order by posting_date, name
		""", [account, employee], as_dict=1)

	return advances or []


@frappe.whitelist()
def get_party_details(
	company: str,
	party_type: str,
	party: str,
	date: str | datetime.date | None,
	cost_center: str | None = None,
):
	check_form_permission("Payment Entry")

	bank_account = ""
	if not frappe.db.exists(party_type, party):
		frappe.throw(_("Invalid {0}: {1}").format(party_type, party))

	party_name = get_party_name(party_type, party)
	party_account = get_party_account(party_type, party, company)
	account_currency = get_account_currency(party_account)
	account_balance = get_balance_on(party_account, date, cost_center=cost_center)
	party_balance = get_balance_on(party_type=party_type, party=party, date=date, cost_center=cost_center, company=company)

	contact_person = get_primary_contact(party_type, party)
	party_address = get_primary_address(party_type, party)

	if party_type in ("Customer", "Supplier"):
		bank_account = get_party_bank_account(party_type, party, company)

	return {
		"party_account": party_account,
		"party_name": party_name,
		"party_account_currency": account_currency,
		"party_balance": party_balance,
		"account_balance": account_balance,
		"bank_account": bank_account,
		"contact_person": contact_person,
		"party_address": party_address,
	}


@frappe.whitelist()
def get_account_details_for_form(account: str, date: str | datetime.date | None, cost_center: str | None = None):
	frappe.has_permission("Payment Entry", throw=True)

	# to check if the passed account is accessible under reference doctype Payment Entry
	account_list = frappe.get_list("Account", {
		"name": account,
	}, reference_doctype="Payment Entry", limit=1)

	# There might be some user permissions which will allow account under certain doctypes
	# except for Payment Entry, only in such case we should throw permission error
	if not account_list:
		frappe.throw(_("Account: {0} is not permitted under Payment Entry").format(account))

	return get_account_details(account, date, cost_center=cost_center)


def get_account_details(account: str, date: str | datetime.date | None, cost_center: str | None = None):
	account_balance = get_balance_on(account, date, cost_center=cost_center,
		ignore_account_permission=True)

	return frappe._dict({
		"account_currency": get_account_currency(account),
		"account_balance": account_balance,
		"account_type": frappe.get_cached_value("Account", account, "account_type"),
	})


@frappe.whitelist()
def get_company_defaults(company: str):
	fields = ["write_off_account", "exchange_gain_loss_account", "cost_center"]
	ret = frappe.get_cached_value("Company", company, fields, as_dict=1)

	for fieldname in fields:
		if not ret[fieldname]:
			frappe.throw(_("Please set default {0} in Company {1}")
				.format(frappe.get_meta("Company").get_label(fieldname), company))

	return ret


@frappe.whitelist()
def get_reference_details_for_form(
	reference_doctype: str,
	reference_name: str,
	party_account_currency: str | None,
	party_type: str | None,
	party: str | None,
	account: str | None,
	payment_type: str | None,
):
	validate_payment_reference_doctype(reference_doctype)
	frappe.has_permission("Payment Entry", "write", throw=True)

	return get_reference_details(
		reference_doctype,
		reference_name,
		party_account_currency,
		party_type,
		party,
		account,
		payment_type,
	)


def get_reference_details(
	reference_doctype: str,
	reference_name: str,
	party_account_currency: str | None,
	party_type: str | None,
	party: str | None,
	account: str | None,
	payment_type: str | None,
):
	ref_doc = frappe.get_doc(reference_doctype, reference_name)
	return _get_reference_details(ref_doc, party_account_currency, party_type, party, account, payment_type)


def _get_reference_details(ref_doc, party_account_currency, party_type, party, account, payment_type):
	reference_details = frappe._dict({
		"total_amount": 0,
		"outstanding_amount": 0,
		"exchange_rate": 1,
		"bill_no": ref_doc.get("bill_no"),
		"posting_date": ref_doc.get("posting_date") or ref_doc.get("transaction_date"),
		"due_date": ref_doc.get("due_date"),
	})

	if hasattr(ref_doc, "get_reference_details_for_payment"):
		reference_details.update(ref_doc.get_reference_details_for_payment(party_type, party, account, payment_type))

	return reference_details


@frappe.whitelist()
def get_payment_entry_for_form(
	dt: str,
	dn: str,
	bank_account: str | None = None,
	bank_amount: float | None = None,
	is_advance: bool = False,
	is_advance_return: bool = False,
	party_type: str | None = None,
	mode_of_payment: str | None = None,
	is_pos: bool = False,
	pos_profile: str | None = None,
):
	validate_payment_reference_doctype(dt)
	frappe.has_permission("Payment Entry", "create", throw=True)

	return get_payment_entry(
		dt=dt,
		dn=dn,
		bank_account=bank_account,
		bank_amount=bank_amount,
		is_advance=is_advance,
		is_advance_return=is_advance_return,
		party_type=party_type,
		mode_of_payment=mode_of_payment,
		is_pos=is_pos,
		pos_profile=pos_profile,
	)


def get_payment_entry(
	dt: str,
	dn: str,
	bank_account: str | None = None,
	bank_amount: float | None = None,
	is_advance: bool = False,
	is_advance_return: bool = False,
	party_type: str | None = None,
	mode_of_payment: str | None = None,
	is_pos: bool = False,
	pos_profile: str | None = None,
):
	doc = frappe.get_doc(dt, dn)
	if dt in ("Sales Order", "Purchase Order", "Proforma Invoice") and flt(doc.per_billed, 2) > 0:
		frappe.throw(_("Can only make payment against unbilled {0}").format(dt))

	is_advance = cint(is_advance)
	is_advance_return = cint(is_advance_return)
	is_pos = cint(is_pos)

	if hasattr(doc, "get_billing_party"):
		party_type, party, _party_name = doc.get_billing_party()
	else:
		if not party_type:
			frappe.throw(_("Party Type not provided and could not be determined"))
		party = doc.get(scrub(party_type)) or doc.get("party")

	# party account
	party_account = None
	if hasattr(doc, "get_party_account_for_payment"):
		party_account = doc.get_party_account_for_payment()

	if not party_account:
		party_account = get_party_account(party_type, party, doc.company)

	party_account_currency = doc.get("party_account_currency") or get_account_currency(party_account)

	payment_type = "Receive" if erpnext.get_party_account_type(party_type) == "Receivable" else "Pay"
	if dt == "Sales Invoice" and doc.outstanding_amount < 0:
		payment_type = "Pay"
	if dt == "Purchase Invoice" and doc.outstanding_amount < 0:
		payment_type = "Receive"
	elif dt == "Employee Advance" and is_advance_return:
		payment_type = "Receive"

	# amounts
	reference_details = _get_reference_details(doc, party_account_currency, party_type, party, party_account_currency, payment_type)
	grand_total = reference_details.total_amount
	outstanding_amount = reference_details.outstanding_amount
	exchange_rate = flt(reference_details.exchange_rate) or 1

	# bank or cash
	mode_of_payment = mode_of_payment or doc.get("mode_of_payment")

	bank = get_default_bank_cash_account(
		doc.company,
		"Bank",
		mode_of_payment=mode_of_payment,
		pos_profile=pos_profile if is_pos else None,
		account=bank_account,
		direction="incoming" if payment_type == "Receive" else "outgoing",
	)

	if not bank:
		bank = get_default_bank_cash_account(
			doc.company,
			"Cash",
			mode_of_payment=mode_of_payment,
			pos_profile=pos_profile if is_pos else None,
			account=bank_account,
			direction="incoming" if payment_type == "Receive" else "outgoing",
		)

	paid_amount = received_amount = 0
	if party_account_currency == bank.account_currency:
		if bank_amount:
			paid_amount = received_amount = flt(bank_amount)
		else:
			paid_amount = received_amount = abs(outstanding_amount)
	elif payment_type == "Receive":
		paid_amount = abs(outstanding_amount)
		if bank_amount:
			received_amount = bank_amount
		else:
			received_amount = paid_amount * exchange_rate
	else:
		received_amount = abs(outstanding_amount)
		if bank_amount:
			paid_amount = bank_amount
		else:
			# if party account currency and bank currency is different then populate paid amount as well
			paid_amount = received_amount * exchange_rate

	pe = frappe.new_doc("Payment Entry")
	pe.posting_date = getdate()

	dimensions = get_accounting_dimensions()
	for f in dimensions:
		if doc.get(f):
			pe.set(f, doc.get(f))

	pe.company = doc.company
	pe.branch = doc.get("branch")
	pe.cost_center = doc.get("cost_center")
	pe.project = doc.get("project")

	pe.payment_type = payment_type
	pe.party_type = party_type
	pe.party = party
	pe.contact_person = doc.get("contact_person")
	pe.party_address = doc.get("customer_address") or doc.get("supplier_address")

	pe.mode_of_payment = mode_of_payment
	pe.ensure_supplier_is_not_blocked(is_payment=True)

	pe.is_pos = is_pos
	pe.pos_profile = pos_profile if pe.is_pos else None

	pe.paid_from = party_account if payment_type == "Receive" else bank.account
	pe.paid_to = party_account if payment_type == "Pay" else bank.account
	pe.paid_from_account_currency = party_account_currency if payment_type == "Receive" else bank.account_currency
	pe.paid_to_account_currency = party_account_currency if payment_type == "Pay" else bank.account_currency
	pe.paid_amount = paid_amount
	pe.received_amount = received_amount
	pe.letter_head = doc.get("letter_head")

	if pe.party_type in ["Customer", "Supplier"]:
		party_bank_account = get_party_bank_account(pe.party_type, pe.party, pe.company)
		pe.set("bank_account", party_bank_account)
		pe.set_bank_account_data()

	frappe.utils.call_hook_method("get_payment_entry", doc, pe)

	set_taxes = is_advance and frappe.get_cached_value("Accounts Settings", None, "apply_taxes_on_advance_payment")
	pe.run_method("postprocess_after_mapping", reset_taxes=set_taxes)

	amount_before_tax_field = "paid_amount_before_tax" if payment_type == "Receive" else "received_amount_before_tax"
	amount_before_tax = flt(pe.get(amount_before_tax_field))

	# only Purchase Invoice can be blocked individually
	if doc.doctype == "Purchase Invoice" and doc.invoice_is_blocked():
		frappe.msgprint(_("{0} is on hold till {1}".format(doc.name, doc.release_date)))
	else:
		if (
			doc.doctype in ("Sales Invoice", "Purchase Invoice")
			and frappe.get_cached_value("Payment Terms Template", doc.payment_terms_template, "allocate_payment_based_on_payment_terms")
		):
			for r in get_reference_as_per_payment_terms(doc.payment_schedule, dt, dn, doc, grand_total, outstanding_amount):
				pe.append("references", r)
		else:
			to_allocate_amount = amount_before_tax or outstanding_amount
			allocated_amount = min(to_allocate_amount, outstanding_amount)
			if allocated_amount:
				pe.append("references", {
					"reference_doctype": dt,
					"reference_name": dn,
					"bill_no": doc.get("bill_no"),
					"due_date": doc.get("due_date"),
					"total_amount": grand_total,
					"outstanding_amount": outstanding_amount,
					"allocated_amount": allocated_amount,
				})

	pe.run_method("postprocess_after_mapping", reset_taxes=False)
	return pe


def get_reference_as_per_payment_terms(payment_schedule, dt, dn, doc, grand_total, outstanding_amount):
	references = []
	for payment_term in payment_schedule:
		payment_term_outstanding = flt(payment_term.payment_amount - payment_term.paid_amount,
				payment_term.precision("payment_amount"))

		if payment_term_outstanding:
			references.append({
				"reference_doctype": dt,
				"reference_name": dn,
				"bill_no": doc.get("bill_no"),
				"due_date": doc.get("due_date"),
				"total_amount": grand_total,
				"outstanding_amount": outstanding_amount,
				"payment_term": payment_term.payment_term,
				"allocated_amount": payment_term_outstanding,
			})

	return references


def get_paid_amount(dt, dn, party_type, party, account, due_date):
	if party_type == "Customer":
		dr_or_cr = "credit_in_account_currency - debit_in_account_currency"
	else:
		dr_or_cr = "debit_in_account_currency - credit_in_account_currency"

	paid_amount = frappe.db.sql("""
		select ifnull(sum({dr_or_cr}), 0) as paid_amount
		from `tabGL Entry`
		where against_voucher_type = %s
			and against_voucher = %s
			and party_type = %s
			and party = %s
			and account = %s
			and due_date = %s
			and {dr_or_cr} > 0
	""".format(dr_or_cr=dr_or_cr), (dt, dn, party_type, party, account, due_date))

	return paid_amount[0][0] if paid_amount else 0


@frappe.whitelist()
def get_party_and_account_balance(
	company: str,
	date: str | datetime.date | None,
	paid_from: str | None = None,
	paid_to: str | None = None,
	ptype: str | None = None,
	pty: str | None = None,
	cost_center: str | None = None,
):
	check_form_permission("Payment Entry")

	return frappe._dict({
		"party_balance": get_balance_on(party_type=ptype, party=pty, date=date, cost_center=cost_center, company=company),
		"paid_from_account_balance": get_balance_on(paid_from, date=date, cost_center=cost_center),
		"paid_to_account_balance": get_balance_on(paid_to, date=date, cost_center=cost_center),
	})


def get_all_payment_reference_doctypes():
	valid_reference_doctypes = []
	for party_type in erpnext.get_all_party_types():
		valid_reference_doctypes += get_valid_payment_reference_doctypes(party_type)

	valid_reference_doctypes = set(valid_reference_doctypes)
	return valid_reference_doctypes


def validate_payment_reference_doctype(doctype):
	# Users who can make payments may pay documents they can't open, so builders check the DocType, not read
	if doctype not in get_all_payment_reference_doctypes():
		frappe.throw(_("Payment against {0} is not allowed").format(_(doctype)))


def get_valid_payment_reference_doctypes(party_type):
	valid_reference_doctypes = []
	if party_type == "Customer":
		valid_reference_doctypes = ["Sales Invoice", "Proforma Invoice", "Sales Order"]
	elif party_type == "Supplier":
		valid_reference_doctypes = ["Purchase Invoice", "Purchase Order", "Landed Cost Voucher"]
	elif party_type == "Employee":
		valid_reference_doctypes = ["Expense Claim", "Employee Advance"]
	elif party_type == "Letter of Credit":
		valid_reference_doctypes = ["Purchase Invoice", "Landed Cost Voucher"]

	hooked_reference_doctypes_map = frappe.get_hooks("valid_payment_reference_doctypes") or {}
	hooked_reference_doctypes = hooked_reference_doctypes_map.get(party_type) or []
	for doctype in hooked_reference_doctypes:
		if doctype not in valid_reference_doctypes:
			valid_reference_doctypes.append(doctype)

	valid_reference_doctypes += ["Journal Entry", "Payment Entry"]

	return valid_reference_doctypes


@frappe.whitelist()
def make_payment_order(source_name: str, target_doc: str | Document | None = None):
	from frappe.model.mapper import get_mapped_doc

	def set_missing_values(source, target):
		target.payment_order_type = "Payment Entry"

	def update_item(source_doc, target_doc, source_parent, target_parent):
		target_doc.bank_account = source_parent.party_bank_account
		target_doc.amount = source_doc.allocated_amount
		target_doc.account = source_parent.paid_to
		target_doc.payment_entry = source_parent.name
		target_doc.supplier = source_parent.party
		target_doc.mode_of_payment = source_parent.mode_of_payment

	doclist = get_mapped_doc("Payment Entry", source_name, {
		"Payment Entry": {
			"doctype": "Payment Order",
			"validation": {
				"docstatus": ["=", 1],
			},
		},
		"Payment Entry Reference": {
			"doctype": "Payment Order Reference",
			"validation": {
				"docstatus": ["=", 1],
			},
			"postprocess": update_item,
		},

	}, target_doc, set_missing_values)

	return doclist


@frappe.whitelist()
def get_reference_no_series(payment_type: str | None, mode_of_payment: str | None):
	if not payment_type or not mode_of_payment:
		return None

	field_map = {
		"Pay": "series_pay",
		"Receive": "series_receive",
		"Internal Transfer": "series_internal_transfer",
	}
	fieldname = field_map.get(payment_type)
	if not fieldname:
		return None

	series = frappe.get_cached_value("Mode of Payment", mode_of_payment, fieldname)
	if not cstr(series).strip():
		return None

	return series
