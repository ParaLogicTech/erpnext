# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.model.meta import get_field_precision
from frappe.utils import cint, flt, getdate, nowdate

from erpnext import get_company_currency, get_default_company
from erpnext.accounts.report.customer_ledger_summary.customer_ledger_summary import (
	get_adjustment_details,
	get_adjustment_voucher_entries,
)
from erpnext.accounts.report.fbr_sales_tax_report.fbr_sales_tax_report import (
	get_hscode,
	get_item_tax_rate,
	get_row_hscode_field,
)


class FBRInvoiceWiseTaxes:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or {})
		self.filters.from_date = getdate(self.filters.from_date or nowdate())
		self.filters.to_date = getdate(self.filters.to_date or nowdate())

		if not self.filters.get("company"):
			self.filters["company"] = get_default_company()

		self.filters.service_tax_account = frappe.get_cached_value("Company", self.filters.company, "service_tax_account")
		self.item_hscodes = {}

		self.filters.tax_accounts = []
		if self.filters.service_tax_account:
			self.filters.tax_accounts.append(self.filters.service_tax_account)

	def run(self, args):
		if self.filters.from_date > self.filters.to_date:
			frappe.throw(_("From Date must be before To Date"))

		self.filters.party_type = args.get("party_type")
		self.party_naming_by = frappe.db.get_single_value(args.get("naming_by")[0], args.get("naming_by")[1])

		data = self.get_data()
		columns = self.get_columns()
		return columns, data, None, None, None, cint(self.filters.for_export)

	def get_columns(self):
		columns = [
			{
				"label": _("Sr."),
				"fieldtype": "Int",
				"fieldname": "sr_no",
				"width": 40,
				"hide_for_view": 1,
			},
			{
				"label": _("NTN"),
				"fieldtype": "Data",
				"fieldname": "tax_id",
				"width": 75,
			},
			{
				"label": _("CNIC"),
				"fieldtype": "Data",
				"fieldname": "tax_cnic",
				"width": 110,
			},
			{
				"label": _("Name of Buyer"),
				"fieldtype": "Link",
				"fieldname": "party",
				"options": self.filters.party_type,
				"width": 80 if self.party_naming_by == "Naming Series" else 200,
				"hide_for_export": 1,
			},
			{
				"label": _("Name of Buyer"),
				"fieldtype": "Data",
				"fieldname": "party_name",
				"width": 200,
			},
			{
				"label": _("District of Buyer"),
				"fieldtype": "Data",
				"fieldname": "city",
				"editable": 1,
				"width": 90,
			},
			{
				"label": _("Buyer Type"),
				"fieldtype": "Data",
				"fieldname": "buyer_type",
				"width": 90,
			},
			{
				"label": _("Document Type"),
				"fieldtype": "Data",
				"fieldname": "document_type",
				"width": 50,
				"hide_for_view": 1,
			},
			{
				"label": _("Sales Invoice"),
				"fieldtype": "Link",
				"fieldname": "invoice",
				"options": "Sales Invoice",
				"width": 90,
				"hide_for_export": 1,
			},
			{
				"label": _("Document Number"),
				# The export numbers an invoice's rows: 101-1, 101-2
				"fieldtype": "Data" if cint(self.filters.for_export) else "Int",
				"fieldname": "stin",
				"width": 60,
			},
			{
				"label": _("Document Date"),
				"fieldtype": "Data",
				"fieldname": "posting_date",
				"width": 80,
			},
			{
				"label": _("HS Code"),
				"fieldtype": "Data",
				"fieldname": "hscode",
				"width": 80,
			},
			{
				"label": _("Sale Type"),
				"fieldtype": "Data",
				"fieldname": "sale_type",
				"width": 80,
				"hide_for_view": 1,
			},
			{
				"label": _("Rate"),
				"fieldtype": "Percent",
				"fieldname": "rate",
				"width": 50,
			},
			{
				"label": _("Value of Sales Excluding Sales Tax"),
				"fieldtype": "Currency",
				"fieldname": "base_taxable_total",
				"options": "Company:company:default_currency",
				"width": 110,
			},
			{
				"label": _("Sales Tax Involved"),
				"fieldtype": "Currency",
				"fieldname": "service_tax",
				"options": "Company:company:default_currency",
				"width": 110,
			},
			{
				"label": _("ST Withheld at Source"),
				"fieldtype": "Currency",
				"fieldname": "withheld_amount",
				"options": "Company:company:default_currency",
				"width": 80,
				"hide_for_view": 1,
			},
		]

		if self.party_naming_by != "Naming Series" and not cint(self.filters.for_export):
			columns = list(filter(lambda d: d["fieldname"] != "party_name", columns))

		if cint(self.filters.for_export):
			columns = list(filter(lambda d: not d.get("hide_for_export"), columns))
		else:
			columns = list(filter(lambda d: not d.get("hide_for_view"), columns))

		return columns

	def get_data(self):
		self.get_invoices()
		self.process_invoice_map()

		for i, d in enumerate(self.invoices):
			d.sr_no = i + 1

		if cint(self.filters.for_export):
			self.number_invoice_rows()

		return self.invoices

	def number_invoice_rows(self):
		rows_by_invoice = {}
		for d in self.invoices:
			rows_by_invoice.setdefault(d.invoice, []).append(d)

		for rows in rows_by_invoice.values():
			if len(rows) < 2 or not rows[0].stin:
				continue

			for i, d in enumerate(rows):
				d.stin = f"{d.stin}-{i + 1}"

	def get_invoices(self):
		conditions = []
		if self.filters.party:
			conditions.append("and i.bill_to = %(party)s")
		if self.filters.sales_invoice:
			conditions.append("and i.name = %(sales_invoice)s")
		conditions = " ".join(conditions)

		if self.filters.tax_accounts:
			self.invoices = frappe.db.sql("""
				select
					i.name as invoice, i.stin, DATE_FORMAT(i.posting_date, '%%d/%%m/%%Y') as posting_date,
					addr.city, addr.name as address_name,
					i.bill_to as party, i.bill_to_name as party_name,
					c.tax_id, c.tax_cnic, i.conversion_rate
				from `tabSales Invoice` i
				left join `tabCustomer` c on c.name = i.bill_to
				left join `tabAddress` addr on addr.name = i.customer_address
				where i.docstatus = 1 and i.company = %(company)s and i.posting_date between %(from_date)s and %(to_date)s
					and i.is_return = 0 and exists(select tax.name from `tabSales Taxes and Charges` tax
						where tax.parent = i.name and tax.account_head in ({0}) and tax.base_tax_amount_after_discount_amount != 0)
					{1}
				order by i.posting_date, i.stin
			""".format(",".join([frappe.db.escape(d) for d in self.filters.tax_accounts]), conditions), self.filters, as_dict=1)
		else:
			self.invoices = []

		self.invoices_map = {}
		for d in self.invoices:
			d.base_taxable_total = 0
			d.base_total_after_taxes = 0
			d.service_tax = 0
			d.buyer_type = "End_Consumer"
			d.sale_type = "Services"
			d.document_type = "SI"
			self.invoices_map[d.invoice] = frappe._dict({
				"invoice": d, "items": [], "taxes": [],
			})

		invoice_names = list(self.invoices_map.keys())

		if invoice_names:
			invoice_items = frappe.db.sql(f"""
				select i.parent as invoice, i.item_code, i.base_taxable_amount, i.item_tax_detail, i.item_tax_rate
					{get_row_hscode_field()}
				from `tabSales Invoice Item` i
				where i.parent in %s
				order by i.parent, i.idx
			""", [invoice_names], as_dict=1)

			for d in invoice_items:
				self.invoices_map[d.invoice]["items"].append(d)

		if invoice_names and self.filters.tax_accounts:
			taxes = frappe.db.sql("""
				select
					name, parent as invoice, rate, charge_type, account_head
				from `tabSales Taxes and Charges`
				where parent in %s and account_head in %s
					and abs(base_tax_amount_after_discount_amount) > 0
				group by parent, account_head
			""", [invoice_names, self.filters.tax_accounts], as_dict=1)

			for tax in taxes:
				self.invoices_map[tax.invoice]["taxes"].append(tax)

	def process_invoice_map(self):
		company_currency = get_company_currency(self.filters.company)
		tax_precision = get_field_precision(frappe.get_meta("Sales Taxes and Charges").get_field("base_tax_amount"),
			currency=company_currency)
		taxable_precision = get_field_precision(frappe.get_meta("Sales Invoice").get_field("base_taxable_total"),
			currency=company_currency)
		total_precision = get_field_precision(frappe.get_meta("Sales Invoice").get_field("base_total_after_taxes"),
			currency=company_currency)

		withheld_service_tax = self.get_withheld_service_tax()

		# One row for each HS code and service tax rate of an invoice's taxed items
		self.invoices = []
		for inv_obj in self.invoices_map.values():
			invoice = inv_obj["invoice"]
			item_rows = {}

			for item in inv_obj["items"]:
				item_tax_detail = json.loads(item.item_tax_detail or "{}")
				item_tax_rates = json.loads(item.item_tax_rate or "{}")
				has_tax = False
				service_tax = 0
				service_tax_rate = 0.0

				for tax in inv_obj["taxes"]:
					if self.get_tax_field(tax.account_head) and item_tax_detail.get(tax.name):
						has_tax = True
						service_tax += flt(item_tax_detail.get(tax.name))
						service_tax_rate = get_item_tax_rate(tax, item_tax_rates)

				if not has_tax:
					continue

				# SRB takes HS codes without the dot: 9805.2000 as 98052000
				hscode = get_hscode(item, invoice.party, self.filters.company, self.item_hscodes)
				hscode = hscode.replace(".", "") if hscode else None
				key = (hscode, service_tax_rate)
				if key not in item_rows:
					item_rows[key] = frappe._dict(invoice.copy())
					item_rows[key].update({"hscode": hscode, "rate": service_tax_rate})

				row = item_rows[key]
				row.service_tax += service_tax
				row.base_taxable_total += item.base_taxable_amount

			if not item_rows:
				invoice.rate = 0
				item_rows[None] = invoice

			for row in item_rows.values():
				row.service_tax = flt(flt(row.service_tax, tax_precision) * invoice.conversion_rate, tax_precision)
				if row.rate is None:
					row.rate = flt(row.service_tax / row.base_taxable_total * 100 if row.base_taxable_total else 0, 2)

				row.base_total_after_taxes = flt(row.base_taxable_total + row.service_tax, total_precision)
				row.base_taxable_total = flt(row.base_taxable_total, taxable_precision)
				self.invoices.append(row)

			set_withheld_amount(list(item_rows.values()), withheld_service_tax.get(invoice.invoice), tax_precision)

	def get_withheld_service_tax(self):
		"""Service tax the customers withheld, by invoice: deducted to the service tax account on Payment Entries
		against the invoices (shared by the amounts allocated), or on Journal Entries for a single invoice"""
		if not self.invoices_map or not self.filters.service_tax_account:
			return {}

		vouchers = frappe.db.sql("""
			select distinct voucher_type, voucher_no
			from `tabGL Entry`
			where against_voucher_type = 'Sales Invoice' and against_voucher in %s
				and voucher_type in ('Payment Entry', 'Journal Entry')
		""", [list(self.invoices_map)])

		withheld_service_tax = {}

		payment_entries = [d for d in vouchers if d[0] == "Payment Entry"]
		adjustment_details = get_adjustment_details(get_adjustment_voucher_entries(payment_entries), "credit", "Customer")
		for (against_voucher_type, against_voucher), account_amounts in adjustment_details.against_vouchers.items():
			if against_voucher_type == "Sales Invoice" and against_voucher in self.invoices_map:
				withheld_service_tax.setdefault(against_voucher, 0)
				withheld_service_tax[against_voucher] += flt(account_amounts.get(self.filters.service_tax_account))

		journal_entries = [d[1] for d in vouchers if d[0] == "Journal Entry"]
		if not journal_entries:
			return withheld_service_tax

		gl_entries = frappe.db.sql("""
			select voucher_no, account, party, against_voucher_type, against_voucher, debit - credit as amount
			from `tabGL Entry`
			where voucher_type = 'Journal Entry' and voucher_no in %s
		""", [journal_entries], as_dict=1)

		gl_entries_by_voucher = {}
		for gle in gl_entries:
			gl_entries_by_voucher.setdefault(gle.voucher_no, []).append(gle)

		# Not shared out: only a Journal Entry whose party lines are all against one invoice is that invoice's
		for voucher_gl_entries in gl_entries_by_voucher.values():
			against_vouchers = {(gle.against_voucher_type, gle.against_voucher) for gle in voucher_gl_entries if gle.party}
			if len(against_vouchers) != 1:
				continue

			against_voucher_type, against_voucher = against_vouchers.pop()
			if against_voucher_type != "Sales Invoice" or against_voucher not in self.invoices_map:
				continue

			withheld_service_tax.setdefault(against_voucher, 0)
			withheld_service_tax[against_voucher] += sum(flt(gle.amount) for gle in voucher_gl_entries
				if gle.account == self.filters.service_tax_account)

		return withheld_service_tax

	def get_tax_field(self, account_head):
		tax_field = ""
		if account_head == self.filters.service_tax_account:
			tax_field = "service_tax"

		return tax_field


def set_withheld_amount(rows, withheld_amount, precision):
	"""An invoice's withheld tax over its rows by their service tax, the rounding difference on the last row"""
	withheld_amount = flt(withheld_amount, precision)
	if not withheld_amount:
		return

	total_service_tax = sum(flt(d.service_tax) for d in rows)
	remaining_amount = withheld_amount
	for d in rows[:-1]:
		d.withheld_amount = flt(withheld_amount * d.service_tax / total_service_tax if total_service_tax else 0, precision)
		remaining_amount -= d.withheld_amount

	rows[-1].withheld_amount = flt(remaining_amount, precision)


def execute(filters=None):
	args = {
		"party_type": "Customer",
		"naming_by": ["Selling Settings", "cust_master_name"],
	}
	return FBRInvoiceWiseTaxes(filters).run(args)
