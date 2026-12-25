"""When a voucher's stock accounting should change but its own GL Entries can't, as its period is closed or frozen, a
Journal Entry posts the difference on an open date:

	difference = the voucher's expected GL Entries - its own GL Entries - its adjustments so far
"""

import frappe
from frappe import _
from frappe.utils import create_batch, cstr, flt

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.accounts.doctype.accounting_period.accounting_period import get_closed_accounting_period
from erpnext.accounts.doctype.gl_entry.gl_entry import (
	AccountsFrozen,
	ClosedAccountingPeriod,
	is_frozen_for_user,
	remove_dimensions_not_allowed_for_bs_account,
)
from erpnext.accounts.utils import get_account_currency

ADJUSTMENT_ENTRY_TYPE = "Stock Accounting Adjustment"


def is_adjustable(doc):
	"""An invoice that updates stock itself would also need its stock account adjusted"""
	return doc.doctype == "Sales Invoice" and not doc.update_stock


def is_adjustment_allowed():
	role = frappe.db.get_single_value("Accounts Settings", "stock_accounting_adjustment_role", cache=True)
	return bool(role) and role in frappe.get_roles()


def can_post_adjustment(company, posting_date):
	if get_closed_accounting_period(company, posting_date, "Journal Entry"):
		return False
	return not is_frozen_for_user(posting_date)


def get_gl_entries_for_repost(doc, gl_entries=None, adjustments=None):
	"""What the voucher's own GL Entries should be: without what its adjustments already posted"""
	if gl_entries is None:
		gl_entries = doc.get_gl_entries() or []
	if not is_adjustable(doc):
		return gl_entries

	if adjustments is None:
		voucher = (doc.doctype, doc.name)
		adjustments = get_adjustment_gl_entries([voucher], for_update=has_adjustments()).get(voucher, [])

	gl_entries = list(gl_entries)
	for d in adjustments:
		dimensions = {fieldname: d.get(fieldname) for fieldname in get_dimension_fields()}
		gl_entries.append(doc.get_gl_dict({
			"account": d.account,
			"against": d.against,
			"debit": flt(d.credit),
			"credit": flt(d.debit),
			**dimensions,
		}, d.account_currency))

	return gl_entries


def has_adjustments():
	"""Without any, locking reads for them would only make other Journal Entries wait"""
	if frappe.db.get_single_value("Accounts Settings", "stock_accounting_adjustment_role", cache=True):
		return True
	return bool(frappe.db.sql("select name from `tabJournal Entry` where adjustment_against > '' limit 1"))


def lock_adjustments(companies):
	"""Before any locking read of adjustments: these also lock the place where new Journal Entries go, so two
	transactions posting some would each wait for the other"""
	frappe.db.sql("select name from `tabCompany` where name in %s order by name for update", [sorted(companies)])


def get_adjustments_posted_concurrently(vouchers, known_adjustments):
	"""The adjustments of vouchers for which another transaction posted or cancelled one since this one started"""
	if not vouchers:
		return {}

	adjustments = get_adjustment_gl_entries(vouchers, for_update=True)
	changed = {}
	for voucher in vouchers:
		current = adjustments.get(voucher, [])
		known = known_adjustments.get(voucher, [])
		if {d.voucher_no for d in current} != {d.voucher_no for d in known}:
			changed[voucher] = current

	return changed


