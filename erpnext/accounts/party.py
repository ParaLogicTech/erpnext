# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import datetime

import frappe
from crm.crm.utils import get_primary_address, get_primary_contact, get_shipping_address
from frappe import _, scrub
from frappe.core.doctype.user_permission.user_permission import get_permitted_documents
from frappe.model.utils import get_fetch_values
from frappe.utils import add_years, cint, cstr, flt, get_timestamp, getdate, nowdate

import erpnext
from erpnext import get_company_currency
from erpnext.accounts.doctype.payment_terms_template.payment_terms_template import get_due_date_from_template
from erpnext.accounts.utils import get_fiscal_year
from erpnext.exceptions import PartyDisabled, PartyFrozen
from erpnext.overrides.sales_person.sales_person_hooks import get_sales_person_commission_details


class DuplicatePartyAccountError(frappe.ValidationError):
	pass


@frappe.whitelist()
def get_party_details_for_form(party_type: str | None = "Customer", party: str | None = None, **kwargs):
	if not party_type or not party:
		return {}

	check_party_details_permission(party_type, party, kwargs.get("bill_to"))
	remove_unlinked_address_and_contact(party_type, party, kwargs)

	return get_party_details(
		party_type=party_type,
		party=party,
		**kwargs,
	)


def check_party_details_permission(party_type, party, bill_to=None):
	# The details include the bill-to party's balances and tax IDs. Not checked: the project, whose details forms get
	# through get_project_details_for_form for projects their users may not open.
	frappe.has_permission(party_type, "read", party, throw=True)

	if bill_to and bill_to != party:
		frappe.has_permission(party_type, "read", bill_to, throw=True)


def remove_unlinked_address_and_contact(party_type, party, args):
	# An address or contact of someone else would be returned with the details, so it's left out and the party's
	# default is used instead. The company's own addresses aren't the party's and are kept.
	parties = [party, args.get("bill_to")] if args.get("bill_to") else [party]
	fieldnames = ["party_address", "contact_person"]
	if party_type in ("Customer", "Lead"):
		fieldnames.append("shipping_address")

	for fieldname in fieldnames:
		name = args.get(fieldname)
		doctype = "Contact" if fieldname == "contact_person" else "Address"
		if name and not frappe.db.exists("Dynamic Link", {
			"parenttype": doctype, "parent": name, "link_doctype": party_type, "link_name": ["in", parties],
		}):
			args.pop(fieldname)


def get_party_details(
	party_type="Customer",
	party=None,
	bill_to=None,
	letter_of_credit=None,
	doctype=None,
	company=None,
	branch=None,
	posting_date=None,
	delivery_date=None,
	bill_date=None,
	party_address=None,
	shipping_address=None,
	company_address=None,
	contact_person=None,
	transaction_type=None,
	project=None,
	currency=None,
	price_list=None,
	payment_terms_template=None,
	account=None,
	cost_center=None,
	has_stin=None,
	set_warehouse=None,
	pos_profile=None,
	**kwargs,
):
	party_details = frappe._dict({
		scrub(party_type): party,
	})

	# Determine party
	billing_party_type = party_type
	billing_party = bill_to or party
	if letter_of_credit:
		billing_party_type = "Letter of Credit"
		billing_party = letter_of_credit

	party_doc = frappe.get_cached_doc(party_type, party)
	billing_party_doc = frappe.get_cached_doc(billing_party_type, billing_party) if billing_party_type == party_type else party_doc

	set_basic_values(party_details, party_doc, billing_party_doc)

	currency = currency or get_party_default_currency(party_type, party, company)
	party_details["currency"] = currency

	account, cost_center = set_party_account_and_cost_center(
		party_details,
		party_type,
		billing_party_type,
		billing_party,
		company,
		transaction_type=transaction_type,
		currency=currency,
		account=account,
		cost_center=cost_center,
	)

	party_address, shipping_address = set_address_details(
		party_details,
		party_doc,
		doctype,
		company,
		branch,
		party_address,
		shipping_address,
		company_address,
		bill_to,
		set_warehouse,
	)

	set_contact_details(
		party_details,
		billing_party_doc,
		billing_party_type,
		contact_person,
		project=project,
	)

	set_price_list(
		party_details,
		party_doc,
		price_list,
		pos_profile=pos_profile,
		currency=currency,
	)

	party_details["tax_category"] = get_address_tax_category(
		billing_party_doc.get("tax_category"),
		party_address,
		shipping_address if party_type != "Supplier" else party_address,
	)

	party_details["taxes_and_charges"] = set_taxes(
		company=company,
		party=billing_party_doc.name,
		party_type=party_type,
		posting_date=posting_date,
		customer_group=billing_party_doc.get("customer_group"),
		supplier_group=billing_party_doc.get("supplier_group"),
		tax_category=billing_party_doc.get("tax_category"),
		tax_id=party_details.get("tax_id"),
		tax_cnic=party_details.get("tax_cnic"),
		tax_strn=party_details.get("tax_strn"),
		has_stin=has_stin,
		transaction_type=transaction_type,
		cost_center=cost_center,
		billing_address=party_address,
		shipping_address=shipping_address,
		doctype=doctype,
	)

	if not payment_terms_template:
		payment_terms_template = get_payment_terms_template(party_type, billing_party_doc.name, company)
		party_details["payment_terms_template"] = payment_terms_template

	party_details["due_date"] = get_due_date(
		posting_date,
		bill_date=bill_date,
		delivery_date=delivery_date,
		party_type=party_type,
		party=billing_party_doc.name,
		payment_terms_template=payment_terms_template,
		company=company,
	)

	set_sales_team(party_details, party_doc, project=project)

	if doctype == "Sales Order":
		set_credit_balance(party_details, billing_party_doc, doctype, company)

	if doctype == "Sales Invoice":
		set_previous_outstanding_balance(party_details, billing_party_doc, posting_date, account, company, doctype)
		set_goodwill_invoicing_details(party_details, billing_party_doc, company)

	# supplier tax withholding category
	if party_type == "Supplier" and party_doc:
		party_details["supplier_tds"] = party_doc.get("tax_withholding_category")

	frappe.utils.call_hook_method(
		"get_party_details",
		party_details=party_details,
		party_doc=party_doc,
		billing_party_doc=billing_party_doc,
		**kwargs,
	)

	return party_details


