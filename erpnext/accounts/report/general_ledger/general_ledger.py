# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.desk.query_report import group_report_data
from frappe.utils import cint, cstr, flt, getdate

from erpnext import get_default_company
from erpnext.accounts.doctype.account.account import get_accounts_with_children
from erpnext.accounts.doctype.account_group.account_group import get_accounts_in_account_group
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.accounts.party import set_party_name_in_list
from erpnext.accounts.report.financial_statements import get_cost_centers_with_children
from erpnext.accounts.report.utils import convert_to_presentation_currency, get_currency, validate_date_range
from erpnext.accounts.utils import get_account_currency, get_additional_sales_invoice_no_fields, get_fiscal_year
from erpnext.permissions import check_gl_report_permission, get_report_match_conditions


def execute(filters=None):
	check_gl_report_permission()

	if not filters:
		return [], []

	account_details = {}
	for acc in frappe.db.sql("""select name, is_group from tabAccount""", as_dict=1):
		account_details.setdefault(acc.name, acc)

	validate_filters(filters, account_details)

	validate_party(filters)
	get_customer_linked_suppliers(filters)

	filters = set_account_currency(filters)

	accounting_dimensions = get_accounting_dimensions(as_list=False)
	res = get_result(filters, account_details, accounting_dimensions)

	columns = get_columns(filters, accounting_dimensions)

	return columns, res


def validate_filters(filters, account_details):
	validate_date_range(filters, {"voucher_no": "Voucher No", "against_voucher": "Against Voucher"})
	if not filters.from_date or not filters.to_date:
		# A voucher's entries whatever their dates: its first and last entry's, so that none is an opening
		first_date, last_date = get_selection_dates(filters)
		filters.from_date = filters.from_date or first_date or getdate()
		filters.to_date = filters.to_date or max(filters.from_date, getdate(last_date or filters.from_date))

	if not filters.account_filter:
		filters.account_filter = "Account"

	filters.account_list = []
	if filters.account_filter == "Account":
		if filters.account:
			filters.account_list.append(filters.account)

	elif filters.account_filter == "Account Group":
		if filters.account_group:
			filters.account_list = get_accounts_in_account_group(filters.account_group, cache="local")

	elif filters.account_filter == "Multiple Accounts":
		filters.account_list = frappe.parse_json(filters.accounts) or []

	for account in filters.account_list:
		if not account_details.get(account):
			frappe.throw(_("Account {0} does not exists").format(account))

	filters.account_list = get_accounts_with_children(filters.account_list)

	# if filters.get('project'):
	# 	filters.project = frappe.parse_json(filters.get('project'))
	#
	# if filters.get('cost_center'):
	# 	filters.cost_center = frappe.parse_json(filters.get('cost_center'))

	if filters.get("party"):
		# filters.party = frappe.parse_json(filters.get("party"))
		if isinstance(filters.party, str):
			filters.party = [filters.party]

	filters.additional_sales_invoice_no_fields = get_additional_sales_invoice_no_fields()


def validate_party(filters):
	party_type, party = filters.get("party_type"), filters.get("party")
	filters["party_list"] = []

	if party:
		if not party_type:
			frappe.throw(_("To filter based on Party, select Party Type first"))
		else:
			for d in party:
				filters["party_list"].append((party_type, d))
				if not frappe.db.exists(party_type, d):
					frappe.throw(_("Invalid {0}: {1}").format(party_type, d))


def get_customer_linked_suppliers(filters):
	if not filters.party_list or not filters.merge_linked_parties:
		return

	if filters.get("party_type") == "Customer":
		linked_suppliers = frappe.db.sql("""
			select 'Supplier', linked_supplier
			from `tabCustomer`
			where name in %s and (linked_supplier != '' and linked_supplier is not null)
		""", [filters.party])

		filters.party_list += linked_suppliers

	if filters.get("party_type") == "Supplier":
		linked_customers = frappe.db.sql("""
			select 'Customer', name
			from `tabCustomer`
			where linked_supplier in %s
		""", [filters.party])

		filters.party_list += linked_customers


