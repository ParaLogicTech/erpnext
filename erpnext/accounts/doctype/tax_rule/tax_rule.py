# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import functools

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cstr, getdate
from frappe.utils.nestedset import get_root_of

from erpnext.setup.doctype.customer_group.customer_group import get_parent_customer_groups


class IncorrectCustomerGroup(frappe.ValidationError):
	pass


class IncorrectSupplierType(frappe.ValidationError):
	pass


class ConflictingTaxRule(frappe.ValidationError):
	pass


class TaxRule(Document):
	def __setup__(self):
		self.flags.ignore_these_exceptions_in_test = [ConflictingTaxRule]

	def validate(self):
		self.validate_tax_template()
		self.validate_date()
		self.validate_filters()
		self.set_title()

	def set_title(self):
		if self.tax_type == "Sales":
			self.title = self.sales_tax_template
		elif self.tax_type == "Purchase":
			self.title = self.purchase_tax_template

	def validate_tax_template(self):
		if self.tax_type == "Sales":
			self.purchase_tax_template = self.supplier = self.supplier_group = None
			if self.customer:
				self.customer_group = None

		else:
			self.sales_tax_template = self.customer = self.customer_group = None
			if self.supplier:
				self.supplier_group = None

		if not (self.sales_tax_template or self.purchase_tax_template):
			frappe.throw(_("Tax Template is mandatory."))

	def validate_date(self):
		if self.from_date and self.to_date and self.from_date > self.to_date:
			frappe.throw(_("From Date cannot be greater than To Date"))

	def validate_filters(self):
		if self.customer_group and self.customer_group == get_root_of("Customer Group"):
			self.customer_group = None
		if self.supplier_group and self.supplier_group == get_root_of("Supplier Group"):
			self.supplier_group = None

		filters = {
			"tax_type": self.tax_type,
			"customer": self.customer,
			"customer_group": self.customer_group,
			"supplier": self.supplier,
			"supplier_group": self.supplier_group,
			"item": self.item,
			"item_group": self.item_group,
			"billing_city": self.billing_city,
			"billing_county": self.billing_county,
			"billing_state": self.billing_state,
			"billing_zipcode": self.billing_zipcode,
			"billing_country": self.billing_country,
			"shipping_city": self.shipping_city,
			"shipping_county": self.shipping_county,
			"shipping_state": self.shipping_state,
			"shipping_zipcode":	self.shipping_zipcode,
			"shipping_country":	self.shipping_country,
			"tax_category": self.tax_category,
			"tax_status": self.tax_status,
			"transaction_type":	self.transaction_type,
			"cost_center": self.cost_center,
			"tax_id": self.tax_id,
			"tax_cnic": self.tax_cnic,
			"tax_strn": self.tax_strn,
			"has_stin": self.has_stin,
			"company": self.company,
		}

		conds = ""
		for d in filters:
			if conds:
				conds += " and "
			conds += """ifnull({0}, '') = {1}""".format(d, frappe.db.escape(cstr(filters[d])))

		if self.from_date and self.to_date:
			conds += """ and ((from_date > %(from_date)s and from_date < %(to_date)s) or
					(to_date > %(from_date)s and to_date < %(to_date)s) or
					(%(from_date)s > from_date and %(from_date)s < to_date) or
					(%(from_date)s = from_date and %(to_date)s = to_date))"""

		elif self.from_date and not self.to_date:
			conds += " and to_date > %(from_date)s"

		elif self.to_date and not self.from_date:
			conds += " and from_date < %(to_date)s"

		tax_rule = frappe.db.sql("""
			select name, priority
			from `tabTax Rule`
			where {0} and name != %(name)s
		""".format(conds), {"from_date": self.from_date, "to_date": self.to_date, "name": self.name}, as_dict=1)

		if tax_rule:
			if tax_rule[0].priority == self.priority:
				frappe.throw(_("Tax Rule Conflicts with {0}".format(tax_rule[0].name)), ConflictingTaxRule)


@frappe.whitelist()
def get_party_details_for_form(
	party: str | None,
	party_type: str | None,
	args: dict | None = None,
):
	# The Tax Rule form fills in a party's address area and tax status, which other users shouldn't look up
	if not frappe.has_permission("Tax Rule", "create") and not frappe.has_permission("Tax Rule", "write"):
		raise frappe.PermissionError

	return get_party_details(party=party, party_type=party_type, args=args)