def set_basic_values(party_details, party_doc, billing_party_doc):
	if party_doc.doctype == "Customer":
		party_details.customer_name = party_doc.get("customer_name")
		party_details.territory = party_doc.get("territory")
		party_details.default_sales_partner = party_doc.get("default_sales_partner")
		party_details.default_commission_rate = party_doc.get("default_commission_rate")

	elif party_doc.doctype == "Supplier":
		party_details.supplier_name = party_doc.get("supplier_name")
		party_details.supplier_group = party_doc.get("supplier_group")

	elif party_doc.doctype == "Lead":
		party_details.customer_name = party_doc.get("company_name") or party_doc.get("lead_name")
		party_details.territory = party_doc.get("territory")

	if billing_party_doc.doctype == "Customer":
		party_details.bill_to_name = billing_party_doc.get("customer_name")
		party_details.customer_group = billing_party_doc.get("customer_group")

	party_details.tax_id = billing_party_doc.get("tax_id")
	party_details.tax_cnic = billing_party_doc.get("tax_cnic")
	party_details.tax_strn = billing_party_doc.get("tax_strn")
	party_details.tax_status = billing_party_doc.get("tax_status")
	party_details.account_manager = billing_party_doc.get("account_manager")
	party_details.language = party_doc.get("language")


def set_party_account_and_cost_center(
	party_details,
	party_type,
	billing_party_type,
	billing_party,
	company,
	transaction_type=None,
	currency=None,
	account=None,
	cost_center=None,
):
	if billing_party:
		if not account:
			account = get_party_account(
				billing_party_type,
				billing_party,
				company,
				transaction_type=transaction_type,
				currency=currency,
			)

		if not cost_center:
			cost_center = get_party_cost_center(
				billing_party_type,
				billing_party,
				company,
				transaction_type=transaction_type,
			)

		account_fieldname = "debit_to" if party_type in ("Customer", "Lead") else "credit_to"
		party_details[account_fieldname] = account

		if account:
			party_details["party_account_currency"] = frappe.get_cached_value("Account", account, "account_currency")
		else:
			party_details["party_account_currency"] = erpnext.get_company_currency(company)

		if cost_center:
			party_details["cost_center"] = cost_center

	return account, cost_center


def set_address_details(
	party_details,
	party_doc,
	doctype,
	company,
	branch=None,
	party_address=None,
	shipping_address=None,
	company_address=None,
	bill_to=None,
	set_warehouse=None,
):
	lead = party_doc.name if party_doc.doctype == "Lead" else None

	# Billing Address
	billing_address_field = "customer_address" if party_doc.doctype == "Lead" else scrub(party_doc.doctype) + "_address"
	party_details[billing_address_field] = party_address or get_primary_address(party_doc.doctype, bill_to or party_doc.name)
	party_details.address_display = render_address(party_details[billing_address_field], lead=lead)
	if doctype:
		party_details.update(get_fetch_values(doctype, billing_address_field, party_details[billing_address_field]))

	# Company Address
	is_delivery_document = doctype == "Delivery Note"
	party_details["company_address"] = erpnext.get_company_address(
		company_address=company_address,
		company=company,
		branch=branch,
		warehouse=set_warehouse,
		is_shipping_address=is_delivery_document,
	)
	party_details["company_address_display"] = render_address(party_details["company_address"])

	if doctype and frappe.get_meta(doctype).has_field("company_address"):
		party_details.update(get_fetch_values(doctype, "company_address", party_details.company_address))

	# Shipping Address for Sales
	if party_doc.doctype in ("Customer", "Lead"):
		party_details.shipping_address_name = shipping_address or get_shipping_address(party_doc.doctype, party_doc.name)
		party_details.shipping_address = render_address(party_details["shipping_address_name"])
		if doctype:
			party_details.update(get_fetch_values(doctype, "shipping_address_name", party_details.shipping_address_name))

	# Shipping Address for Purchase
	if doctype and doctype in ["Purchase Invoice", "Purchase Order", "Purchase Receipt"]:
		company_shipping_address = erpnext.get_company_address(
			company_address=shipping_address,
			company=company,
			branch=branch,
			warehouse=set_warehouse,
			is_shipping_address=True,
		)

		party_details["shipping_address"] = shipping_address or company_shipping_address or party_details.get("company_address")
		party_details.shipping_address_display = render_address(party_details["shipping_address"])
		party_details.update(get_fetch_values(doctype, "shipping_address", party_details.shipping_address))

	# Regional Address Details
	get_regional_address_details(party_details, doctype, company)

	return party_details.get(billing_address_field), party_details.shipping_address_name