def set_account_currency(filters):
	company = filters.company or get_default_company()
	if not company:
		frappe.throw(_("Company is mandatory"))

	filters["company_currency"] = frappe.get_cached_value("Company", company, "default_currency")
	if filters.get("account_list") or (filters.get("party_list") and len(filters.party_list) == 1):
		account_currency = None

		if filters.get("account_list"):
			if len(filters.get("account_list")) == 1:
				account_currency = get_account_currency(filters.account_list[0])
			else:
				currency = get_account_currency(filters.account_list[0])
				is_same_account_currency = True
				for account in filters.get("account_list"):
					if get_account_currency(account) != currency:
						is_same_account_currency = False
						break

				if is_same_account_currency:
					account_currency = currency

		elif filters.get("party_type") and filters.get("party") and filters.get("company"):
			gle_currency = frappe.db.get_value(
				"GL Entry", {
					"party_type": filters.party_type, "party": filters.party[0], "company": filters.company,
				},
				"account_currency",
				order_by=None,
			)

			if gle_currency:
				account_currency = gle_currency
			else:
				account_currency = (None if not frappe.get_meta(filters.party_type).has_field("default_currency") else
					frappe.db.get_value(filters.party_type, filters.party[0], "default_currency"))

		filters["account_currency"] = account_currency or filters.company_currency
		if filters.account_currency != filters.company_currency and not filters.presentation_currency:
			filters.presentation_currency = filters.account_currency

	return filters


def get_result(filters, account_details, accounting_dimensions):
	gl_entries = get_gl_entries(filters, accounting_dimensions)

	voucher_nos = set((d.voucher_type, d.voucher_no) for d in gl_entries)
	# Bill nos are shown against payments, also when the bill itself isn't in the report
	against_voucher_nos = set((d.against_voucher_type, d.against_voucher) for d in gl_entries if d.against_voucher)
	supplier_invoice_no_map = get_supplier_invoice_nos(voucher_nos | against_voucher_nos)
	invoice_details = get_invoice_details(filters, voucher_nos)

	if not filters.get("merge_similar_entries"):
		if supplier_invoice_no_map:
			for gle in gl_entries:
				gle["against_bill_no"] = supplier_invoice_no_map.get((gle.get("against_voucher_type"), gle.get("against_voucher")), "")

	if filters.get("merge_similar_entries"):
		gl_entries = merge_similar_entries(filters, gl_entries, supplier_invoice_no_map)

	set_party_name_in_list(gl_entries)
	for gle in gl_entries:
		gle["disable_party_name_formatter"] = 1
		if gle.get("party") or gle.get("party_type"):
			filters["show_party"] = True
		if gle.get("party") and gle.get("party_name") and gle.get("party") != gle.get("party_name"):
			filters["show_party_name"] = True

		if gle.voucher_type == "Sales Invoice":
			for f in filters.additional_sales_invoice_no_fields:
				gle[f] = invoice_details.get((gle.voucher_type, gle.voucher_no), {}).get(f)
				if not gle.get("reference_no") and gle[f]:
					gle["reference_no"] = gle[f]

		invoice_items = invoice_details.get((gle.voucher_type, gle.voucher_no), {}).get("invoice_items")
		if invoice_items:
			gle["invoice_items"] = invoice_items

	group_by = []

	if (
		not (filters.get("group_by") == "Group by Sales Person" and filters.get("sales_person"))
		and not (filters.get("group_by") == "Group by Account Manager" and filters.get("account_manager"))
		and not (filters.get("group_by") == "Group by Party" and len(filters.get("party_list")) == 1)
		and not (filters.get("group_by") == "Group by Account" and len(filters.get("account_list")) == 1)
	):
		group_by.append(None)

	if filters.get("group_by") == "Group by Party":
		group_by.append(("party_type", "party"))
	elif filters.get("group_by") == "Group by Account":
		group_by.append("account")
	elif filters.get("group_by") == "Group by Voucher":
		group_by.append(("voucher_type", "voucher_no"))
	elif filters.get("group_by") == "Group by Sales Person":
		group_by.append("sales_person")
		group_by.append(("party_type", "party"))
	elif filters.get("group_by") == "Group by Account Manager":
		group_by.append("account_manager")
		group_by.append(("party_type", "party"))

	result = group_report_data(gl_entries, group_by,
		calculate_totals=lambda rows, group_field, group_value, grouped_by:
			calculate_opening_closing(filters, rows, group_field, group_value, grouped_by),
		postprocess_group=lambda group_object, grouped_by: postprocess_group(filters, group_object, grouped_by),
	)

	return result


