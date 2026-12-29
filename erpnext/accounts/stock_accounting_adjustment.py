"""When a voucher's stock accounting should change but its own GL Entries can't, as its period is closed or frozen, a
Journal Entry posts the difference on an open date:

	difference = the voucher's expected GL Entries - its own GL Entries - its adjustments so far
"""

from collections import Counter

import frappe
from frappe import _
from frappe.model.delete_doc import get_dynamic_linked_docs, get_linked_docs, raise_link_exists_exception
from frappe.utils import create_batch, cstr, flt, get_link_to_form

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_all_dimension_fields
from erpnext.accounts.doctype.accounting_period.accounting_period import get_closed_accounting_period
from erpnext.accounts.doctype.gl_entry.gl_entry import (
	is_frozen_for_user,
	is_in_frozen_period,
	remove_dimensions_not_allowed_for_bs_account,
)
from erpnext.accounts.general_ledger import process_gl_map, round_off_debit_credit
from erpnext.accounts.utils import get_account_currency
from erpnext.stock import get_warehouse_account_map

ADJUSTMENT_ENTRY_TYPE = "Stock Accounting Adjustment"

ADJUSTABLE_STOCK_VOUCHER_TYPES = [
	"Purchase Receipt",
	"Purchase Invoice",
	"Stock Entry",
	"Stock Reconciliation",
	"Packing Slip",
	"Delivery Note",
	"Sales Invoice",
]


def is_stock_accounting_adjustment_allowed():
	role = get_stock_accounting_adjustment_role()
	return bool(role) and role in frappe.get_roles()


def get_stock_accounting_adjustment_role():
	return frappe.db.get_single_value("Accounts Settings", "stock_accounting_adjustment_role", cache=True)


def can_post_stock_accounting_adjustment(company, adjustment_args):
	if get_closed_accounting_period(company, adjustment_args.posting_date, "Journal Entry"):
		return False
	return not is_frozen_for_stock_accounting(adjustment_args.posting_date, adjustment_args)


def is_frozen_for_stock_accounting(posting_date, adjustment_args):
	# a user who posts a Journal Entry doesn't expect changes in a frozen period, even with the role for it
	if adjustment_args and adjustment_args.is_manual and adjustment_args.posting_date:
		return is_in_frozen_period(posting_date)
	return is_frozen_for_user(posting_date)


def get_gl_entries_for_stock_repost(doc, gl_entries=None, adjustments=None):
	"""Without what its adjustments already posted"""
	if gl_entries is None:
		gl_entries = doc.get_gl_entries() or []
	if not doc.is_stock_accounting_adjustable():
		return gl_entries

	if adjustments is None:
		voucher = (doc.doctype, doc.name)
		for_update = doc.can_adjust_stock_accounting_automatically() and is_stock_accounting_adjustment_in_use()
		adjustments = get_stock_accounting_adjustment_rows([voucher], for_update=for_update).get(voucher, [])

	gl_entries = list(gl_entries)
	# to merge with them
	remarks = {d.account: d.remarks for d in gl_entries}
	for d in adjustments:
		dimensions = {fieldname: d.get(fieldname) for fieldname in get_all_dimension_fields()}
		gl_entries.append(doc.get_gl_dict({
			"account": d.account,
			"against": d.against,
			"debit": flt(d.credit),
			"credit": flt(d.debit),
			"remarks": remarks.get(d.account) or doc.get("remarks"),
			**dimensions,
		}, d.account_currency))

	return gl_entries


def is_stock_accounting_adjustment_in_use():
	"""Skips locks that make other Journal Entries wait"""
	if get_stock_accounting_adjustment_role():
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
	vouchers = set(vouchers)
	dimensions = ", ".join(f"jea.{d}" for d in get_all_dimension_fields())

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
	if doc.doctype == "Sales Invoice":
		stock_accounts = get_stock_accounting_accounts(doc)
		expected_gle = [d for d in expected_gle if d.account in stock_accounts]
		existing_gle = [d for d in existing_gle if d.account in stock_accounts]
		adjustments = [d for d in adjustments if d.account in stock_accounts]
	else:
		expected_gle = get_rounded_gl_entries(expected_gle)
		if doc.doctype == "Purchase Invoice":
			# deferred entries, posted later under its number
			existing_gle = [d for d in existing_gle if not d.voucher_detail_no]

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