@erpnext.allow_regional
def get_regional_address_details(party_details, doctype, company):
	pass


def set_contact_details(party_details, party_doc, party_type, contact_person=None, project=None):
	if contact_person:
		party_details.contact_person = contact_person

	project_details = None
	if project and party_type == "Customer":
		project_details = frappe.db.get_value("Project", project, [
			"customer", "bill_to",
			"contact_person", "billing_contact_person",
			"contact_mobile", "contact_phone", "contact_email",
		], as_dict=1)

	if not party_details.contact_person and project_details:
		if party_doc.name == project_details.customer:
			party_details.contact_person = project_details.contact_person
		elif party_doc.name == project_details.bill_to:
			party_details.contact_person = project_details.billing_contact_person

	if not party_details.contact_person:
		party_details.contact_person = get_primary_contact(party_type, party_doc.name)

	lead = None
	if party_type == "Lead":
		lead = party_doc

	party_details.update(_get_contact_details(party_details.contact_person, project=project_details, lead=lead))

	return party_details.contact_person


def get_primary_contact_hook(doctype, name):
	if doctype == "Customer":
		primary = frappe.get_cached_value("Customer", name, "customer_primary_contact")
		return primary

	return None


def get_primary_address_hook(doctype, name):
	if doctype == "Customer":
		primary = frappe.get_cached_value("Customer", name, "customer_primary_address")
		return primary

	return None


@frappe.whitelist()
def get_contact_details(
	contact: str | None = None,
	project: str | None = None,
	lead: str | None = None,
	get_contact_no_list: bool = False,
	link_doctype: str | None = None,
	link_name: str | None = None,
	prefix: str | None = None,
):
	return _get_contact_details(
		contact,
		project=project,
		lead=lead,
		get_contact_no_list=get_contact_no_list,
		link_doctype=link_doctype,
		link_name=link_name,
		prefix=prefix,
		check_permissions=True,
	)


def _get_contact_details(
	contact=None,
	project=None,
	lead=None,
	get_contact_no_list=False,
	link_doctype=None,
	link_name=None,
	prefix=None,
	check_permissions=False,
):
	from crm.crm.utils import _get_contact_details

	out = _get_contact_details(
		contact,
		lead=lead,
		get_contact_no_list=get_contact_no_list,
		link_doctype=link_doctype,
		link_name=link_name,
		check_permissions=check_permissions,
	)
	out = out or frappe._dict()

	if project and contact:
		if isinstance(project, str):
			project = frappe.db.get_value("Project", project, [
				"contact_person", "contact_mobile", "contact_phone", "contact_email",
			], as_dict=1)

		if cstr(contact) == cstr(project.get("contact_person")):
			out.contact_mobile = project.contact_mobile
			out.contact_phone = project.contact_phone
			out.contact_email = project.contact_email

	prefix = prefix or ""
	if prefix:
		out = frappe._dict({prefix + k: v for k, v in out.items()})

	return out


@frappe.whitelist()
def get_address_display(address: str | None = None, lead: str | None = None):
	return render_address(address, lead=lead, check_permissions=True)


def render_address(address=None, lead=None, check_permissions=False):
	from crm.crm.utils import render_address
	return render_address(address, lead=lead, check_permissions=check_permissions)


def get_default_price_list(party_type, party, currency=None):
	if party_type and party:
		party_doc = frappe.get_cached_doc(party_type, party)
		if party_doc.get("default_price_list"):
			return party_doc.default_price_list

		if party_doc.doctype == "Customer":
			price_list = frappe.get_cached_value("Customer Group", party_doc.customer_group, "default_price_list")
			if price_list:
				return price_list

	return get_default_price_list_from_settings(party_type, currency=currency)


def get_default_price_list_from_settings(party_type, currency=None):
	if party_type == "Supplier":
		settings = frappe.get_cached_doc("Buying Settings", None)
		default_field = "buying_price_list"
	else:
		settings = frappe.get_cached_doc("Selling Settings", None)
		default_field = "selling_price_list"

	if currency:
		for d in settings.get("price_lists"):
			if d.currency == currency:
				return d.default_price_list

	return settings.get(default_field)


def get_retail_price_list(party_doc):
	if party_doc.get("retail_price_list"):
		return party_doc.retail_price_list

	if party_doc.doctype == "Customer":
		price_list = frappe.get_cached_value("Selling Settings", None, "retail_price_list")
		if price_list:
			return price_list

	return None