def get_gl_entries(filters, accounting_dimensions):
	currency_map = get_currency(filters)
	filters.ledger_currency = currency_map.get("presentation_currency") or currency_map.get("company_currency")

	# An Account Group without accounts has no entries, rather than all of them
	if filters.account_filter == "Account Group" and filters.account_group and not filters.account_list:
		return []

	if filters.get("include_default_book_entries"):
		filters.company_fb = frappe.get_cached_value("Company", filters.company or get_default_company(), "default_finance_book")

	dimensions_fields = ", " + ", ".join([f"gle.{d.fieldname}" for d in accounting_dimensions]) if accounting_dimensions else ""

	sales_person_join = ""
	sales_person_field = ""
	if filters.get("sales_person") or filters.get("group_by") == "Group by Sales Person":
		sales_person_join = "inner join `tabSales Team` steam on steam.parenttype = gle.voucher_type and steam.parent = gle.voucher_no and gle.party_type = 'Customer'"
		sales_person_field = ", steam.sales_person"

	customer_join = ""
	account_manager_field = ""
	if filters.get("account_manager") or filters.get("group_by") == "Group by Account Manager":
		customer_join = "inner join `tabCustomer` cus on cus.name = gle.party and gle.party_type = 'Customer'"
		account_manager_field = ", cus.account_manager"

	order_by = "gle.posting_date, gle.account, gle.creation"
	if filters.get("voucher_no"):
		order_by = "gle.posting_date, gle.creation"

	conditions = get_conditions(filters, accounting_dimensions)

	gl_entries = frappe.db.sql(f"""
		select
			gle.posting_date, gle.account, gle.party_type, gle.party,
			gle.voucher_type, gle.voucher_no, gle.cost_center, gle.project,
			gle.debit, gle.credit, gle.debit_in_account_currency, gle.credit_in_account_currency,
			gle.remarks, gle.against, gle.is_opening,
			gle.against_voucher_type, gle.against_voucher,
			gle.reference_no, gle.reference_date,
			gle.account_currency, %(ledger_currency)s as currency
			{sales_person_field} {account_manager_field} {dimensions_fields}
		from `tabGL Entry` gle
		{customer_join}
		{sales_person_join}
		where {conditions}
		order by {order_by}
	""", filters, as_dict=1)

	if filters.get("presentation_currency"):
		return convert_to_presentation_currency(gl_entries, currency_map)
	else:
		return gl_entries


def merge_similar_entries(filters, gl_entries, supplier_invoice_details):
	merged_gles = {}

	out = []
	for gle in gl_entries:
		if gle.is_opening == "Yes" or gle.posting_date < getdate(filters.from_date):
			out.append(gle)
		else:
			key = [gle.voucher_type, gle.voucher_no, gle.account, cstr(gle.party_type), cstr(gle.party),
				cstr(gle.remarks), cstr(gle.reference_no), cstr(gle.reference_date)]

			if not filters.merge_dimensions:
				key += [cstr(gle.cost_center), cstr(gle.project)]

			key = tuple(key)
			if key not in merged_gles:
				gle.update({"dr_cr": 0, "against_voucher_set": set(), "against_voucher_list": [], "against_set": set()})
				group = merged_gles[key] = gle
			else:
				group = merged_gles[key]

			group.dr_cr += flt(gle.debit) - flt(gle.credit)

			if gle.against_voucher_type and gle.against_voucher:
				group.against_voucher_set.add((cstr(gle.against_voucher_type), cstr(gle.against_voucher)))
			if gle.against:
				for acc in cstr(gle.against).strip().split(","):
					group.against_set.add(acc.strip())

	for group in merged_gles.values():
		group.debit = group.dr_cr if group.dr_cr > 0 else 0
		group.credit = -group.dr_cr if group.dr_cr < 0 else 0

		for against_voucher_type, against_voucher in group.against_voucher_set:
			bill_no = supplier_invoice_details.get((against_voucher_type, against_voucher))
			if bill_no:
				group.against_voucher_list.append(bill_no)
			else:
				group.against_voucher_list.append(against_voucher)

		group.against_voucher = ", ".join(group.against_voucher_list or [])
		group.against = ", ".join(group.against_set or [])
		out.append(group)

	return out


