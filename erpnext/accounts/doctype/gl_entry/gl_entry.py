# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.database.utils import drop_index_if_exists
from frappe.model.document import Document
from frappe.model.meta import get_field_precision
from frappe.utils import cint, flt, formatdate, getdate
from frappe.utils.caching import request_cache

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_checks_for_pl_and_bs_accounts
from erpnext.accounts.doctype.accounting_period.accounting_period import get_closed_accounting_period
from erpnext.accounts.utils import get_account_currency, get_fiscal_year
from erpnext.exceptions import InvalidAccountCurrency

exclude_from_linked_with = True


class ClosedAccountingPeriod(frappe.ValidationError):
	pass


class AccountsFrozen(frappe.ValidationError):
	pass


class GLEntry(Document):
	def autoname(self):
		"""
		Temporarily name doc for fast insertion
		name will be changed using autoname options (in a scheduled job)
		"""
		self.name = frappe.generate_hash(txt="", length=15)

	def validate(self):
		self.flags.ignore_submit_comment = True
		self.check_mandatory()
		self.validate_and_set_fiscal_year()
		remove_dimensions_not_allowed_for_bs_account(self)
		self.validate_cost_center()

		if not self.flags.from_repost and not self.flags.adv_adj:
			self.validate_party()

		if not self.flags.from_repost:
			self.validate_currency()
			self.validate_account_details()
			self.check_pl_account()

		if not self.flags.from_repost and not self.flags.adv_adj:
			self.validate_cost_center_for_pl_and_bs()
			if not self.flags.ignore_mandatory_dimension:
				self.validate_dimensions_for_pl_and_bs()

		validate_closed_accounting_period(self.company, self.posting_date, self.voucher_type, self.flags.adv_adj)
		check_freezing_date(self.company, self.posting_date, self.flags.adv_adj)
		validate_frozen_account(self.account, self.flags.adv_adj)

	def on_update_with_args(self):
		validate_balance_type(self.account, self.flags.adv_adj)

	def check_mandatory(self):
		mandatory = ["account", "voucher_type", "voucher_no", "company"]
		for k in mandatory:
			if not self.get(k):
				frappe.throw(_("{0} is required").format(_(self.meta.get_label(k))))

		if self.party and not self.party_type:
			frappe.throw(_("Party is set but Party Type is not provided"))
		if self.party_type and not self.party:
			frappe.throw(_("Party Type is set but Party is not provided"))
		if self.against_voucher and not self.against_voucher_type:
			frappe.throw(_("Against Voucher is set but Against Voucher Type is not provided"))
		if self.against_voucher_type and not self.against_voucher:
			frappe.throw(_("Against Voucher is set but Against Voucher Type is not provided"))

		account_type = frappe.db.get_value("Account", self.account, "account_type", cache=1)
		if not (self.party_type and self.party):
			if account_type == "Receivable":
				frappe.throw(_("{0} {1}: Party is required against Receivable account {2}")
					.format(self.voucher_type, self.voucher_no, self.account))
			elif account_type == "Payable":
				frappe.throw(_("{0} {1}: Party is required against Payable account {2}")
					.format(self.voucher_type, self.voucher_no, self.account))

		if self.party and account_type not in ("Receivable", "Payable"):
			frappe.throw(_("{0} {1}: Party cannot be set for Account {2} because it is neither a Receivable or Payable account")
				.format(self.voucher_type, self.voucher_no, self.account))

		# Zero value transaction is not allowed
		if not (flt(self.debit, self.precision("debit")) or flt(self.credit, self.precision("credit"))):
			frappe.throw(_("{0} {1}: Either debit or credit amount is required for {2}")
				.format(self.voucher_type, self.voucher_no, self.account))

	def validate_cost_center_for_pl_and_bs(self):
		report_type = frappe.db.get_value("Account", self.account, "report_type", cache=1)

		if not self.cost_center and self.voucher_type != "Period Closing Voucher":
			if report_type == "Profit and Loss":
				frappe.throw(_("{0} {1}: Cost Center is required for 'Profit and Loss' account {2}. Please set up a default Cost Center for the Company.").format(
					self.voucher_type, self.voucher_no, self.account,
				))
			elif report_type == "Balance Sheet" and frappe.db.get_single_value("Accounts Settings", "cost_center_mandatory_in_entry_of_bs_account"):
				frappe.throw(_("{0} {1}: Cost Center is required for 'Balance Sheet' account {2}. Please select Cost Center.").format(
					self.voucher_type, self.voucher_no, self.account,
				))

	def validate_dimensions_for_pl_and_bs(self):
		report_type = frappe.db.get_value("Account", self.account, "report_type", cache=1)

		accounting_dimensions = get_checks_for_pl_and_bs_accounts()
		if accounting_dimensions:
			account_doc = frappe.get_cached_doc("Account", self.account)
			mandatory_for_account = [d.accounting_dimension for d in account_doc.mandatory_accounting_dimensions]

			for dimension in get_checks_for_pl_and_bs_accounts():
				if (
					dimension.name in mandatory_for_account
					and self.company == dimension.company
					and not dimension.disabled
				):
					frappe.throw(_("Accounting Dimension {0} is required for Account {1}.").format(
						frappe.bold(dimension.label), frappe.bold(self.account),
					))

				if (
					report_type == "Profit and Loss"
					and self.company == dimension.company
					and dimension.mandatory_for_pl
					and not dimension.disabled
				):
					if not self.get(dimension.fieldname):
						frappe.throw(_("Accounting Dimension {0} is required for 'Profit and Loss' Account {1}.").format(
							frappe.bold(dimension.label), frappe.bold(self.account),
						))

				if (
					report_type == "Balance Sheet"
					and self.company == dimension.company
					and dimension.mandatory_for_bs
					and not dimension.disabled
				):
					if not self.get(dimension.fieldname):
						frappe.throw(_("Accounting Dimension {0} is required for 'Balance Sheet' Account {1}.").format(
							frappe.bold(dimension.label), frappe.bold(self.account),
						))

	def check_pl_account(self):
		report_type = frappe.db.get_value("Account", self.account, "report_type", cache=1)

		if (
			self.is_opening == "Yes"
			and report_type == "Profit and Loss"
			and self.voucher_type not in ("Purchase Invoice", "Sales Invoice", "Journal Entry")
		):
			frappe.throw(_("{0} {1}: 'Profit and Loss' type account {2} not allowed in Opening Entry")
				.format(self.voucher_type, self.voucher_no, self.account))

	def validate_account_details(self):
		"""Account must be ledger, active and not freezed"""

		ret = frappe.db.get_value("Account", self.account, ("is_group", "company"), as_dict=1, cache=1)

		if ret.is_group:
			frappe.throw(_("{0} {1}: Account {2} is a Group Account and group accounts cannot be used in transactions").format(
				self.voucher_type, self.voucher_no, self.account,
			))

		if ret.company != self.company:
			frappe.throw(_("{0} {1}: Account {2} does not belong to Company {3}").format(
				self.voucher_type, self.voucher_no, self.account, self.company,
			))

	def validate_cost_center(self):
		if not hasattr(self, "cost_center_company"):
			self.cost_center_company = {}

		def _get_cost_center_company():
			if not self.cost_center_company.get(self.cost_center):
				self.cost_center_company[self.cost_center] = frappe.db.get_value("Cost Center", self.cost_center, "company", cache=1)

			return self.cost_center_company[self.cost_center]

		def _check_is_group():
			return cint(frappe.get_cached_value("Cost Center", self.cost_center, "is_group"))

		if self.cost_center and _get_cost_center_company() != self.company:
			frappe.throw(_("{0} {1}: Cost Center {2} does not belong to Company {3}")
				.format(self.voucher_type, self.voucher_no, self.cost_center, self.company))

		if self.cost_center and _check_is_group():
			frappe.throw(_("""{0} {1}: Cost Center {2} is a group cost center and group cost centers cannot
				be used in transactions""").format(self.voucher_type, self.voucher_no, frappe.bold(self.cost_center)))

	def validate_party(self):
		from erpnext.accounts.party import validate_party_frozen_disabled
		if self.party_type and self.party:
			validate_party_frozen_disabled(self.party_type, self.party)

	def validate_currency(self):
		company_currency = erpnext.get_company_currency(self.company)
		account_currency = get_account_currency(self.account)

		if not self.account_currency:
			self.account_currency = company_currency

		if account_currency != self.account_currency:
			frappe.throw(_("{0} {1}: Accounting Entry for {2} can only be made in currency: {3}")
				.format(self.voucher_type, self.voucher_no, self.account,
				(account_currency or company_currency)), InvalidAccountCurrency)

		if self.party_type and self.party:
			validate_party_gle_currency(self.party_type, self.party, self.company, self.account_currency)

	def validate_and_set_fiscal_year(self):
		if not self.fiscal_year:
			self.fiscal_year = get_fiscal_year(self.posting_date, company=self.company)[0]


