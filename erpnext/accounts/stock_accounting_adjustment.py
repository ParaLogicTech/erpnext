"""When a voucher's stock accounting should change but its own GL Entries can't, as its period is closed or frozen, a
Journal Entry posts the difference on an open date:

	difference = the voucher's expected GL Entries - its own GL Entries - its adjustments so far
"""

import frappe
from frappe import _
from frappe.utils import create_batch, cstr, flt, get_link_to_form

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_all_dimension_fields
from erpnext.accounts.doctype.accounting_period.accounting_period import get_closed_accounting_period
from erpnext.accounts.doctype.gl_entry.gl_entry import (
	is_frozen_for_user,
	remove_dimensions_not_allowed_for_bs_account,
)
from erpnext.accounts.utils import get_account_currency

ADJUSTMENT_ENTRY_TYPE = "Stock Accounting Adjustment"


def is_stock_accounting_adjustment_allowed():
	role = frappe.db.get_single_value("Accounts Settings", "stock_accounting_adjustment_role", cache=True)
	return bool(role) and role in frappe.get_roles()


def can_post_stock_accounting_adjustment(company, posting_date):
	if get_closed_accounting_period(company, posting_date, "Journal Entry"):
		return False
	return not is_frozen_for_user(posting_date)


def get_gl_entries_for_stock_repost(doc, gl_entries=None, adjustments=None):
	"""Without what its adjustments already posted"""
	if gl_entries is None:
		gl_entries = doc.get_gl_entries() or []
	if not doc.can_adjust_stock_accounting_automatically():
		return gl_entries

	if adjustments is None:
		voucher = (doc.doctype, doc.name)
		for_update = is_stock_accounting_adjustment_in_use()
		adjustments = get_stock_accounting_adjustment_rows([voucher], for_update=for_update).get(voucher, [])

	gl_entries = list(gl_entries)
	for d in adjustments:
		dimensions = {fieldname: d.get(fieldname) for fieldname in get_all_dimension_fields()}
		gl_entries.append(doc.get_gl_dict({
			"account": d.account,
			"against": d.against,
			"debit": flt(d.credit),
			"credit": flt(d.debit),
			**dimensions,
		}, d.account_currency))

	return gl_entries


def is_stock_accounting_adjustment_in_use():
	"""Skips locks that make other Journal Entries wait"""
	if frappe.db.get_single_value("Accounts Settings", "stock_accounting_adjustment_role", cache=True):
		return True
	return bool(frappe.db.exists("Journal Entry Account", {"adjusted_stock_voucher": ["is", "set"]}))


def wait_for_other_stock_accounting_adjustments():
	"""Prevents deadlocks: transactions posting adjustments go one at a time, by locking the feature's own setting"""
	frappe.db.sql("""
		select value
		from `tabSingles`
		where doctype = 'Accounts Settings' and field = 'stock_accounting_adjustment_role'
		for update
	""")


def get_concurrent_stock_accounting_adjustments(vouchers, known_adjustments):
	"""Those changed by another transaction since this one started"""
	if not vouchers:
		return {}

	adjustments = get_stock_accounting_adjustment_rows(vouchers, for_update=True)
	changed = {}
	for voucher in vouchers:
		current = adjustments.get(voucher, [])
		known = known_adjustments.get(voucher, [])
		if {d.journal_entry for d in current} != {d.journal_entry for d in known}:
			changed[voucher] = current

	return changed