def get_selection_dates(filters):
	conditions = get_selection_conditions(filters)
	if filters.get("company"):
		conditions.append("gle.company = %(company)s")

	return frappe.db.sql(f"""
		select min(gle.posting_date), max(gle.posting_date)
		from `tabGL Entry` gle
		where {" and ".join(conditions)}
	""", filters)[0]


def get_selection_conditions(filters):
	conditions = []
	if filters.get("voucher_no"):
		voucher_filter_method = filters.get("voucher_filter_method")
		if voucher_filter_method == "Posted Against Voucher":
			conditions.append("gle.against_voucher = %(voucher_no)s")
		elif voucher_filter_method == "Posted By and Against Voucher":
			conditions.append("(gle.voucher_no = %(voucher_no)s or gle.against_voucher = %(voucher_no)s)")
		else:
			conditions.append("gle.voucher_no = %(voucher_no)s")

	if filters.get("against_voucher"):
		conditions.append("gle.against_voucher = %(against_voucher)s")

	return conditions


def get_conditions(filters, accounting_dimensions):
	conditions = []

	if filters.get("company"):
		conditions.append("gle.company = %(company)s")

	if filters.get("account_list"):
		conditions.append("gle.account in %(account_list)s")

	if filters.get("account_filter") == "Account Type" and filters.get("account_type"):
		conditions.append("gle.account in (select name from tabAccount where account_type = %(account_type)s)")

	if filters.get("cost_center"):
		filters.cost_center = get_cost_centers_with_children(filters.cost_center)
		conditions.append("gle.cost_center in %(cost_center)s")

	conditions += get_selection_conditions(filters)

	if filters.get("reference_no"):
		filters["_reference_no"] = "%%{0}%%".format(filters.get("reference_no"))
		conditions.append("gle.reference_no like %(_reference_no)s")

	if filters.get("group_by") == "Group by Party" and not filters.get("party_type"):
		conditions.append("gle.party_type in ('Customer', 'Supplier')")

	if filters.get("party_type") and not filters.get("party_list"):
		conditions.append("gle.party_type = %(party_type)s")

	if filters.get("party_list"):
		conditions.append("(gle.party_type, gle.party) in %(party_list)s")

	if (
		filters.get("account_list")
		or filters.get("party_type")
		or filters.get("account_type") in ("Receivable", "Payable")
		or filters.get("party_list")
		or filters.get("group_by") in ["Group by Account", "Group by Party", "Group by Account Manager"]
	):
		conditions.append("(gle.posting_date <= %(to_date)s or gle.is_opening = 'Yes')")
	else:
		conditions.append("gle.posting_date between %(from_date)s and %(to_date)s")
		if not filters.get("show_opening_entries"):
			conditions.append("gle.is_opening != 'Yes'")

	# Without closing entries, earlier years' P&L isn't zeroed, so P&L accounts are read from the fiscal year start
	if cint(filters.get("exclude_period_closing_entry")):
		filters["pnl_from_date"] = get_fiscal_year(filters.from_date, company=filters.company)[1]
		conditions.append("""gle.voucher_type != 'Period Closing Voucher'
			and (gle.posting_date >= %(pnl_from_date)s or gle.account not in (
				select name from `tabAccount` where report_type = 'Profit and Loss'
			))""")

	if filters.get("project"):
		conditions.append("gle.project = %(project)s")
	elif filters.get("has_project"):
		conditions.append("(gle.project is not null and gle.project != '')")

	if filters.get("sales_person"):
		lft, rgt = frappe.db.get_value("Sales Person", filters.get("sales_person"), ["lft", "rgt"])
		conditions.append("steam.sales_person in (select name from `tabSales Person` where lft >= {0} and rgt <= {1})"
			.format(lft, rgt))
	elif filters.get("group_by") == "Group by Sales Person":
		conditions.append("steam.sales_person != '' and steam.sales_person is not null")

	if filters.get("account_manager"):
		lft, rgt = frappe.db.get_value("Sales Person", filters.get("account_manager"), ["lft", "rgt"])
		conditions.append("""cus.account_manager in (
			select name from `tabSales Person` where lft >= {0} and rgt <= {1}
		)""".format(lft, rgt))
	elif filters.get("group_by") == "Group by Account Manager":
		conditions.append("""cus.account_manager is not null and cus.account_manager != ''""")

	if filters.get("finance_book"):
		if filters.get("include_default_book_entries"):
			conditions.append("gle.finance_book in (%(finance_book)s, %(company_fb)s)")
		else:
			conditions.append("gle.finance_book in (%(finance_book)s)")

	if match_conditions := get_report_match_conditions("GL Entry", alias="gle"):
		conditions.append(match_conditions)

	if accounting_dimensions:
		for dimension in accounting_dimensions:
			if filters.get(dimension.fieldname):
				conditions.append("gle.{0} in (%({0})s)".format(dimension.fieldname))

	hooks = frappe.get_hooks("set_gl_conditions")
	for method in hooks:
		frappe.get_attr(method)(filters, conditions, alias="gle")

	return "{}".format(" and ".join(conditions)) if conditions else ""