def validate_balance_type(account, adv_adj=False):
	if adv_adj or not account:
		return

	balance_must_be = frappe.db.get_value("Account", account, "balance_must_be", cache=1)
	if balance_must_be:
		balance = frappe.db.sql("""
			select sum(debit) - sum(credit)
			from `tabGL Entry`
			where account = %s
		""", account)[0][0]

		if (
			(balance_must_be == "Debit" and flt(balance) < 0)
			or (balance_must_be == "Credit" and flt(balance) > 0)
		):
			frappe.throw(_("Balance for Account {0} must always be {1}").format(account, _(balance_must_be)))


def warn_about_closed_posting_date(company, posting_date, voucher_type):
	"""When a draft is saved. Submitting it is refused, or allowed by the user's role."""
	if not company or not posting_date:
		return

	messages = []
	closed_accounting_period = get_closed_accounting_period(company, posting_date, voucher_type)
	if closed_accounting_period:
		messages.append(_("Posting Date {0} is within the closed Accounting Period {1}.").format(
			frappe.bold(formatdate(posting_date)), frappe.bold(closed_accounting_period)))

	if is_in_frozen_period(company, posting_date):
		messages.append(_("Posting Date {0} is in the frozen period: accounts of {1} are frozen up to {2}.").format(
			frappe.bold(formatdate(posting_date)),
			frappe.bold(company),
			frappe.bold(formatdate(get_accounts_frozen_till_date(company))),
		))

	if not messages:
		return

	if closed_accounting_period or is_frozen_for_user(company, posting_date):
		messages.append(_("The draft is saved, but can't be submitted on this date."))
	else:
		messages.append(_("Your role allows you to submit it."))

	frappe.msgprint("<br>".join(messages), title=_("Closed or Frozen Period"), indicator="orange")