def get_stock_accounting_adjustment_rows(vouchers, for_update=False):
	lock = "for update" if for_update else ""
	vouchers = {d for d in vouchers if d[0] == "Sales Invoice"}
	# as in the row's GL Entry
	dimensions = ", ".join(f"coalesce(nullif(jea.{d}, ''), je.{d}) as {d}" for d in get_all_dimension_fields())

	adjustments = {}
	# a long list can scan the whole table
	for batch in create_batch(sorted({voucher_no for _voucher_type, voucher_no in vouchers}), 100):
		for d in frappe.db.sql(f"""
			select jea.adjusted_stock_voucher_type, jea.adjusted_stock_voucher, je.name as journal_entry,
				je.stock_adjustment_source_type, je.stock_adjustment_source,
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


def get_stock_accounting_difference_rows(doc, expected_gle, existing_gle, adjustments):
	"""None if a Journal Entry can't post the difference"""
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

		no_longer_expected = existing.keys() - expected.keys()
		if expected.keys() - existing.keys() and no_longer_expected - get_item_dimensions(doc, account):
			# the voucher's dimensions changed after posting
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

			rows.append(frappe._dict({
				"account": account,
				"amount": amount,
				**dict(zip(get_all_dimension_fields(), dimensions, strict=True)),
			}))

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
		account_balances = balances.setdefault((d.account, cstr(d.party_type), cstr(d.party)), {})
		dimensions = get_dimensions(d)
		account_balances[dimensions] = account_balances.get(dimensions, 0) + flt(d.debit) - flt(d.credit)

	return balances


def get_item_dimensions(doc, account):
	"""Includes items without a cost, which have no GL Entries"""
	item_dimensions = set()
	for d in doc.get("items"):
		gle = frappe._dict({fieldname: d.get(fieldname) or doc.get(fieldname) for fieldname in get_all_dimension_fields()})
		gle.account = account
		item_dimensions.add(get_dimensions(gle))

	return item_dimensions


def get_dimensions(gle):
	remove_dimensions_not_allowed_for_bs_account(gle)
	return tuple(cstr(gle.get(fieldname)) for fieldname in get_all_dimension_fields())


def post_stock_accounting_adjustments(vouchers, adjustment_args):
	adjustments = get_stock_accounting_adjustment_rows([(d.doc.doctype, d.doc.name) for d in vouchers], for_update=True)

	journal_entries = []
	adjusted_vouchers = []
	for d in vouchers:
		rows = get_stock_accounting_difference_rows(d.doc, d.expected_gle, d.existing_gle,
			adjustments.get((d.doc.doctype, d.doc.name), []))
		if rows and is_stock_accounting_balance_changed(rows):
			journal_entry = make_adjustment(d.doc, rows, adjustment_args)
			journal_entries.append(journal_entry)
			adjusted_vouchers.append((journal_entry, d.doc))

	if journal_entries:
		add_comment_on_adjustment_source(adjusted_vouchers, adjustment_args)
		frappe.msgprint(_("Stock accounting differences of vouchers posted by {0} Journal Entries: {1}").format(
			len(journal_entries),
			", ".join(frappe.get_desk_link("Journal Entry", d) for d in journal_entries),
		), title=_("Stock Accounting Adjustment"))


def add_comment_on_adjustment_source(adjusted_vouchers, adjustment_args):
	if not adjustment_args.source:
		return

	if adjustment_args.is_cancelled:
		comment = _("Stock accounting adjustments posted on cancellation:")
	else:
		comment = _("Stock accounting adjustments posted:")

	links = "".join("<li>{0}</li>".format(_("Journal Entry {0} for {1} {2}").format(
		get_link_to_form("Journal Entry", journal_entry),
		_(doc.doctype),
		get_link_to_form(doc.doctype, doc.name),
	)) for journal_entry, doc in adjusted_vouchers)

	frappe.get_doc({
		"doctype": "Comment",
		"comment_type": "Comment",
		"comment_email": frappe.session.user,
		"reference_doctype": adjustment_args.source_type,
		"reference_name": adjustment_args.source,
		"content": f"{frappe.bold(comment)}<ol>{links}</ol>",
	}).insert(ignore_permissions=True)


def is_stock_accounting_balance_changed(rows):
	"""Reposting ignores differences in other dimensions too"""
	balances = {}
	for d in rows:
		key = (d.account, d.cost_center)
		balances[key] = balances.get(key, 0) + d.amount

	precision = frappe.get_precision("GL Entry", "debit")
	return any(flt(balance, precision) for balance in balances.values())


def make_adjustment(doc, rows, adjustment_args):
	journal_entry = frappe.new_doc("Journal Entry")
	journal_entry.update({
		"voucher_type": ADJUSTMENT_ENTRY_TYPE,
		"posting_date": adjustment_args.posting_date,
		"company": doc.company,
		"stock_adjustment_source_type": adjustment_args.source_type,
		"stock_adjustment_source": adjustment_args.source,
		"is_system_generated": 1,
		"user_remark": _("Stock accounting adjustment of {0} {1}").format(_(doc.doctype), doc.name),
	})

	# some may be mandatory or part of the number series
	for fieldname in {"branch", *get_all_dimension_fields()}:
		if not journal_entry.meta.has_field(fieldname):
			continue

		value = doc.get(fieldname)
		if fieldname not in ("branch", "cost_center"):
			if any(is_posted_with_header_dimension(row, fieldname, value) for row in rows):
				continue

		journal_entry.set(fieldname, value)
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
	# its source is being cancelled
	journal_entry.flags.ignore_links = adjustment_args.is_cancelled
	journal_entry.insert()
	journal_entry.submit()
	return journal_entry.name


def is_posted_with_header_dimension(row, fieldname, value):
	if row.get(fieldname):
		return False

	gl_entry = frappe._dict({"account": row.account, fieldname: value})
	remove_dimensions_not_allowed_for_bs_account(gl_entry)
	return bool(gl_entry.get(fieldname))


def validate_no_stock_accounting_adjustments(doc):
	"""The lock finds one just posted, unlike frappe's own check"""
	if not doc.can_adjust_stock_accounting_automatically() or not is_stock_accounting_adjustment_in_use():
		return

	wait_for_other_stock_accounting_adjustments()
	journal_entries = get_stock_accounting_adjustment_names(doc.doctype, doc.name, for_update=True)
	if journal_entries:
		frappe.throw(_("{0} {1} can't be cancelled because its stock accounting was adjusted. Cancel these Journal Entries first: {2}").format(
			_(doc.doctype),
			frappe.bold(doc.name),
			", ".join(frappe.get_desk_link("Journal Entry", d) for d in journal_entries),
		), exc=frappe.LinkExistsError)


def get_stock_accounting_adjustment_names(voucher_type, voucher_no, for_update=False):
	lock = "for update" if for_update else ""
	return frappe.db.sql_list(f"""
		select distinct je.name
		from `tabJournal Entry Account` jea
		inner join `tabJournal Entry` je on je.name = jea.parent
		where jea.adjusted_stock_voucher_type = %s and jea.adjusted_stock_voucher = %s and jea.docstatus = 1
		order by je.creation
		{lock}
	""", [voucher_type, voucher_no])
