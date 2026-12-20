import frappe
from frappe import _
from frappe.utils import cint, comma_or, flt, formatdate, get_datetime_str, getdate, nowdate

from erpnext import get_company_currency, get_default_company
from erpnext.accounts.doctype.fiscal_year.fiscal_year import get_from_and_to_date
from erpnext.setup.utils import get_exchange_rate

__exchange_rates = {}


def get_currency(filters):
	"""
	Returns a dictionary containing currency information. The keys of the dict are
	- company: The company for which we are fetching currency information. if no
	company is specified, it will fallback to the default company.
	- company currency: The functional currency of the said company.
	- presentation currency: The presentation currency to use. Only currencies that
	have been used for transactions will be allowed.
	- report date: The report date.
	:param filters: Report filters
	:type filters: dict

	:return: str - Currency
	"""
	company = get_appropriate_company(filters)
	company_currency = get_company_currency(company)
	presentation_currency = filters["presentation_currency"] if filters.get("presentation_currency") else company_currency

	report_date = filters.get("to_date")

	if not report_date:
		fiscal_year_to_date = get_from_and_to_date(filters.get("to_fiscal_year"))["to_date"]
		report_date = formatdate(get_datetime_str(fiscal_year_to_date), "dd-MM-yyyy")

	currency_map = dict(company=company, company_currency=company_currency, presentation_currency=presentation_currency, report_date=report_date)

	return currency_map


def convert(value, from_, to, date):
	"""
	convert `value` from `from_` to `to` on `date`
	:param value: Amount to be converted
	:param from_: Currency of `value`
	:param to: Currency to convert to
	:param date: exchange rate as at this date
	:return: Result of converting `value`
	"""
	rate = get_rate_as_at(date, from_, to)
	converted_value = flt(value) / (rate or 1)
	return converted_value


def get_rate_as_at(date, from_currency, to_currency):
	"""
	Gets exchange rate as at `date` for `from_currency` - `to_currency` exchange rate.
	This calls `get_exchange_rate` so that we can get the correct exchange rate as per
	the user's Accounts Settings.
	It is made efficient by memoising results to `__exchange_rates`
	:param date: exchange rate as at this date
	:param from_currency: Base currency
	:param to_currency: Quote currency
	:return: Retrieved exchange rate
	"""

	rate = __exchange_rates.get("{0}-{1}@{2}".format(from_currency, to_currency, date))
	if not rate:
		rate = get_exchange_rate(from_currency, to_currency, date) or 1
		__exchange_rates["{0}-{1}@{2}".format(from_currency, to_currency, date)] = rate

	return rate


def is_p_or_l_account(account_name):
	"""
	Check if the given `account name` is an `Account` with `root_type` of either 'Income'
	or 'Expense'.
	:param account_name:
	:return: Boolean
	"""
	return account_name in get_pnl_accounts()


def get_pnl_accounts():
	def generator():
		return frappe.get_all("Account", filters={"root_type": ["in", ["Income", "Expense"]]}, pluck="name")

	return frappe.local_cache("get_pnl_accounts", "", generator)


def convert_to_presentation_currency(gl_entries, currency_info):
	"""
	Take a list of GL Entries and change the 'debit' and 'credit' values to currencies
	in `currency_info`.
	:param gl_entries:
	:param currency_info:
	:return:
	"""
	converted_gl_list = []
	presentation_currency = currency_info["presentation_currency"]
	company_currency = currency_info["company_currency"]

	for entry in gl_entries:
		account = entry["account"]
		debit = flt(entry["debit"])
		credit = flt(entry["credit"])
		debit_in_account_currency = flt(entry["debit_in_account_currency"])
		credit_in_account_currency = flt(entry["credit_in_account_currency"])
		account_currency = entry["account_currency"]

		if account_currency != presentation_currency:
			value = debit or credit

			date = currency_info["report_date"] if not is_p_or_l_account(account) else entry["posting_date"]
			converted_value = convert(value, presentation_currency, company_currency, date)

			if entry.get("debit"):
				entry["debit"] = converted_value

			if entry.get("credit"):
				entry["credit"] = converted_value

		elif account_currency == presentation_currency:
			if entry.get("debit"):
				entry["debit"] = debit_in_account_currency

			if entry.get("credit"):
				entry["credit"] = credit_in_account_currency

		converted_gl_list.append(entry)

	return converted_gl_list


def get_appropriate_company(filters):
	if filters.get("company"):
		company = filters["company"]
	else:
		company = get_default_company()

	return company


def get_invoiced_item_gross_margin(
	sales_invoice: str | None = None,
	item_code: str | None = None,
	company: str | None = None,
	with_item_data: bool = False,
):
	from erpnext.accounts.report.gross_profit.gross_profit import GrossProfitGenerator

	sales_invoice = sales_invoice or frappe.form_dict.get("sales_invoice")
	item_code = item_code or frappe.form_dict.get("item_code")
	company = company or frappe.get_cached_value("Sales Invoice", sales_invoice, "company")

	filters = {
		"sales_invoice": sales_invoice,
		"item_code": item_code,
		"company": company,
	}

	gross_profit_data = GrossProfitGenerator(filters)
	result = gross_profit_data.grouped_data
	if not with_item_data:
		result = sum([d.gross_profit for d in result])

	return result


def get_item_or_document_field(fieldname, doctype, item_doctype=None, item_alias="i", document_alias="p"):
	"""SQL for a value an item row can set for itself, falling back to its document's (branch, cost center, project).
	None when neither has the field, which may be a custom field."""
	item_has_field = item_doctype and frappe.get_meta(item_doctype).has_field(fieldname)
	document_has_field = frappe.get_meta(doctype).has_field(fieldname)

	if item_has_field and document_has_field:
		return "if(ifnull({0}.{2}, '') = '', {1}.{2}, {0}.{2})".format(item_alias, document_alias, fieldname)
	if item_has_field:
		return f"{item_alias}.{fieldname}"
	if document_has_field:
		return f"{document_alias}.{fieldname}"
	return None


def validate_date_range(filters, selection_filters):
	"""The dates may be left out when one of selection_filters ({fieldname: label}) is set: the report then covers all the
	selection's dates. Otherwise From Date is needed, and To Date defaults to today."""
	is_selected = any(filters.get(fieldname) for fieldname in selection_filters)
	if not filters.get("from_date") and not is_selected:
		frappe.throw(_("Please set From Date, or select a {0}").format(
			comma_or([_(label) for label in selection_filters.values()], add_quotes=False),
		))

	filters.from_date = getdate(filters.from_date) if filters.get("from_date") else None
	if filters.get("to_date"):
		filters.to_date = getdate(filters.to_date)
	else:
		filters.to_date = None if is_selected else getdate(nowdate())

	if filters.from_date and filters.to_date and filters.from_date > filters.to_date:
		frappe.throw(_("From Date must be before To Date"))