def get_adjustment_gl_entries(vouchers, for_update=False):
	"""GL Entries of each voucher's adjustments, with the Stock Reconciliation that caused them"""
	lock = "for update" if for_update else ""
	vouchers = {d for d in vouchers if d[0] == "Sales Invoice"}

	journal_entries = {}
	# a long list can scan the whole table
	for batch in create_batch(sorted({voucher_no for _voucher_type, voucher_no in vouchers}), 100):
		for d in frappe.db.sql(f"""
			select name, adjustment_against_type, adjustment_against, stock_reconciliation
			from `tabJournal Entry`
			where adjustment_against in %s and docstatus = 1
			{lock}
		""", [batch], as_dict=True):
			if (d.adjustment_against_type, d.adjustment_against) in vouchers:
				journal_entries[d.name] = d

	if not journal_entries:
		return {}

	gl_entries = frappe.db.sql(f"""
		select *
		from `tabGL Entry`
		where voucher_type = 'Journal Entry' and voucher_no in %s
		{lock}
	""", [list(journal_entries)], as_dict=True)

	adjustments = {}
	for gle in gl_entries:
		journal_entry = journal_entries[gle.voucher_no]
		gle.stock_reconciliation = journal_entry.stock_reconciliation
		key = (journal_entry.adjustment_against_type, journal_entry.adjustment_against)
		adjustments.setdefault(key, []).append(gle)

	return adjustments


def get_difference_rows(doc, expected_gle, existing_gle, adjustments):
	"""Balanced rows for a Journal Entry, or None if one can't post the difference"""
	# the invoice's other entries can differ for good reasons, like deferred revenue posted later under its number
	cost_accounts = set()
	for d in doc.items:
		if d.unbilled_stock_account:
			cost_accounts.update([d.expense_account, d.unbilled_stock_account])

	expected_gle = [d for d in expected_gle if d.account in cost_accounts]
	existing_gle = [d for d in existing_gle if d.account in cost_accounts]
	adjustments = [d for d in adjustments if d.account in cost_accounts]

	expected_balances = get_account_balances(expected_gle)
	existing_balances = get_account_balances(existing_gle)
	adjusted_balances = get_account_balances(adjustments)
	precision = frappe.get_precision("GL Entry", "debit")

	rows = []
	for key in dict.fromkeys([*expected_balances, *existing_balances, *adjusted_balances]):
		account, party_type, party = key
		expected = expected_balances.get(key, {})
		existing = existing_balances.get(key, {})
		adjusted = adjusted_balances.get(key, {})

		if expected.keys() - existing.keys() and existing.keys() - expected.keys():
			# posted with other dimensions than now, which isn't a difference in cost: only post the account's total
			main_dimensions = max(expected, key=lambda d: abs(expected[d]))
			expected = {main_dimensions: sum(expected.values())}
			existing = {main_dimensions: sum(existing.values())}
			adjusted = {main_dimensions: sum(adjusted.values())}

		for dimensions in dict.fromkeys([*expected, *existing, *adjusted]):
			amount = flt(flt(expected.get(dimensions), precision) - flt(existing.get(dimensions), precision)
				- flt(adjusted.get(dimensions), precision), precision)
			if not amount:
				continue
			if party or get_account_currency(account) != erpnext.get_company_currency(doc.company):
				return None

			rows.append(frappe._dict(zip(get_dimension_fields(), dimensions, strict=True), account=account, amount=amount))

	# each entry is rounded on its own
	rounding_difference = flt(sum(d.amount for d in rows), precision)
	max_rounding_difference = (len(expected_gle) + len(existing_gle) + len(adjustments)) / 10**precision
	if abs(rounding_difference) > max_rounding_difference:
		return None
	if rounding_difference:
		largest_row = max(rows, key=lambda d: abs(d.amount))
		largest_row.amount = flt(largest_row.amount - rounding_difference, precision)

	return [d for d in rows if d.amount]


def get_account_balances(gl_entries):
	balances = {}
	for d in gl_entries:
		d = frappe._dict(d)
		remove_dimensions_not_allowed_for_bs_account(d)
		account_balances = balances.setdefault((d.account, cstr(d.party_type), cstr(d.party)), {})
		dimensions = tuple(cstr(d.get(fieldname)) for fieldname in get_dimension_fields())
		account_balances[dimensions] = account_balances.get(dimensions, 0) + flt(d.debit) - flt(d.credit)

	return balances


def get_dimension_fields():
	return ["cost_center", "project", *get_accounting_dimensions()]