def calculate_opening_closing(filters, gl_entries, group_field, group_value, grouped_by):
	totals = get_totals_dict()

	def update_totals_for(key, gle):
		totals[key].debit += flt(gle.debit)
		totals[key].credit += flt(gle.credit)

		totals[key].debit_in_account_currency += flt(gle.debit_in_account_currency)
		totals[key].credit_in_account_currency += flt(gle.credit_in_account_currency)

	from_date, to_date = getdate(filters.from_date), getdate(filters.to_date)
	for gle in gl_entries:
		if gle.posting_date < from_date or (cstr(gle.is_opening) == "Yes" and not filters.get("show_opening_entries")):
			update_totals_for("opening", gle)
			update_totals_for("closing", gle)

			# Mark to remove if outside date range for postprocess
			gle.to_remove = True

		elif gle.posting_date <= to_date:
			update_totals_for("total", gle)
			update_totals_for("closing", gle)

	return totals


def postprocess_group(filters, group_object, grouped_by):
	no_total_row_general_ledger = frappe.get_cached_value("Accounts Settings", None, "no_total_row_general_ledger")
	no_opening_total_general_ledger = frappe.get_cached_value("Accounts Settings", None, "no_opening_total_general_ledger")

	if group_object.rows:
		# Set Party Details in Total Row if grouped by Party
		if "party" in grouped_by:
			if group_object.rows[0].party_type == "Customer" and not group_object.account_manager:
				customer = frappe.get_cached_doc("Customer", grouped_by["party"])
				group_object.account_manager = customer.account_manager

			for k in ["opening", "closing"]:
				group_object.totals[k].party_type = group_object.rows[0].party_type
				group_object.totals[k].party = grouped_by["party"]
				group_object.totals[k].party_name = group_object.rows[0].get("party_name")

			group_object.party_name = group_object.rows[0].get("party_name")

		# Set Sales Person Total Row Details if grouped by Sales Person
		if "sales_person" in grouped_by:
			for k in ["opening", "closing"]:
				group_object.totals[k].sales_person = group_object.sales_person
		if "account_manager" in grouped_by:
			for k in ["opening", "closing"]:
				group_object.totals[k].account_manager = group_object.account_manager

		# Filter out rows outside date range
		group_object.rows = list(filter(lambda d: not d.get("to_remove"), group_object.rows))
		no_transactions_within_date = True if len(group_object.rows) == 0 else False

		# Add Opening Row
		if "voucher_no" not in grouped_by and "sales_person" not in grouped_by:
			group_object.rows.insert(0, group_object.totals.opening)

		# Add Total Row
		if not no_total_row_general_ledger:
			group_object.rows.append(group_object.totals.total)

		# Add Closing Row
		if "voucher_no" not in grouped_by and "sales_person" not in grouped_by:
			group_object.rows.append(group_object.totals.closing)

		balance, _balance_in_account_currency = 0, 0

		# Set Running Balances
		precision = frappe.get_precision("GL Entry", "debit") + 1

		for d in group_object.rows:
			if not d.posting_date:
				balance = 0

			balance = get_balance(d, balance, "debit", "credit")
			d["balance"] = flt(balance, precision)

			d["account_currency"] = filters.account_currency
			d["currency"] = filters.presentation_currency or filters.company_currency

		# Adjust opening row
		if no_opening_total_general_ledger:
			group_object.totals.opening.debit = 0
			group_object.totals.opening.credit = 0

		# Adjust totals row
		if no_total_row_general_ledger:
			group_object.totals.closing.debit = group_object.totals.total.debit
			group_object.totals.closing.credit = group_object.totals.total.credit

		# Remove party group with 0 opening and 0 closing balance without transactions
		if "party" in grouped_by\
				and not group_object.totals.opening.balance\
				and not group_object.totals.closing.balance\
				and no_transactions_within_date:
			group_object.rows = None

	# Do not show totals as they have already been added as rows
	del group_object["totals"]