def set_price_list(party_details, party_doc, price_list=None, pos_profile=None, currency=None):
	price_list_field = "buying_price_list" if party_doc.doctype == "Supplier" else "selling_price_list"

	# pos price list
	if not price_list and pos_profile and party_doc.doctype == "Customer":
		price_list = frappe.get_cached_value("POS Profile", pos_profile, "selling_price_list")

	# user permission restricted price list
	if not price_list:
		restricted_price_lists = get_permitted_documents("Price List")
		if restricted_price_lists and len(restricted_price_lists) == 1:
			price_list = restricted_price_lists[0]

	# default price list
	if not price_list:
		price_list = get_default_price_list(party_doc.doctype, party_doc.name, currency=currency)

	party_details[price_list_field] = price_list
	party_details["retail_price_list"] = get_retail_price_list(party_doc)

	if price_list:
		party_details.price_list_currency = frappe.get_cached_value("Price List", price_list, "currency")

	return price_list


def set_sales_team(party_details, party_doc, project=None):
	sales_person = None
	if not sales_person and project:
		sales_person = frappe.db.get_value("Project", project, "sales_person", cache=True)
	if not sales_person and party_doc.get("account_manager"):
		sales_person = party_doc.get("account_manager")

	if sales_person:
		sales_person_details = frappe._dict({
			"sales_person": sales_person,
			"allocated_percentage": 100,
		})
		sales_person_details.update(get_sales_person_commission_details(sales_person_details.sales_person))

		party_details["sales_team"] = [sales_person_details]
		party_details["sales_person"] = sales_person


def set_credit_balance(party_details, party_doc, doctype, company):
	from erpnext.selling.doctype.customer.customer import get_credit_limit, get_customer_outstanding

	meta = frappe.get_meta(doctype)
	show_credit_limit = meta.has_field("customer_credit_limit")
	show_outstanding_amount = meta.has_field("customer_outstanding_amount")
	show_credit_balance = meta.has_field("customer_credit_balance")

	if show_credit_balance or show_credit_limit:
		party_details["customer_credit_limit"] = get_credit_limit(party_doc.name, company)
	if show_credit_balance or show_outstanding_amount:
		party_details["customer_outstanding_amount"] = get_customer_outstanding(party_doc.name, company)
	if show_credit_balance:
		party_details["customer_credit_balance"] = party_details["customer_credit_limit"] - party_details["customer_outstanding_amount"]


def set_previous_outstanding_balance(party_details, party_doc, posting_date, account, company, doctype):
	meta = frappe.get_meta(doctype)
	if meta.has_field("previous_outstanding_amount") and account and party_doc:
		from erpnext.accounts.utils import get_balance_on
		party_details["previous_outstanding_amount"] = get_balance_on(
			account,
			posting_date,
			party_type=party_doc.doctype,
			party=party_doc.name,
			company=company,
			ignore_account_permission=1,
		)


def set_goodwill_invoicing_details(party_details, billing_party_doc, company):
	party_details.is_goodwill_invoice = cint(billing_party_doc.get("is_goodwill_customer"))
	if party_details.is_goodwill_invoice:
		goodwill_details = get_goodwill_account_details(billing_party_doc.name, company)
		if goodwill_details.account:
			party_details.write_off_account = goodwill_details.account
		if goodwill_details.cost_center:
			party_details.write_off_cost_center = goodwill_details.cost_center


@frappe.whitelist()
def get_goodwill_account_details(customer: str | None, company: str | None):
	if not customer or not company:
		return None

	account = None
	cost_center = None

	party_doc = frappe.get_cached_doc("Customer", customer)
	account_row = party_doc.get("goodwill_accounts", filters={"company": company})
	if account_row:
		account = account_row[0].account
		cost_center = account_row[0].cost_center

	if not account:
		account = frappe.get_cached_value("Company", company, "default_goodwill_account")

	return frappe._dict({
		"account": account,
		"cost_center": cost_center,
	})


@frappe.whitelist()
def get_party_account_details(
	party_type: str,
	party: str | None,
	company: str | None,
	transaction_type: str | None = None,
	currency: str | None = None,
	get_price_list: bool = False,
):
	if not currency:
		currency = get_party_default_currency(party_type, party, company)

	account = get_party_account(party_type, party, company, transaction_type=transaction_type, currency=currency)
	cost_center = get_party_cost_center(party_type, party, company, transaction_type=transaction_type)

	if account:
		party_account_currency = frappe.get_cached_value("Account", account, "account_currency")
	else:
		party_account_currency = erpnext.get_company_currency(company)

	out = frappe._dict({
		"account": account,
		"cost_center": cost_center,
		"party_account_currency": party_account_currency,
	})

	if cint(get_price_list):
		out["price_list"] = get_default_price_list(party_type, party, currency=currency)

	return out


@frappe.whitelist()
def get_party_account(
	party_type: str,
	party: str | None,
	company: str | None,
	transaction_type: str | None = None,
	currency: str | None = None,
):
	"""Returns the account for the given `party`.
		Will first search in party (Customer / Supplier) record, if not found,
		will search in group (Customer Group / Supplier Group),
		finally will return default."""
	if not company:
		frappe.throw(_("Please select a Company"))

	if not currency:
		currency = get_party_default_currency(party_type, party, company)

	account = None

	if not account and transaction_type:
		account = get_party_account_from_transaction_type(transaction_type, party_type, company)

	if not account and party:
		account = get_party_account_from_party(party_type, party, company)

	if not account and party_type == "Letter of Credit":
		account = frappe.get_cached_value("Company", company, "default_letter_of_credit_account")

	if not account:
		account = get_party_account_from_company_default(party_type, company, currency=currency)

	# From GLE History
	if party_type and party:
		existing_gle_currency = get_party_gle_currency(party_type, party, company)
		if existing_gle_currency:
			if account:
				account_currency = frappe.get_cached_value("Account", account, "account_currency")
			if (account and account_currency != existing_gle_currency) or not account:
				account = get_party_gle_account(party_type, party, company)

	return account