def post_adjustments(vouchers, adjustment_args):
	"""vouchers: each with its doc, expected_gle and existing_gle"""
	adjustments = get_adjustment_gl_entries([(d.doc.doctype, d.doc.name) for d in vouchers], for_update=True)

	journal_entries = []
	for d in vouchers:
		rows = get_difference_rows(d.doc, d.expected_gle, d.existing_gle,
			adjustments.get((d.doc.doctype, d.doc.name), []))
		if rows:
			journal_entries.append(make_adjustment(d.doc, rows, adjustment_args))

	if journal_entries:
		frappe.msgprint(_("Stock accounting differences of vouchers posted by {0} Journal Entries: {1}").format(
			len(journal_entries),
			", ".join(frappe.get_desk_link("Journal Entry", d) for d in journal_entries),
		), title=_("Stock Accounting Adjustment"))


def make_adjustment(doc, rows, adjustment_args):
	journal_entry = frappe.new_doc("Journal Entry")
	journal_entry.update({
		"voucher_type": ADJUSTMENT_ENTRY_TYPE,
		"posting_date": adjustment_args.posting_date,
		"company": doc.company,
		"adjustment_against_type": doc.doctype,
		"adjustment_against": doc.name,
		"stock_reconciliation": adjustment_args.stock_reconciliation,
		"is_system_generated": 1,
		"user_remark": _("Stock accounting adjustment of {0} {1}").format(_(doc.doctype), doc.name),
	})

	# some may be mandatory or part of the number series
	for fieldname in {"branch", *get_dimension_fields()}:
		if journal_entry.meta.has_field(fieldname):
			journal_entry.set(fieldname, doc.get(fieldname))
	if not journal_entry.cost_center:
		journal_entry.cost_center = next((d.cost_center for d in rows if d.cost_center), None)

	for d in rows:
		amount = d.pop("amount")
		journal_entry.append("accounts", {
			**d,
			"debit_in_account_currency": amount if amount > 0 else 0,
			"credit_in_account_currency": -amount if amount < 0 else 0,
		})

	journal_entry.flags.stock_accounting_adjustment = True
	journal_entry.flags.ignore_permissions = True
	journal_entry.flags.ignore_mandatory = True
	journal_entry.flags.ignore_mandatory_dimension = True
	# posted while its Stock Reconciliation is being cancelled
	journal_entry.flags.ignore_links = adjustment_args.is_cancelled
	journal_entry.insert()
	journal_entry.submit()
	return journal_entry.name


def cancel_adjustments(doc):
	if not is_adjustable(doc) or not has_adjustments():
		return

	lock_adjustments([doc.company])
	for name in get_adjustment_names(doc.doctype, doc.name, for_update=True):
		journal_entry = frappe.get_doc("Journal Entry", name)
		validate_adjustment_can_be_cancelled(journal_entry)
		journal_entry.flags.ignore_permissions = True
		journal_entry.cancel()


def get_adjustment_names(voucher_type, voucher_no, for_update=False):
	lock = "for update" if for_update else ""
	return frappe.db.sql_list(f"""
		select name
		from `tabJournal Entry`
		where adjustment_against_type = %s and adjustment_against = %s and docstatus = 1
		order by creation
		{lock}
	""", [voucher_type, voucher_no])


def validate_adjustment_can_be_cancelled(journal_entry):
	if can_post_adjustment(journal_entry.company, journal_entry.posting_date):
		return

	closed_period = get_closed_accounting_period(journal_entry.company, journal_entry.posting_date, "Journal Entry")
	frappe.throw(_("{0} {1} can't be cancelled because its stock accounting was adjusted by {2}, which is in a closed or frozen period").format(
		_(journal_entry.adjustment_against_type),
		frappe.bold(journal_entry.adjustment_against),
		frappe.get_desk_link("Journal Entry", journal_entry.name),
	), exc=ClosedAccountingPeriod if closed_period else AccountsFrozen)