def get_balance(row, balance, debit_field, credit_field):
	balance += (row.get(debit_field, 0) - row.get(credit_field, 0))
	return balance


def get_totals_dict():
	def _get_debit_credit_dict(label):
		return frappe._dict(
			account="'{0}'".format(label),
			debit=0.0,
			credit=0.0,
			debit_in_account_currency=0.0,
			credit_in_account_currency=0.0,
			_isGroupTotal=True,
			_bold=True,
		)
	return frappe._dict(
		opening=_get_debit_credit_dict(_("Opening")),
		total=_get_debit_credit_dict(_("Total")),
		closing=_get_debit_credit_dict(_("Closing")),
		_isGroupTotal=True,
	)


def get_supplier_invoice_nos(voucher_nos):
	inv_details = {}
	for doctype in ["Purchase Invoice", "Landed Cost Voucher", "Journal Entry"]:
		names = [voucher_no for voucher_type, voucher_no in voucher_nos if voucher_type == doctype]
		if not names:
			continue

		data = frappe.db.sql(f"""
			select name, bill_no
			from `tab{doctype}`
			where name in %s and bill_no is not null and bill_no != ''
		""", [names], as_dict=1)

		for d in data:
			inv_details[doctype, d.name] = d.bill_no

	return inv_details


def get_invoice_details(filters, voucher_nos):
	inv_details = {}

	additional_sinv_fields_str = ", ".join(filters.additional_sales_invoice_no_fields)
	additional_sinv_fields_str = f", {additional_sinv_fields_str}" if additional_sinv_fields_str else ""

	sales_invoices = [voucher_no for voucher_type, voucher_no in voucher_nos if voucher_type == "Sales Invoice"]

	if additional_sinv_fields_str and sales_invoices:
		sinv_data = frappe.db.sql(f"""
			select name {additional_sinv_fields_str}
			from `tabSales Invoice`
			where name in %s
		""", [sales_invoices], as_dict=1)

		for d in sinv_data:
			obj = inv_details.setdefault(("Sales Invoice", d.name), frappe._dict({"name": d.name}))
			obj.update(d)

	if filters.get("show_items"):
		purchase_invoices = [voucher_no for voucher_type, voucher_no in voucher_nos if voucher_type == "Purchase Invoice"]

		sources = {
			"Sales Invoice": sales_invoices,
			"Purchase Invoice": purchase_invoices,
		}

		for doctype, names in sources.items():
			if not names:
				continue

			items_data = frappe.db.sql(f"""
				select
					i.parent,
					i.item_code,
					i.item_name,
					sum(i.qty) as qty,
					i.uom,
					sum(i.net_amount) / sum(i.qty) as net_rate,
					sum(i.net_amount) as net_amount
				from `tab{doctype} Item` i
				where parent in %s
				group by i.parent, i.item_code, i.item_name, i.uom
				order by idx
			""", [names], as_dict=1)

			for d in items_data:
				obj = inv_details.setdefault((doctype, d.parent), frappe._dict({"name": d.name}))
				obj.setdefault("invoice_items", []).append(d)

	return inv_details