def get_party_details(party: str | None, party_type: str | None, args: dict | None = None):
	from crm.crm.utils import get_primary_address

	out = frappe._dict()
	billing_address, shipping_address = None, None

	if args:
		if args.get("billing_address"):
			billing_address = frappe.get_doc("Address", args.get("billing_address"))
		if args.get("shipping_address"):
			shipping_address = frappe.get_doc("Address", args.get("shipping_address"))

	elif party_type and party:
		billing_address_name = get_primary_address(party_type, party)
		shipping_address_name = get_primary_address(party_type, party, shipping_address=True)
		if billing_address_name:
			billing_address = frappe.get_doc("Address", billing_address_name)
		if shipping_address_name:
			shipping_address = frappe.get_doc("Address", shipping_address_name)

	if billing_address:
		out["billing_city"] = billing_address.city
		out["billing_county"] = billing_address.county
		out["billing_state"] = billing_address.state
		out["billing_zipcode"] = billing_address.pincode
		out["billing_country"] = billing_address.country

	if shipping_address:
		out["shipping_city"] = shipping_address.city
		out["shipping_county"] = shipping_address.county
		out["shipping_state"] = shipping_address.state
		out["shipping_zipcode"] = shipping_address.pincode
		out["shipping_country"] = shipping_address.country

	if frappe.get_meta(party_type).has_field("tax_status"):
		out.tax_status = frappe.get_cached_value(party_type, party, "tax_status")

	return out


def get_tax_template(posting_date, args):
	"""Get matching tax rule"""
	args = frappe._dict(args)
	posting_date = getdate(posting_date)

	if args.get("customer") and args.get("company"):
		customer_tax_template = frappe.get_cached_value("Customer", args.get("customer"), "taxes_and_charges_template")
		if customer_tax_template:
			tax_template_company = frappe.get_cached_value("Sales Taxes and Charges Template", customer_tax_template, "company")
			if customer_tax_template and tax_template_company == args.get("company"):
				return customer_tax_template

	conditions = ["(from_date is null or from_date <= '{0}') and (to_date is null or to_date >= '{0}')".format(posting_date)]

	# the keys go into the query as column names, and set_taxes builds one from the party type it's given
	tax_rule_meta = frappe.get_meta("Tax Rule")
	for key in args:
		if not tax_rule_meta.has_field(key):
			frappe.throw(_("Invalid Tax Rule field {0}").format(key))

	for key, value in args.items():
		if key == "customer_group":
			if not value:
				value = get_root_of("Customer Group")
			customer_group_condition = get_customer_group_condition(value)
			conditions.append("ifnull({0}, '') in ('', {1})".format(key, customer_group_condition))
		else:
			conditions.append("ifnull({0}, '') in ('', {1})".format(key, frappe.db.escape(cstr(value))))

	tax_rule = frappe.db.sql("""
		select *
		from `tabTax Rule`
		where {0}
	""".format(" and ".join(conditions)), as_dict=True)

	if not tax_rule:
		return None

	for rule in tax_rule:
		rule.no_of_keys_matched = 0
		for key in args:
			if rule.get(key):
				rule.no_of_keys_matched += 1

	def cmp(a, b):
		# reference: https://docs.python.org/3.0/whatsnew/3.0.html#ordering-comparisons
		return int(a > b) - int(a < b)

	rule = sorted(tax_rule, key=functools.cmp_to_key(
		lambda b, a: cmp(a.no_of_keys_matched, b.no_of_keys_matched) or cmp(a.priority, b.priority),
	))[0]

	tax_template = rule.sales_tax_template or rule.purchase_tax_template
	doctype = "{0} Taxes and Charges Template".format(rule.tax_type)

	if frappe.get_cached_value(doctype, tax_template, "disabled") == 1:
		return None

	return tax_template


def get_customer_group_condition(customer_group):
	condition = ""
	customer_groups = ["%s" % (frappe.db.escape(d.name)) for d in get_parent_customer_groups(customer_group)]
	if customer_groups:
		condition = ",".join(["%s"] * len(customer_groups)) % (tuple(customer_groups))

	return condition