def get_party_account_from_transaction_type(transaction_type, party_type, company):
	if not transaction_type or not party_type or not company:
		return None

	transaction_type_doc = frappe.get_cached_doc("Transaction Type", transaction_type)
	account_rows = transaction_type_doc.get("accounts", filters={"company": company})
	party_account_type = erpnext.get_party_account_type(party_type)
	if not party_account_type:
		return None

	for account_row in account_rows:
		if not account_row.account:
			continue

		account_type = frappe.get_cached_value("Account", account_row.account, "account_type")
		if account_type == party_account_type:
			return account_row.account

	return None


def get_party_account_from_party(party_type, party, company):
	if not party_type or not party or not company:
		return None

	party_doc = frappe.get_cached_doc(party_type, party)
	account_row = party_doc.getone("accounts", filters={"company": company})
	if account_row and account_row.account:
		return account_row.account

	# From Customer/Supplier Group
	if party_type in ("Customer", "Supplier"):
		party_group_doctype = "Customer Group" if party_type == "Customer" else "Supplier Group"
		party_group_name = frappe.get_cached_value(party_type, party, scrub(party_group_doctype))
		if party_group_name:
			party_group_doc = frappe.get_cached_doc(party_group_doctype, party_group_name)
			account_row = party_group_doc.getone("accounts", filters={"company": company})
			if account_row:
				return account_row.account

	return None


def get_party_account_from_company_default(party_type, company, currency=None):
	if not party_type or not company:
		return None

	party_account_type = erpnext.get_party_account_type(party_type)

	default_account_field = None
	fc_accounts_table_field = None
	if party_account_type == "Receivable":
		default_account_field = "default_receivable_account"
		fc_accounts_table_field = "receivable_accounts"
	elif party_account_type == "Payable":
		default_account_field = "default_payable_account"
		fc_accounts_table_field = "payable_accounts"

	company_doc = frappe.get_cached_doc("Company", company)

	if currency and fc_accounts_table_field:
		account_row = company_doc.getone(fc_accounts_table_field, filters={"account_currency": currency})
		if account_row and account_row.party_account:
			return account_row.party_account

	if default_account_field:
		return company_doc.get(default_account_field)

	return None


def get_party_cost_center(party_type, party, company, transaction_type=None):
	from erpnext.accounts.utils import get_allow_cost_center_in_entry_of_bs_account
	if not get_allow_cost_center_in_entry_of_bs_account():
		return

	if not company:
		frappe.throw(_("Please select a Company"))

	cost_center = None

	if transaction_type:
		transaction_type_doc = frappe.get_cached_doc("Transaction Type", transaction_type)
		account_rows = transaction_type_doc.get("accounts", filters={"company": company})
		party_account_type = erpnext.get_party_account_type(party_type)
		for account_row in account_rows:
			if not account_row.cost_center:
				continue
			if not account_row.account or frappe.get_cached_value("Account", account_row.account, "account_type") == party_account_type:
				cost_center = account_row.cost_center

	if not party:
		return cost_center

	if not cost_center:
		party_doc = frappe.get_cached_doc(party_type, party)
		account_row = party_doc.get("accounts", filters={"company": company})
		if account_row:
			cost_center = account_row[0].cost_center

	return cost_center


@frappe.whitelist()
def get_party_bank_account(party_type: str, party: str | None):
	return frappe.db.get_value("Bank Account", {
		"party_type": party_type,
		"party": party,
		"is_default": 1,
	})


def get_party_default_currency(party_type, party, company):
	currency = None

	if party_type and party:
		currency = frappe.get_cached_value(party_type, party, "default_currency")

	if not currency and company:
		currency = get_company_currency(company)

	if not currency:
		currency = erpnext.get_default_currency()

	return currency


def get_party_account_currency(party_type, party, company, transaction_type=None, currency=None):
	def generator():
		party_account = get_party_account(party_type, party, company, transaction_type=transaction_type, currency=currency)
		if party_account:
			return frappe.get_cached_value("Account", party_account, "account_currency")
		else:
			return erpnext.get_company_currency(company)

	cache_key = (party_type, party, company, cstr(transaction_type), cstr(currency))
	return frappe.local_cache("party_account_currency", cache_key, generator)


def get_party_gle_currency(party_type, party, company):
	def generator():
		existing_gle_currency = frappe.db.sql("""
			select account_currency
			from `tabGL Entry`
			where company = %(company)s and party_type = %(party_type)s and party = %(party)s
			limit 1
		""", {
			"company": company,
			"party_type": party_type,
			"party": party,
		})

		return existing_gle_currency[0][0] if existing_gle_currency else None

	if not party_type or not party or not company:
		return None

	return frappe.local_cache(
		"party_gle_currency",
		(party_type, party, company),
		generator,
		regenerate_if_none=True,
	)