def get_stock_accounting_accounts(invoice):
	"""Deferred entries are posted later under the invoice's number"""
	accounts = set()
	for d in invoice.items:
		if d.get("unbilled_stock_account"):
			accounts.update([d.expense_account, d.unbilled_stock_account])

	if invoice.update_stock:
		accounts.update(d.account for d in get_warehouse_account_map(invoice.company).values() if d.account)
		accounts.update(d.expense_account for d in invoice.items if d.expense_account)

	return accounts


def get_rounded_gl_entries(gl_entries):
	gl_entries = process_gl_map([frappe._dict(d) for d in gl_entries])
	if gl_entries:
		round_off_debit_credit(gl_entries)
	return gl_entries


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
	landed_cost_centers = get_landed_cost_centers(doc)
	item_dimensions = set()
	for d in doc.get("items"):
		gle = frappe._dict({fieldname: d.get(fieldname) or doc.get(fieldname) for fieldname in get_all_dimension_fields()})
		for cost_center in [gle.cost_center, *landed_cost_centers]:
			gle.update({"account": account, "cost_center": cost_center})
			item_dimensions.add(get_dimensions(gle))

	return item_dimensions


def get_landed_cost_centers(doc):
	"""Includes cancelled vouchers, whose entries can still be there"""
	if doc.doctype not in ("Purchase Receipt", "Purchase Invoice"):
		return []

	return frappe.db.sql_list(f"""
		select distinct coalesce(nullif(tax.cost_center, ''), lcv.cost_center)
		from `tabLanded Cost Item` item
		inner join `tabLanded Cost Voucher` lcv on lcv.name = item.parent
		inner join `tabLanded Cost Taxes and Charges` tax on tax.parent = lcv.name
		where item.{frappe.scrub(doc.doctype)} = %s and lcv.docstatus in (1, 2)
	""", [doc.name])


def get_dimensions(gle):
	remove_dimensions_not_allowed_for_bs_account(gle)
	return tuple(cstr(gle.get(fieldname)) for fieldname in get_all_dimension_fields())


def post_stock_accounting_adjustments(vouchers, adjustment_args):
	adjustments = get_stock_accounting_adjustment_rows([(d.doc.doctype, d.doc.name) for d in vouchers], for_update=True)

	vouchers_with_difference = []
	for d in vouchers:
		d.rows = get_stock_accounting_difference_rows(d.doc, d.expected_gle, d.existing_gle,
			adjustments.get((d.doc.doctype, d.doc.name), []))
		if d.rows and is_stock_accounting_balance_changed(d.rows):
			vouchers_with_difference.append(d)

	if adjustment_args.one_journal_entry:
		vouchers_by_company = {}
		for d in vouchers_with_difference:
			vouchers_by_company.setdefault(d.doc.company, []).append(d)
		vouchers_by_journal_entry = list(vouchers_by_company.values())
	else:
		vouchers_by_journal_entry = [[d] for d in vouchers_with_difference]

	journal_entries = []
	adjusted_vouchers = []
	for vouchers_to_post in vouchers_by_journal_entry:
		journal_entry = make_adjustment(vouchers_to_post, adjustment_args)
		journal_entries.append(journal_entry)
		adjusted_vouchers += [(journal_entry, d.doc) for d in vouchers_to_post]

	if journal_entries:
		add_comment_on_adjustment_source(adjusted_vouchers, adjustment_args)
		frappe.msgprint(_("Stock accounting differences of vouchers posted by {0} Journal Entries: {1}").format(
			len(journal_entries),
			", ".join(frappe.get_desk_link("Journal Entry", d) for d in journal_entries),
		), title=_("Stock Accounting Adjustment"))

	return [(doc.doctype, doc.name) for _journal_entry, doc in adjusted_vouchers]