def check_freezing_date(company, posting_date, adv_adj=False):
	"""
		Nobody can do GL Entries or Stock Ledger Entries where posting date is before freezing date
		except authorized person
	"""
	if adv_adj:
		return

	if is_frozen_for_user(company, posting_date):
		frappe.throw(_("Accounts of {0} are frozen up to {1}. You are not authorized to add or update entries in that period.").format(
			frappe.bold(company),
			frappe.bold(formatdate(get_accounts_frozen_till_date(company))),
		), AccountsFrozen)

	if is_in_frozen_period(company, posting_date):
		warn_about_frozen_period(company)


# once, not for each GL Entry
@request_cache
def warn_about_frozen_period(company):
	frappe.msgprint(
		_("Accounts of {0} are frozen up to {1}. This changes accounting or stock entries in that period, which your role allows.").format(
			frappe.bold(company),
			frappe.bold(formatdate(get_accounts_frozen_till_date(company))),
		),
		title=_("Frozen Period"),
		indicator="orange",
	)


def is_frozen_for_user(company, posting_date):
	if not is_in_frozen_period(company, posting_date):
		return False

	frozen_accounts_modifier = frappe.db.get_single_value("Accounts Settings", "frozen_accounts_modifier", cache=1)
	return frozen_accounts_modifier not in frappe.get_roles()


