# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json
import re

import frappe
from frappe import _
from frappe.model.meta import get_field_precision
from frappe.utils import cint, cstr, flt, getdate, nowdate

from erpnext import get_company_currency, get_default_company
from erpnext.stock.get_item_details import get_customs_tariff_number


class FBRInvoiceWiseTaxes:
	def __init__(self, filters=None):
		self.ntn_regex = re.compile(r"^.......-.$")
		self.filters = frappe._dict(filters or {})
		self.filters.from_date = getdate(self.filters.from_date or nowdate())
		self.filters.to_date = getdate(self.filters.to_date or nowdate())

		if not self.filters.get("company"):
			self.filters["company"] = get_default_company()

		self.item_hscodes = {}
		self.filters.sales_tax_account = frappe.get_cached_value("Company", self.filters.company, "sales_tax_account")
		self.filters.extra_tax_account = frappe.get_cached_value("Company", self.filters.company, "extra_tax_account")
		self.filters.further_tax_account = frappe.get_cached_value("Company", self.filters.company, "further_tax_account")

		self.filters.tax_accounts = []
		if self.filters.sales_tax_account:
			self.filters.tax_accounts.append(self.filters.sales_tax_account)
		if self.filters.extra_tax_account:
			self.filters.tax_accounts.append(self.filters.extra_tax_account)
		if self.filters.further_tax_account:
			self.filters.tax_accounts.append(self.filters.further_tax_account)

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
				"label": _("Registration No"),
				"fieldtype": "Data",
				"fieldname": "registration_no",
				"width": 110,
			},
			{
				"label": _("Customer"),
				"fieldtype": "Link",
				"fieldname": "party",
				"options": self.filters.party_type,
				"width": 80 if self.party_naming_by == "Naming Series" else 200,
				"hide_for_export": 1,
			},
			{
				"label": _("Buyer Name"),
				"fieldtype": "Data",
				"fieldname": "party_name",
				"width": 200,
			},
			{
				"label": _("Buyer Type"),
				"fieldtype": "Data",
				"fieldname": "buyer_type",
				"width": 90,
			},
			{
				"label": _("Sale Origination Province of Supplier"),
				"fieldtype": "Data",
				"fieldname": "company_state",
				"width": 90,
			},
			{
				"label": _("Destination of Supply"),
				"fieldtype": "Data",
				"fieldname": "customer_state",
				"editable": 1,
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
				"fieldtype": "Int",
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
				"label": _("HS Code Description"),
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
				"label": _("Quantity"),
				"fieldtype": "Data",
				"fieldname": "qty",
				"width": 75,
			},
			{
				"label": _("UoM"),
				"fieldtype": "Data",
				"fieldname": "uom",
				"width": 80,
				"hide_for_view": 1,
			},
			{
				"label": _("Value of Sales Excluding Sales Tax"),
				"fieldtype": "Currency",
				"fieldname": "base_taxable_total",
				"options": "Company:company:default_currency",
				"width": 110,
			},
			{
				"label": _("Sales Tax/ FED in ST Mode"),
				"fieldtype": "Currency",
				"fieldname": "sales_tax",
				"options": "Company:company:default_currency",
				"width": 110,
			},
			{
				"label": _("Fixed / notified value or Retail Price"),
				"fieldtype": "Data",
				"fieldname": "retail_price",
				"width": 50,
				"hide_for_view": 1,
			},
			{
				"label": _("Extra Tax"),
				"fieldtype": "Currency",
				"fieldname": "extra_tax",
				"options": "Company:company:default_currency",
				"width": 110,
			},
			{
				"label": _("Further Tax"),
				"fieldtype": "Currency",
				"fieldname": "further_tax",
				"options": "Company:company:default_currency",
				"width": 110,
			},
			{
				"label": _("Total Value of Sales (In case of PFAD only)"),
				"fieldtype": "Currency",
				"fieldname": "total_value_of_sales",
				"options": "Company:company:default_currency",
				"width": 110,
			},
			{
				"label": _("ST Withheld at Source"),
				"fieldtype": "Data",
				"fieldname": "withheld_amount",
				"width": 80,
				"hide_for_view": 1,
			},
			{
				"label": _("SRO No./ Schedule No."),
				"fieldtype": "Data",
				"fieldname": "sro_no",
				"width": 80,
				"hide_for_view": 1,
			},
			{
				"label": _("Item S. No."),
				"fieldtype": "Data",
				"fieldname": "item_sr_no",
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

		return self.invoices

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
					customer_addr.state as customer_state, company_addr.state as company_state,
					customer_addr.name as customer_address,
					i.bill_to as party, i.bill_to_name as party_name,
					c.tax_id, c.tax_cnic, c.tax_strn,
					cc.tax_description as hscode, i.conversion_rate
				from `tabSales Invoice` i
				left join `tabCustomer` c on c.name = i.bill_to
				left join `tabAddress` customer_addr on customer_addr.name = i.customer_address
				left join `tabAddress` company_addr on company_addr.name = i.company_address
				left join `tabCost Center` cc on cc.name = i.cost_center
				where i.docstatus = 1 and i.company = %(company)s and i.posting_date between %(from_date)s and %(to_date)s
					and i.is_return = 0 and exists(select tax.name from `tabSales Taxes and Charges` tax
						where tax.parent = i.name and tax.account_head in ({0}) and tax.base_tax_amount_after_discount_amount != 0)
					{1}
				order by i.posting_date, i.stin, i.creation, i.name
			""".format(",".join([frappe.db.escape(d) for d in self.filters.tax_accounts]), conditions), self.filters, as_dict=1)
		else:
			self.invoices = []

		self.invoices_map = {}
		for d in self.invoices:
			d.buyer_type = "Registered" if d.tax_strn else "Unregistered"
			d.sale_type = " Goods at standard rate (default)"
			d.document_type = "Sale Invoice"
			d.uom = "Numbers, pieces, units"

			if d.tax_id:
				d.registration_no = d.tax_id
				# remove check digit for registration number instead of ntn
				# if self.filters.for_export and d.registration_no and self.ntn_regex.match(d.registration_no):
				# 	d.registration_no = d.registration_no[:-2]
			elif d.tax_cnic:
				d.registration_no = d.tax_cnic
				# if self.filters.for_export and d.registration_no:
				# 	d.registration_no = d.registration_no.replace('-', '')

			d.qty = 0
			d.base_taxable_total = 0
			d.retail_price = 0
			d.base_total_after_taxes = 0
			d.sales_tax = 0
			d.extra_tax = 0
			d.further_tax = 0

			self.invoices_map[d.invoice] = frappe._dict({
				"invoice": d, "items": [], "taxes": [],
			})

		invoice_names = list(self.invoices_map.keys())

		if invoice_names:
			invoice_items = frappe.db.sql(f"""
				select i.parent as invoice, i.item_code, i.base_net_amount, i.base_taxable_amount, i.item_tax_detail,
					i.item_tax_rate, i.qty, i.apply_taxes_on_retail {get_row_hscode_field()}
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

		# One row for each HS code, sale type and sales tax rate of an invoice's taxed items
		self.invoices = []
		for inv_obj in self.invoices_map.values():
			invoice = inv_obj["invoice"]
			item_rows = {}

			for item in inv_obj["items"]:
				item_tax_detail = json.loads(item.item_tax_detail or "{}")
				item_tax_rates = json.loads(item.item_tax_rate or "{}")
				item_taxes = {}
				sales_tax_rate = 0.0

				for tax in inv_obj["taxes"]:
					tax_field = self.get_tax_field(tax.account_head)
					if tax_field and item_tax_detail.get(tax.name):
						item_taxes.setdefault(tax_field, 0)
						item_taxes[tax_field] += flt(item_tax_detail.get(tax.name))
						if tax_field == "sales_tax":
							sales_tax_rate = get_item_tax_rate(tax, item_tax_rates)

				if not item_taxes:
					continue

				# The Cost Center's tax description when the item has no HS code
				hscode = get_hscode(item, invoice.party, self.filters.company, self.item_hscodes) or invoice.hscode
				is_third_schedule = cint(item.apply_taxes_on_retail)
				sale_type = "3rd Schedule Goods" if is_third_schedule else invoice.sale_type

				key = (hscode, sale_type, sales_tax_rate)
				if key not in item_rows:
					item_rows[key] = frappe._dict(invoice.copy())
					item_rows[key].update({"hscode": hscode, "sale_type": sale_type, "rate": sales_tax_rate})

				row = item_rows[key]
				for tax_field, tax_amount in item_taxes.items():
					row[tax_field] += tax_amount

				row.qty += item.qty

				# Taxed on the retail price: the sale value and the retail price apart
				if is_third_schedule:
					row.base_taxable_total += item.base_net_amount
					row.retail_price += item.base_taxable_amount
				else:
					row.base_taxable_total += item.base_taxable_amount

			if not item_rows:
				invoice.rate = 0
				item_rows[None] = invoice

			for row in item_rows.values():
				for tax_field in ("sales_tax", "extra_tax", "further_tax"):
					row[tax_field] = flt(flt(row[tax_field], tax_precision) * invoice.conversion_rate, tax_precision)

				if row.rate is None:
					row.rate = flt(row.sales_tax / row.base_taxable_total * 100 if row.base_taxable_total else 0, 2)

				row.base_total_after_taxes = flt(row.base_taxable_total + row.sales_tax + row.extra_tax + row.further_tax,
					total_precision)
				row.base_taxable_total = flt(row.base_taxable_total, taxable_precision)
				row.retail_price = flt(row.retail_price, taxable_precision) or None
				self.invoices.append(row)

	def get_tax_field(self, account_head):
		tax_field = ""
		if account_head == self.filters.sales_tax_account:
			tax_field = "sales_tax"
		elif account_head == self.filters.extra_tax_account:
			tax_field = "extra_tax"
		elif account_head == self.filters.further_tax_account:
			tax_field = "further_tax"

		return tax_field


def get_row_hscode_field():
	# HS code set on the row, where the row has the field
	if frappe.get_meta("Sales Invoice Item").has_field("customs_tariff_number"):
		return ", i.customs_tariff_number"

	return ""


def get_hscode(item, customer, company, cache):
	"""An invoice row's own HS code, else its Item's, Item Group's or default rules', as transactions get it"""
	if item.get("customs_tariff_number"):
		return item.customs_tariff_number
	if not item.item_code:
		return None

	# Item default rules can depend on the customer
	key = (item.item_code, customer)
	if key not in cache:
		cache[key] = get_customs_tariff_number(
			frappe.get_cached_doc("Item", item.item_code),
			frappe._dict({"doctype": "Sales Invoice", "company": company, "customer": customer}),
		) or None

	return cache[key]


def get_item_tax_rate(tax, item_tax_rates):
	"""The item's rate for a tax, or None for amounts not charged at a rate"""
	if tax.charge_type in ("Actual", "Weighted Distribution"):
		return None

	return flt(item_tax_rates.get(tax.account_head, tax.rate))


def execute(filters=None):
	args = {
		"party_type": "Customer",
		"naming_by": ["Selling Settings", "cust_master_name"],
	}
	return FBRInvoiceWiseTaxes(filters).run(args)