def get_party_gle_account(party_type, party, company):
	def generator():
		existing_gle_account = frappe.db.sql("""
			select account
			from `tabGL Entry`
			where company = %(company)s and party_type = %(party_type)s and party = %(party)s
			limit 1
		""", {
			"company": company,
			"party_type": party_type,
			"party": party,
		})

		return existing_gle_account[0][0] if existing_gle_account else None

	if not party_type or not party or not company:
		return None

	return frappe.local_cache(
		"party_gle_account",
		(party_type, party, company),
		generator,
		regenerate_if_none=True,
	)


def validate_party_accounts(doc, is_party_doc, account_type=None, allow_multiple=False):
	companies_visited = set()

	for d in doc.get("accounts"):
		if not d.get("company"):
			continue

		if not allow_multiple:
			if d.company in companies_visited:
				frappe.throw(_("There can only be 1 Account per Company in {0} {1}").format(
					doc.doctype, doc.name,
				), DuplicatePartyAccountError)
			else:
				companies_visited.add(d.company)

		account_company = frappe.get_cached_value("Account", d.account, "company")
		if account_company != d.company:
			frappe.throw(_("Row #{0}: Account {1} does not belong to Company {2}").format(
				d.idx, d.account, d.company,
			))

		if account_type and account_type != frappe.get_cached_value("Account", d.account, "account_type"):
			frappe.throw(_("Row #{0}: Account {1} is not a {2} type account").format(
				d.idx, d.account, account_type,
			))

		if is_party_doc:
			company_default_currency = frappe.get_cached_value("Company", d.company, "default_currency")
			party_account_currency = frappe.get_cached_value("Account", d.account, "account_currency")
			existing_gle_currency = get_party_gle_currency(doc.doctype, doc.name, d.company)

			if existing_gle_currency and party_account_currency != existing_gle_currency:
				frappe.throw(_("Accounting entries have already been made in currency {0} for company {1}. Please select a receivable or payable account with currency {0}.").format(
					existing_gle_currency, d.company,
				))

			if doc.get("default_currency") and party_account_currency and company_default_currency:
				if doc.default_currency != party_account_currency and doc.default_currency != company_default_currency:
					frappe.throw(_("Billing currency must be equal to either default company's currency or party account currency"))


@frappe.whitelist()
def get_due_date(
	posting_date: str | datetime.date | None,
	bill_date: str | datetime.date | None = None,
	delivery_date: str | datetime.date | None = None,
	payment_terms_template: str | None = None,
	party_type: str | None = None,
	party: str | None = None,
	company: str | None = None,
):
	posting_date = getdate(posting_date)
	due_date = getdate(bill_date or posting_date)

	if not payment_terms_template and party_type and party:
		payment_terms_template = get_payment_terms_template(party_type, party, company)

	if payment_terms_template:
		template_due_date = get_due_date_from_template(payment_terms_template,
			posting_date=posting_date, bill_date=bill_date, delivery_date=delivery_date)
		if template_due_date:
			due_date = template_due_date

	# If due date is calculated from bill_date, check this condition
	if getdate(due_date) < getdate(posting_date):
		due_date = posting_date

	return due_date


@frappe.whitelist()
def get_address_tax_category(
	tax_category: str | None = None,
	billing_address: str | None = None,
	shipping_address: str | None = None,
):
	addr_tax_category_from = frappe.get_cached_value("Accounts Settings", None, "determine_address_tax_category_from")
	if addr_tax_category_from == "Shipping Address":
		if shipping_address:
			tax_category = frappe.db.get_value("Address", shipping_address, "tax_category") or tax_category
	else:
		if billing_address:
			tax_category = frappe.db.get_value("Address", billing_address, "tax_category") or tax_category

	return cstr(tax_category)