def is_in_frozen_period(company, posting_date):
	frozen_till_date = get_accounts_frozen_till_date(company)
	return bool(frozen_till_date) and getdate(posting_date) <= getdate(frozen_till_date)


def get_accounts_frozen_till_date(company):
	# not the document cache, which can be out of date for a moment after a change
	return frappe.db.get_value("Company", company, "accounts_frozen_till_date", cache=True)


def validate_frozen_account(account, adv_adj=False):
	if adv_adj:
		return

	frozen_account = frappe.db.get_value("Account", account, "freeze_account", cache=1)
	if frozen_account != "Yes":
		return

	frozen_accounts_modifier = frappe.db.get_single_value("Accounts Settings", "frozen_accounts_modifier", cache=1)
	if not frozen_accounts_modifier:
		frappe.throw(_("Account {0} is frozen").format(account))
	elif frozen_accounts_modifier not in frappe.get_roles():
		frappe.throw(_("Not authorized to edit frozen Account {0}").format(account))


def validate_closed_accounting_period(company, posting_date, voucher_type, adv_adj=False):
	if adv_adj:
		return

	closed_accounting_period = get_closed_accounting_period(company, posting_date, voucher_type, cache=True)
	if closed_accounting_period:
		frappe.throw(_("You cannot create or cancel any accounting entries within in the closed Accounting Period {0}").format(
			frappe.bold(closed_accounting_period),
		), ClosedAccountingPeriod)


def update_against_account(voucher_type, voucher_no):
	entries = frappe.db.get_all("GL Entry",
		filters={"voucher_type": voucher_type, "voucher_no": voucher_no},
		fields=["name", "party", "against", "debit", "credit", "account", "company"])

	if not entries:
		return
	company_currency = erpnext.get_company_currency(entries[0].company)
	precision = get_field_precision(frappe.get_meta("GL Entry")
			.get_field("debit"), currency=company_currency)

	accounts_debited, accounts_credited = [], []
	for d in entries:
		if flt(d.debit, precision) > 0:
			accounts_debited.append(d.party or d.account)
		if flt(d.credit, precision) > 0:
			accounts_credited.append(d.party or d.account)

	for d in entries:
		if flt(d.debit, precision) > 0:
			new_against = ", ".join(list(set(accounts_credited)))
		if flt(d.credit, precision) > 0:
			new_against = ", ".join(list(set(accounts_debited)))

		if d.against != new_against:
			frappe.db.set_value("GL Entry", d.name, "against", new_against)


def validate_party_gle_currency(party_type, party, company, party_account_currency):
	"""Validate party account currency with existing GL Entry's currency"""
	from erpnext.accounts.party import get_party_gle_currency
	existing_gle_currency = get_party_gle_currency(party_type, party, company)
	if existing_gle_currency and party_account_currency and party_account_currency != existing_gle_currency:
		frappe.throw(_("Accounting Entry for {0}: {1} can only be made in currency: {2}")
			.format(party_type, party, existing_gle_currency), InvalidAccountCurrency)


def remove_dimensions_not_allowed_for_bs_account(gle):
	from erpnext.accounts.utils import (
		get_allow_cost_center_in_entry_of_bs_account,
		get_allow_project_in_entry_of_bs_account,
	)

	if gle.account and frappe.db.get_value("Account", gle.account, "report_type", cache=1) != "Profit and Loss":
		if not get_allow_cost_center_in_entry_of_bs_account() and gle.cost_center:
			gle.cost_center = None
		if not get_allow_project_in_entry_of_bs_account() and gle.project:
			gle.project = None


def on_doctype_update():
	frappe.db.add_index("GL Entry", ["party", "party_type"])

	# every new table gets it, but the list is sorted by creation
	drop_index_if_exists("tabGL Entry", "modified")