def get_columns(filters, accounting_dimensions):
	columns = [
		{
			"label": _("Posting Date"),
			"fieldname": "posting_date",
			"fieldtype": "Date",
			"width": 80,
		},
		{
			"label": _("Voucher Type"),
			"fieldname": "voucher_type",
			"width": 120,
		},
		{
			"label": _("Voucher No"),
			"fieldname": "voucher_no",
			"fieldtype": "Dynamic Link",
			"options": "voucher_type",
			"width": 150,
		},
		{
			"label": _("Ref No"),
			"fieldname": "reference_no",
			"width": 70,
		},
		{
			"label": _("Account"),
			"fieldname": "account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 150,
			"hide_if_filtered": 1,
		},
	]

	if filters.get("group_by") == "Group by Sales Person":
		columns.append({
			"label": _("Sales Person"),
			"fieldname": "sales_person",
			"width": 120,
			"fieldtype": "Link",
			"options": "Sales Person",
		})
	if filters.get("group_by") == "Group by Account Manager":
		columns.append({
			"label": _("Account Manager"),
			"fieldname": "account_manager",
			"width": 120,
			"fieldtype": "Link",
			"options": "Sales Person",
		})

	if filters.get("show_party"):
		columns += [
			{
				"label": _("Party Type"),
				"fieldname": "party_type",
				"width": 70,
				"hide_if_filtered": 1,
			},
			{
				"label": _("Party"),
				"fieldname": "party",
				"width": 80 if filters.get("show_party_name") else 150,
				"fieldtype": "Dynamic Link",
				"options": "party_type",
				"hide_if_filtered": 1,
			},
		]

	if filters.get("show_party_name"):
		columns.append({
			"label": _("Party Name"),
			"fieldname": "party_name",
			"width": 150,
			"fieldtype": "Data",
		})

	columns += [
		{
			"label": _("Debit ({0})".format(filters.ledger_currency)),
			"fieldname": "debit",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 100,
		},
		{
			"label": _("Credit ({0})".format(filters.ledger_currency)),
			"fieldname": "credit",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 100,
		},
		{
			"label": _("Balance ({0})".format(filters.ledger_currency)),
			"fieldname": "balance",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"label": _("Remarks"),
			"fieldname": "remarks",
			"width": 200,
		},
		{
			"label": _("Against Account"),
			"fieldname": "against",
			"width": 120,
		},
		{
			"label": _("Against Voucher Type"),
			"fieldname": "against_voucher_type",
			"width": 120,
			"hide_if_merge_similar": 1,
		},
		{
			"label": _("Against Voucher"),
			"fieldname": "against_voucher",
			"fieldtype": "Dynamic Link",
			"options": "against_voucher_type",
			"width": 150,
		},
		{
			"label": _("Cost Center"),
			"options": "Cost Center",
			"fieldname": "cost_center",
			"width": 100,
			"hide_if_filtered": 1,
		},
		{
			"label": _("Project"),
			"options": "Project",
			"fieldname": "project",
			"width": 100,
			"hide_if_filtered": 1,
		},
	]

	if accounting_dimensions:
		for dimension in accounting_dimensions:
			columns.append({
				"label": _(dimension.label),
				"fieldname": dimension.fieldname,
				"fieldtype": "Link",
				"options": dimension.document_type,
			})

	columns += [
		{
			"label": _("Ref Date"),
			"fieldname": "reference_date",
			"fieldtype": "Date",
			"width": 90,
		},
		{
			"label": _("Against Bill No"),
			"fieldname": "against_bill_no",
			"fieldtype": "Data",
			"width": 100,
			"hide_if_merge_similar": 1,
		},
	]

	if filters.get("merge_similar_entries"):
		columns = [col for col in columns if not col.get("hide_if_merge_similar")]

	return columns