@frappe.whitelist()
def set_taxes(
	company: str | None,
	party: str | None = None,
	party_type: str | None = None,
	posting_date: str | datetime.date | None = None,
	customer_group: str | None = None,
	supplier_group: str | None = None,
	tax_category: str | None = None,
	transaction_type: str | None = None,
	cost_center: str | None = None,
	tax_id: str | None = None,
	tax_cnic: str | None = None,
	tax_strn: str | None = None,
	has_stin: bool | None = None,
	billing_address: str | None = None,
	shipping_address: str | None = None,
	doctype: str | None = None,
):
	from erpnext.accounts.doctype.tax_rule.tax_rule import get_party_details, get_tax_template

	if not company:
		return None

	posting_date = getdate(posting_date)
	if has_stin is not None:
		has_stin = cint(has_stin)

	template_doctype = None
	if doctype and doctype != "Payment Entry":
		meta = frappe.get_meta(doctype)
		df = meta.get_field("taxes_and_charges")
		if df and df.fieldtype == "Link":
			template_doctype = df.options

	if not template_doctype:
		if party_type in ("Customer", "Lead"):
			template_doctype = "Sales Taxes and Charges Template"
		elif party_type == "Supplier":
			template_doctype = "Purchase Taxes and Charges Template"

	tax_type = None
	if template_doctype == "Sales Taxes and Charges Template":
		tax_type = "Sales"
	elif template_doctype == "Purchase Taxes and Charges Template":
		tax_type = "Purchase"

	tax_template = None

	if tax_type:
		args = {
			"company": company,
			"tax_type": tax_type,
		}

		if party_type and party:
			args[scrub(party_type)] = party

		if party_type == "Lead":
			args["customer"] = None
			del args["lead"]

		if tax_category:
			args["tax_category"] = tax_category

		if customer_group:
			args["customer_group"] = customer_group

		if supplier_group:
			args["supplier_group"] = supplier_group

		if transaction_type:
			args["transaction_type"] = transaction_type

		if cost_center:
			args["cost_center"] = cost_center

		args["tax_id"] = "Set" if tax_id else "Not Set"
		args["tax_cnic"] = "Set" if tax_cnic else "Not Set"
		args["tax_strn"] = "Set" if tax_strn else "Not Set"

		if has_stin is not None:
			args["has_stin"] = "Yes" if cint(has_stin) else "No"

		if billing_address or shipping_address:
			args.update(get_party_details(party, party_type, {
				"billing_address": billing_address,
				"shipping_address": shipping_address,
			}))
		elif party_type and party:
			args.update(get_party_details(party, party_type))

		tax_template = get_tax_template(posting_date, args)

	if not tax_template and template_doctype and (has_stin is None or has_stin):
		tax_template = frappe.db.get_value(template_doctype, {"is_default": 1, "company": company})

	return tax_template


@frappe.whitelist()
def get_payment_terms_template(party_type: str, party: str | None, company: str | None = None):
	if party_type not in ("Customer", "Supplier"):
		return

	template = None
	if party_type == "Customer":
		customer = frappe.get_cached_value("Customer", party, ["payment_terms", "customer_group"], as_dict=1)
		template = customer.payment_terms
		if not template and customer.customer_group:
			template = frappe.get_cached_value("Customer Group", customer.customer_group, "payment_terms")
	else:
		supplier = frappe.get_cached_value("Supplier", party, ["payment_terms", "supplier_group"], as_dict=1)
		template = supplier.payment_terms
		if not template and supplier.supplier_group:
			template = frappe.get_cached_value("Supplier Group", supplier.supplier_group, "payment_terms")

	if not template and company:
		template = frappe.get_cached_value("Company", company, fieldname="payment_terms")

	return template


def validate_party_frozen_disabled(party_type, party):
	if frappe.flags.ignored_closed_or_disabled:
		return

	if party_type and party:
		if party_type in ("Customer", "Supplier", "Letter of Credit"):
			party_doc = frappe.get_cached_value(party_type, party, ["is_frozen", "disabled"], as_dict=True)
			if party_doc.disabled:
				frappe.throw(_("{0} is disabled").format(frappe.get_desk_link(party_type, party)), PartyDisabled)
			elif party_doc.get("is_frozen"):
				frozen_accounts_modifier = frappe.db.get_single_value("Accounts Settings", "frozen_accounts_modifier")
				if frozen_accounts_modifier not in frappe.get_roles():
					frappe.throw(_("{0} is frozen").format(frappe.get_desk_link(party_type, party)), PartyFrozen)

		elif party_type == "Employee":
			if frappe.db.get_value("Employee", party, "status") == "Left":
				frappe.msgprint(_("{0} is not active").format(frappe.get_desk_link(party_type, party)), alert=True)


@frappe.whitelist()
def get_party_name(party_type: str | None, party: str | None):
	if not party_type or not party:
		return None

	if party_type in ("Company", "Letter of Credit"):
		name_fieldname = "name"
	elif party_type == "Shareholder":
		name_fieldname = "title"
	else:
		name_fieldname = scrub(party_type) + "_name"

	if name_fieldname == "name":
		return party

	if frappe.get_meta(party_type).has_field(name_fieldname):
		return frappe.get_cached_value(party_type, party, name_fieldname)

	return None


def set_party_name_in_list(entries):
	party_name_map = get_party_name_map(entries)
	if party_name_map:
		for d in entries:
			if d.get("party_type") and d.get("party"):
				party_name = party_name_map.get((d.get("party_type"), d.get("party")))
				d["party_name"] = party_name or d.get("party")


def get_party_name_map(entries):
	if not entries:
		return {}

	customer_naming_by = frappe.get_cached_value("Selling Settings", None, "cust_master_name")
	supplier_naming_by = frappe.get_cached_value("Buying Settings", None, "supp_master_name")
	employee_naming_by = frappe.get_cached_value("HR Settings", None, "emp_created_by")

	party_name_map = {}

	if customer_naming_by != "Customer Name":
		customers = list(set([d.get("party") for d in entries if d.get("party_type") == "Customer" and d.get("party")]))
		if customers:
			customer_names = frappe.db.sql("select name, customer_name from `tabCustomer` where name in %s", [customers])
			for d in customer_names:
				party_name_map["Customer", d[0]] = d[1]

	if supplier_naming_by != "Supplier Name":
		suppliers = list(set([d.get("party") for d in entries if d.get("party_type") == "Supplier" and d.get("party")]))
		if suppliers:
			supplier_names = frappe.db.sql("select name, supplier_name from `tabSupplier` where name in %s", [suppliers])
			for d in supplier_names:
				party_name_map["Supplier", d[0]] = d[1]

	if employee_naming_by != "Employee Name":
		employees = list(set([d.get("party") for d in entries if d.get("party_type") == "Employee" and d.get("party")]))
		if employees:
			employee_names = frappe.db.sql("select name, employee_name from `tabEmployee` where name in %s", [employees])
			for d in employee_names:
				party_name_map["Employee", d[0]] = d[1]

	return party_name_map