def add_comment_on_adjustment_source(adjusted_vouchers, adjustment_args):
	if not adjustment_args.source:
		return

	if adjustment_args.is_cancelled:
		comment = _("Stock accounting adjustments posted on cancellation:")
	else:
		comment = _("Stock accounting adjustments posted:")

	if adjustment_args.one_journal_entry:
		# they can be hundreds, and are listed in the Journal Entry
		no_of_vouchers = Counter(journal_entry for journal_entry, _doc in adjusted_vouchers)
		rows = [_("Journal Entry {0} for {1} vouchers").format(get_link_to_form("Journal Entry", journal_entry), count)
			for journal_entry, count in no_of_vouchers.items()]
	else:
		rows = [_("Journal Entry {0} for {1} {2}").format(
			get_link_to_form("Journal Entry", journal_entry),
			_(doc.doctype),
			get_link_to_form(doc.doctype, doc.name),
		) for journal_entry, doc in adjusted_vouchers]
	links = "".join(f"<li>{row}</li>" for row in rows)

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


def make_adjustment(vouchers, adjustment_args):
	docs = [d.doc for d in vouchers]
	rows = [row for d in vouchers for row in d.rows]
	if len(docs) == 1:
		remark = _("Stock accounting adjustment of {0} {1}").format(_(docs[0].doctype), docs[0].name)
	else:
		remark = _("Stock accounting adjustment of {0} vouchers").format(len(docs))

	journal_entry = frappe.new_doc("Journal Entry")
	journal_entry.update({
		"voucher_type": ADJUSTMENT_ENTRY_TYPE,
		"posting_date": adjustment_args.posting_date,
		"company": docs[0].company,
		"stock_adjustment_source_type": adjustment_args.source_type,
		"stock_adjustment_source": adjustment_args.source,
		"is_system_generated": 1,
		"user_remark": remark,
	})

	# some may be mandatory or part of the number series
	for fieldname in dict.fromkeys(["branch", *get_all_dimension_fields()]):
		field = journal_entry.meta.get_field(fieldname)
		if not field:
			continue

		values = {doc.get(fieldname) for doc in docs}
		value = values.pop() if len(values) == 1 else None
		entered_value = (adjustment_args.header_dimensions or {}).get(fieldname)
		if entered_value and (not value or (adjustment_args.is_manual and adjustment_args.one_journal_entry)):
			value = entered_value
		if not value and fieldname == "cost_center":
			value = next((row.cost_center for row in rows if row.cost_center), None)
		if not value and field.reqd and adjustment_args.is_manual:
			frappe.throw(_("Please enter {0} for the Journal Entry").format(frappe.bold(_(field.label))), frappe.MandatoryError)

		# frappe fills in the user's default for None
		journal_entry.set(fieldname, value or "")

	for voucher in vouchers:
		for d in voucher.rows:
			amount = d.pop("amount")
			journal_entry.append("accounts", {
				**d,
				"debit_in_account_currency": amount if amount > 0 else 0,
				"credit_in_account_currency": -amount if amount < 0 else 0,
				"adjusted_stock_voucher_type": voucher.doc.doctype,
				"adjusted_stock_voucher": voucher.doc.name,
				# shown as the reference of the GL Entry
				"cheque_no": voucher.doc.name,
				"cheque_date": voucher.doc.posting_date,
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


def ignore_links_of_own_stock_accounting_adjustments(doc):
	"""The adjustments of a cancelled transaction stay, but other Journal Entries linked to it still prevent cancelling"""
	own_adjustments = frappe.get_all("Journal Entry", filters={
		"stock_adjustment_source_type": doc.doctype,
		"stock_adjustment_source": doc.name,
		"docstatus": 1,
	}, pluck="name")
	if not own_adjustments:
		return

	for link in [*get_linked_docs(doc, "Cancel"), *get_dynamic_linked_docs(doc, "Cancel")]:
		if link["reference_doctype"] == "Journal Entry" and link["reference_docname"] not in own_adjustments:
			raise_link_exists_exception(doc, link["reference_doctype"], link["reference_docname"], link.get("at_position", ""))

	doc.ignore_linked_doctypes = ["Journal Entry"]


def validate_no_stock_accounting_adjustments(doc):
	if not doc.is_stock_accounting_adjustable() or not is_stock_accounting_adjustment_in_use():
		return

	# the others already waited for their stock ledger entries
	if doc.can_adjust_stock_accounting_automatically():
		wait_for_other_stock_accounting_adjustments()

	# the lock finds one just posted, unlike frappe's own check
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
