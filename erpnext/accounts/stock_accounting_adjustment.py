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
		adjustments = get_adjustment_rows([voucher], for_update=has_adjustments()).get(voucher, [])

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
	return bool(frappe.db.sql("select name from `tabJournal Entry Account` where adjusted_stock_voucher > '' limit 1"))


def lock_adjustments(companies):
	"""Before any locking read of adjustments: these also lock the place where new Journal Entries go, so two
	transactions posting some would each wait for the other"""
	frappe.db.sql("select name from `tabCompany` where name in %s order by name for update", [sorted(companies)])


def get_adjustments_posted_concurrently(vouchers, known_adjustments):
	"""The adjustments of vouchers for which another transaction posted or cancelled one since this one started"""
	if not vouchers:
		return {}

	adjustments = get_adjustment_rows(vouchers, for_update=True)
	changed = {}
	for voucher in vouchers:
		current = adjustments.get(voucher, [])
		known = known_adjustments.get(voucher, [])
		if {d.journal_entry for d in current} != {d.journal_entry for d in known}:
			changed[voucher] = current

	return changed


def get_adjustment_rows(vouchers, for_update=False):
	"""Journal Entry rows of each voucher's adjustments, with the Stock Reconciliation that caused them"""
	lock = "for update" if for_update else ""
	vouchers = {d for d in vouchers if d[0] == "Sales Invoice"}
	# as in the row's GL Entry
	dimensions = ", ".join(f"coalesce(nullif(jea.{d}, ''), je.{d}) as {d}" for d in get_dimension_fields())

	adjustments = {}
	# a long list can scan the whole table
	for batch in create_batch(sorted({voucher_no for _voucher_type, voucher_no in vouchers}), 100):
		for d in frappe.db.sql(f"""
			select jea.adjusted_stock_voucher_type, jea.adjusted_stock_voucher, je.name as journal_entry, je.stock_reconciliation,
				jea.account, jea.account_currency, jea.party_type, jea.party, jea.against_account as against,
				jea.debit, jea.credit, {dimensions}
			from `tabJournal Entry Account` jea
			inner join `tabJournal Entry` je on je.name = jea.parent
			where jea.adjusted_stock_voucher in %s and jea.docstatus = 1
			{lock}
		""", [batch], as_dict=True):
			voucher = (d.adjusted_stock_voucher_type, d.adjusted_stock_voucher)
			if voucher in vouchers:
				adjustments.setdefault(voucher, []).append(d)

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
	adjustments = get_adjustment_rows([(d.doc.doctype, d.doc.name) for d in vouchers], for_update=True)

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
			"adjusted_stock_voucher_type": doc.doctype,
			"adjusted_stock_voucher": doc.name,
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


def validate_no_adjustments(doc):
	"""With a lock: frappe's own check for linked documents misses one that another transaction has just posted"""
	if not is_adjustable(doc) or not has_adjustments():
		return

	lock_adjustments([doc.company])
	journal_entries = get_adjustment_names(doc.doctype, doc.name, for_update=True)
	if journal_entries:
		frappe.throw(_("{0} {1} can't be cancelled because its stock accounting was adjusted. Cancel these Journal Entries first: {2}").format(
			_(doc.doctype),
			frappe.bold(doc.name),
			", ".join(frappe.get_desk_link("Journal Entry", d) for d in journal_entries),
		), exc=frappe.LinkExistsError)


def get_adjustment_names(voucher_type, voucher_no, for_update=False):
	lock = "for update" if for_update else ""
	journal_entries = frappe.db.sql_list(f"""
		select je.name
		from `tabJournal Entry Account` jea
		inner join `tabJournal Entry` je on je.name = jea.parent
		where jea.adjusted_stock_voucher_type = %s and jea.adjusted_stock_voucher = %s and jea.docstatus = 1
		order by je.creation
		{lock}
	""", [voucher_type, voucher_no])
	return list(dict.fromkeys(journal_entries))