def get_timeline_data(doctype, name):
	"""returns timeline data for the past one year"""
	from frappe.desk.form.load import get_communication_data

	out = {}
	fields = "creation, count(*)"
	after = add_years(None, -1).strftime("%Y-%m-%d")
	group_by = "group by Date(creation)"

	data = get_communication_data(doctype, name, after=after, group_by="group by communication_date",
		fields="C.communication_date, count(C.name)", as_dict=False)

	# fetch and append data from Activity Log
	data += frappe.db.sql("""select {fields}
		from `tabActivity Log`
		where (
			(reference_doctype=%(doctype)s and reference_name=%(name)s)
			or (timeline_doctype in (%(doctype)s) and timeline_name=%(name)s)
			or (reference_doctype in ("Quotation", "Opportunity") and timeline_name=%(name)s and status!='Success')
		) and creation > %(after)s
		{group_by} order by creation desc
		""".format(fields=fields, group_by=group_by), {
			"doctype": doctype,
			"name": name,
			"after": after,
		}, as_dict=False)

	timeline_items = dict(data)

	for date, count in timeline_items.items():
		timestamp = get_timestamp(date)
		out.update({timestamp: count})

	return out


def get_dashboard_info(party_type, party, loyalty_program=None):
	current_fiscal_year = get_fiscal_year(nowdate(), as_dict=True)

	doctype = "Sales Invoice" if party_type == "Customer" else "Purchase Invoice"
	party_field = "bill_to" if party_type == "Customer" else scrub(party_type)

	companies = frappe.get_all(doctype, filters={
		"docstatus": 1,
		party_field: party,
	}, distinct=1, fields=["company"])
	companies = companies or [frappe._dict({"company": erpnext.get_default_company()})]
	companies = [d for d in companies if d.company]

	company_wise_info = []

	company_wise_grand_total = frappe.db.sql("""
		select company, sum(debit_in_account_currency) - sum(credit_in_account_currency) as grand_total,
			sum(debit) - sum(credit) as base_grand_total
		from `tabGL Entry`
		where party_type = %s and party=%s and voucher_type = '{0}'
			and (against_voucher = '' or against_voucher is null)
			and posting_date between %s and %s
		group by company
	""".format(doctype), [party_type, party, current_fiscal_year.year_start_date, current_fiscal_year.year_end_date], as_dict=1)

	loyalty_point_details = []

	if party_type == "Customer":
		loyalty_point_details = frappe._dict(frappe.get_all("Loyalty Point Entry",
			filters={
				"customer": party,
				"expiry_date": (">=", getdate()),
				},
				group_by="company",
				fields=["company", "sum(loyalty_points) as loyalty_points"],
				as_list=1,
			))

	company_wise_billing_this_year = frappe._dict()

	for d in company_wise_grand_total:
		company_wise_billing_this_year.setdefault(
			d.company, {
				"grand_total": d.grand_total,
				"base_grand_total": d.base_grand_total,
			})

	company_wise_total_unpaid = frappe._dict(frappe.db.sql("""
		select company, sum(debit_in_account_currency) - sum(credit_in_account_currency)
		from `tabGL Entry`
		where party_type = %s and party=%s
		group by company""", (party_type, party)))

	for d in companies:
		company_default_currency = frappe.get_cached_value("Company", d.company, "default_currency")
		party_account_currency = get_party_account_currency(party_type, party, d.company)

		if party_account_currency == company_default_currency:
			billing_this_year = flt(company_wise_billing_this_year.get(d.company, {}).get("base_grand_total"))
		else:
			billing_this_year = flt(company_wise_billing_this_year.get(d.company, {}).get("grand_total"))

		total_unpaid = flt(company_wise_total_unpaid.get(d.company))

		info = {}
		info["currency"] = party_account_currency
		info["company"] = d.company

		if party_type == "Customer" and loyalty_point_details:
			loyalty_points = loyalty_point_details.get(d.company)
			info["loyalty_points"] = loyalty_points

		has_permission = False
		if party_type == "Customer" and (frappe.has_permission("Sales Order") or frappe.has_permission("Sales Invoice")):
			has_permission = True
		if party_type == "Supplier" and (frappe.has_permission("Purchase Order") or frappe.has_permission("Purchase Invoice")):
			has_permission = True

		if has_permission:
			info["billing_this_year"] = flt(billing_this_year) if billing_this_year else 0
			info["total_unpaid"] = flt(total_unpaid) if total_unpaid else 0
			if party_type == "Supplier":
				info["billing_this_year"] = -1 * info["billing_this_year"]
				info["total_unpaid"] = -1 * info["total_unpaid"]

		company_wise_info.append(info)

	return company_wise_info
