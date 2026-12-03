# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# MIT License. See license.txt

# For license information, please see license.txt

import copy
import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, getdate

from erpnext.permissions import check_is_system_user
from erpnext.stock.doctype.item.item import convert_item_uom_for

apply_on_dict = {
	"Item Code": "items",
	"Item Group": "item_groups",
	"Brand": "brands",
}

other_fields = ["other_item_code", "other_item_group", "other_brand"]


class PricingRule(Document):
	def validate(self):
		self.validate_mandatory()
		self.validate_duplicate_apply_on()
		self.validate_applicable_for_selling_or_buying()
		self.validate_min_max_amt()
		self.validate_min_max_qty()
		self.cleanup_fields_value()
		self.validate_rate_or_discount()
		self.validate_max_discount()
		self.validate_price_list_with_currency()
		self.validate_dates()

		if not self.margin_type:
			self.margin_rate_or_amount = 0.0

	def validate_duplicate_apply_on(self):
		field = apply_on_dict.get(self.apply_on)
		if not field:
			return False

		values = [d.get(frappe.scrub(self.apply_on)) for d in self.get(field)]

		if len(values) != len(set(values)):
			frappe.throw(_("Duplicate {0} found in the table").format(self.apply_on))

	def validate_mandatory(self):
		for apply_on, field in apply_on_dict.items():
			if self.apply_on == apply_on and len(self.get(field) or []) < 1:
				frappe.throw(_("{0} is not added in the table").format(apply_on), frappe.MandatoryError)

		tocheck = frappe.scrub(self.get("applicable_for", ""))
		if tocheck and not self.get(tocheck):
			frappe.throw(_("{0} is required").format(self.meta.get_label(tocheck)), frappe.MandatoryError)

		if self.apply_rule_on_other:
			o_field = "other_" + frappe.scrub(self.apply_rule_on_other)
			if not self.get(o_field) and o_field in other_fields:
				frappe.throw(_("For the 'Apply Rule On Other' condition the field {0} is mandatory")
					.format(frappe.bold(self.apply_rule_on_other)))

		if self.price_or_product_discount == "Price" and not self.rate_or_discount:
			frappe.throw(_("Rate or Discount is required for the price discount."), frappe.MandatoryError)

	def validate_applicable_for_selling_or_buying(self):
		if not self.selling and not self.buying:
			frappe.throw(_("Atleast one of the Selling or Buying must be selected"))

		if not self.selling and self.applicable_for in ["Customer", "Customer Group",
				"Territory", "Sales Partner", "Campaign"]:
			frappe.throw(_("Selling must be checked, if Applicable For is selected as {0}")
				.format(self.applicable_for))

		if not self.buying and self.applicable_for in ["Supplier", "Supplier Group"]:
			frappe.throw(_("Buying must be checked, if Applicable For is selected as {0}")
				.format(self.applicable_for))

	def validate_min_max_qty(self):
		if self.min_qty and self.max_qty and flt(self.min_qty) > flt(self.max_qty):
			frappe.throw(_("Min Qty can not be greater than Max Qty"))

	def validate_min_max_amt(self):
		if self.min_amt and self.max_amt and flt(self.min_amt) > flt(self.max_amt):
			frappe.throw(_("Min Amt can not be greater than Max Amt"))

	def cleanup_fields_value(self):
		for logic_field in ["apply_on", "applicable_for", "rate_or_discount"]:
			fieldname = frappe.scrub(self.get(logic_field) or "")

			# reset all values except for the logic field
			options = (self.meta.get_options(logic_field) or "").split("\n")
			for f in options:
				if not f:
					continue

				scrubbed_f = frappe.scrub(f)

				if logic_field == "apply_on":
					apply_on_f = apply_on_dict.get(f, f)
				else:
					apply_on_f = scrubbed_f

				if scrubbed_f != fieldname:
					self.set(apply_on_f, None)

		if self.mixed_conditions or self.apply_on == "Transaction" or self.price_or_product_discount != "Product":
			self.same_item = 0
		if not self.mixed_conditions or self.apply_on == "Transaction" or self.price_or_product_discount != "Product":
			self.mix_and_match = 0
		if self.same_item or self.mix_and_match:
			self.free_item = None

		apply_rule_on_other = frappe.scrub(self.apply_rule_on_other or "")

		cleanup_other_fields = (other_fields if not apply_rule_on_other
			else [o_field for o_field in other_fields if o_field != "other_" + apply_rule_on_other])

		for other_field in cleanup_other_fields:
			self.set(other_field, None)

	def validate_rate_or_discount(self):
		for field in ["Rate"]:
			if flt(self.get(frappe.scrub(field))) < 0:
				frappe.throw(_("{0} can not be negative").format(field))

		if self.price_or_product_discount == "Product":
			if not self.free_item and not self.mixed_conditions and self.apply_on != "Transaction":
				self.same_item = 1

			if not self.free_item and not self.same_item and not self.mix_and_match:
				frappe.throw(_("Free Item Code is not selected"))

	def validate_max_discount(self):
		if self.rate_or_discount == "Discount Percentage" and self.get("items"):
			for d in self.items:
				max_discount = frappe.get_cached_value("Item", d.item_code, "max_discount")
				if max_discount and flt(self.discount_percentage) > flt(max_discount):
					frappe.throw(_("Max discount allowed for item: {0} is {1}%").format(d.item_code, max_discount))

	def validate_price_list_with_currency(self):
		if self.rate_or_discount in ("Rate", "Price List Rate"):
			self.for_price_list = None

		if self.rate_or_discount == "Price List Rate":
			if not self.from_price_list:
				frappe.throw(_("'From Price List' is mandatory for Price List Rate rule"))
		else:
			self.from_price_list = None

		price_list = self.from_price_list or self.for_price_list

		if self.currency and price_list:
			price_list_currency = frappe.db.get_value("Price List", price_list, "currency")
			if self.currency != price_list_currency:
				frappe.throw(_("Currency should be same as Price List Currency: {0}").format(price_list_currency))

	def validate_dates(self):
		if self.is_cumulative and not (self.valid_from and self.valid_upto):
			frappe.throw(_("Valid from and valid upto fields are mandatory for the cumulative"))

		if self.valid_from and self.valid_upto and getdate(self.valid_from) > getdate(self.valid_upto):
			frappe.throw(_("Valid from date must be less than valid upto date"))


@frappe.whitelist()
def apply_pricing_rule(args: str | dict, doc: str | dict | Document | None = None, ignore_permissions: bool = False):
	"""
		args = {
			"items": [{"doctype": "", "name": "", "item_code": "", "brand": "", "item_group": ""}, ...],
			"customer": "something",
			"customer_group": "something",
			"territory": "something",
			"supplier": "something",
			"supplier_group": "something",
			"currency": "something",
			"conversion_rate": "something",
			"price_list": "something",
			"plc_conversion_rate": "something",
			"company": "something",
			"transaction_date": "something",
			"campaign": "something",
			"sales_partner": "something",
			"ignore_pricing_rule": "something"
		}
	"""

	if not ignore_permissions:
		check_is_system_user()

	from erpnext.stock.get_item_details import process_args

	if isinstance(args, str):
		args = json.loads(args)

	args = frappe._dict(args)
	out = []

	if args.get("doctype") == "Material Request":
		return out

	item_list = args.get("items")
	args.pop("items")

	set_serial_nos_based_on_fifo = frappe.get_cached_value("Stock Settings", None,
		"automatically_set_serial_nos_based_on_fifo")

	for item in item_list:
		args_copy = copy.deepcopy(args)
		args_copy.update(item)
		args_copy = process_args(args_copy)
		args_copy["stock_qty"] = flt(flt(args_copy.get("qty")) * flt(args_copy.get("conversion_factor") or 1), 6)

		data = get_pricing_rule_for_item(args_copy, item.get("price_list_rate"), doc=doc)
		out.append(data)
		if not item.get("serial_no") and set_serial_nos_based_on_fifo and not args.get("is_return"):
			data.update(get_serial_no_for_item(
				doctype=args_copy.doctype,
				name=args_copy.name,
				parenttype=args_copy.parenttype,
				item_code=args_copy.item_code,
				warehouse=args_copy.warehouse,
				stock_qty=args_copy.stock_qty,
				batch_no=args_copy.batch_no,
				serial_no=args_copy.serial_no,
				update_stock=args_copy.update_stock,
			))

	return out


def get_serial_no_for_item(
	doctype,
	name,
	parenttype,
	item_code,
	warehouse,
	stock_qty,
	batch_no=None,
	serial_no=None,
	update_stock=None,
):
	from erpnext.stock.get_item_details import get_serial_no

	item_details = frappe._dict({
		"doctype": doctype,
		"name": name,
		"serial_no": serial_no,
	})
	if parenttype in ("Sales Invoice", "Delivery Note") and flt(stock_qty) > 0:
		item_details.serial_no = get_serial_no(frappe._dict({
			"doctype": doctype,
			"update_stock": update_stock,
			"item_code": item_code,
			"warehouse": warehouse,
			"stock_qty": stock_qty,
			"batch_no": batch_no,
		}), ignore_permissions=True)
	return item_details


def get_pricing_rule_for_item(args, price_list_rate=None, doc=None, for_validate=False):
	from erpnext.accounts.doctype.pricing_rule.utils import (
		get_applied_pricing_rules,
		get_pricing_rules,
		get_pricing_rules_str,
		validate_pricing_rule_based_on_other_item,
		validate_pricing_rule_based_on_qty_amount,
		validate_pricing_rule_validity,
	)

	if isinstance(doc, str):
		doc = json.loads(doc)
	if doc:
		doc = frappe.get_doc(doc)

	if args.get("parenttype") == "Material Request":
		return {}

	item_details = frappe._dict({
		"doctype": args.doctype,
		"name": args.name,
		"parent": args.parent,
		"parenttype": args.parenttype,
		"child_docname": args.get("child_docname"),
		"discount_percentage_on_rate": [],
		"discount_amount_on_rate": [],
		"is_free_item": cint(args.get("is_free_item")),
	})

	update_args_for_pricing_rule(args)

	# Remove pricing rules if ignore pricing rules, except for prevent_ignore_pricing_rule
	if args.ignore_pricing_rule or not args.item_code:
		if args.get("pricing_rules"):
			remove_pricing_rules_for_item(
				args.get("pricing_rules"),
				item_details,
				item_code=args.get("item_code"),
				is_free_item=args.get("is_free_item"),
			)
			args["pricing_rules"] = item_details.pricing_rules

	pricing_rules = []
	if for_validate and args.get("pricing_rules"):
		pricing_rules = get_applied_pricing_rules(args.get("pricing_rules"))

	# Remove already applied invalid pricing rules
	removed_invalid_rule = False
	for pricing_rule in pricing_rules:
		pricing_rule = frappe.get_cached_doc("Pricing Rule", pricing_rule)
		if not validate_pricing_rule_validity(pricing_rule, args, doc=doc):
			remove_pricing_rules_for_item(
				args.get("pricing_rules"),
				item_details,
				item_code=args.get("item_code"),
				price_list_rate=price_list_rate,
				is_free_item=args.get("is_free_item"),
				to_remove=pricing_rule.name,
				force=True,
			)
			args["pricing_rules"] = item_details.pricing_rules
			removed_invalid_rule = True

	# Do not load pricing rules for free item
	if args.get("is_free_item"):
		item_details.pricing_rules = args.get("pricing_rules")
		pricing_rules = get_applied_pricing_rules(args.get("pricing_rules"))
		update_mix_and_match_pricing_rules_list(doc, pricing_rules)
		return item_details

	# Get pricing rules
	if not for_validate or not pricing_rules or removed_invalid_rule:
		pricing_rules = get_pricing_rules(args, doc)

	rules = []
	for pricing_rule in reversed(pricing_rules):
		if not pricing_rule:
			continue

		if isinstance(pricing_rule, str):
			pricing_rule = frappe.get_cached_doc("Pricing Rule", pricing_rule)

		# Ignore Suggestion
		if pricing_rule.get("suggestion"):
			continue

		# Apply Rule on Other details
		if (
			pricing_rule.get("apply_rule_on_other_items")
			and (
				(pricing_rule.mixed_conditions and pricing_rule.price_or_product_discount == "Price")
				or pricing_rule.apply_rule_on_other
			)
		):
			item_details.update({
				"apply_rule_on_other_items": json.dumps(pricing_rule.apply_rule_on_other_items or []),
				"apply_rule_on": (
					frappe.scrub(pricing_rule.apply_rule_on_other)
					if pricing_rule.apply_rule_on_other else
					frappe.scrub(pricing_rule.get("apply_on"))
				),
			})

		# Remove Main Item for pricing rule applies to other items
		if not validate_pricing_rule_based_on_other_item(pricing_rule, args, doc=doc):
			continue
		if pricing_rule.mixed_conditions and not validate_pricing_rule_based_on_qty_amount(pricing_rule, args, doc=doc):
			continue

		item_details.validate_applied_rule = pricing_rule.get("validate_applied_rule", 0)
		item_details.do_not_force_pricing_rule = pricing_rule.get("do_not_force_pricing_rule", 0)
		item_details.price_or_product_discount = pricing_rule.get("price_or_product_discount")

		# Pricing Rule Details
		rules.append(get_pricing_rule_details(args, pricing_rule))
		if pricing_rule.get("claim_customer"):
			item_details.claim_customer = pricing_rule.get("claim_customer")

		# Apply
		if (
			pricing_rule.price_or_product_discount == "Product"
			and pricing_rule.mixed_conditions
			and pricing_rule.mix_and_match
		):
			update_mix_and_match_pricing_rules_list(doc, [pricing_rule.name])

		if not pricing_rule.validate_applied_rule:
			if pricing_rule.price_or_product_discount == "Price":
				apply_price_discount_rule(pricing_rule, item_details, args)
			elif pricing_rule.price_or_product_discount == "Product":
				apply_product_discount_rule(pricing_rule, item_details, args, doc=doc, for_validate=for_validate)

	item_details.has_pricing_rule = 1 if rules else 0
	item_details.pricing_rules = get_pricing_rules_str([d.pricing_rule for d in reversed(rules)])

	if args.get("pricing_rules") and not rules:
		remove_pricing_rules_for_item(
			args.get("pricing_rules"),
			item_details,
			item_code=args.get("item_code"),
			price_list_rate=price_list_rate,
			is_free_item=args.get("is_free_item"),
			force=True,
		)

	return item_details


def update_args_for_pricing_rule(args):
	if args.get("bill_to"):
		args.customer = args.bill_to

	if not args.get("customer") and args.get("quotation_to") == "Customer" and args.get("party_name"):
		args.customer = args.party_name

	if not args.variant_of:
		args.variant_of = frappe.get_cached_value("Item", args.item_code, "variant_of")
	if not args.item_group:
		args.item_group = frappe.get_cached_value("Item", args.item_code, "item_group")
	if not args.brand:
		args.brand = frappe.get_cached_value("Item", args.item_code, "brand")

	if args.selling_or_buying == "selling":
		if args.customer:
			if not args.customer_group:
				args.customer_group = frappe.get_cached_value("Customer", args.customer, "customer_group")
			if not args.territory:
				args.territory = frappe.get_cached_value("Customer", args.customer, "territory")

		args.supplier = args.supplier_group = None

	elif args.supplier:
		if not args.supplier_group:
			args.supplier_group = frappe.get_cached_value("Supplier", args.supplier, "supplier_group")

		args.customer = args.customer_group = args.territory = None

	if args.applies_to_item:
		args.applies_to_item_group = frappe.get_cached_value("Item", args.applies_to_item, "item_group")
		args.applies_to_item_brand = frappe.get_cached_value("Item", args.applies_to_item, "brand")
		args.applies_to_variant_of = frappe.get_cached_value("Item", args.applies_to_item, "variant_of")

	if not args.price_list:
		args.price_list = None


def get_pricing_rule_details(args, pricing_rule):
	return frappe._dict({
		"pricing_rule": pricing_rule.name,
		"rate_or_discount": pricing_rule.rate_or_discount,
		"margin_type": pricing_rule.margin_type,
		"item_code": args.get("item_code"),
		"child_docname": args.get("child_docname"),
		"claim_customer": pricing_rule.claim_customer,
	})


def apply_price_discount_rule(pricing_rule, item_details, args):
	item_details.pricing_rule_for = pricing_rule.rate_or_discount

	if (pricing_rule.margin_type == "Amount" and pricing_rule.currency == args.currency) or (pricing_rule.margin_type == "Percentage"):
		item_details.margin_type = pricing_rule.margin_type
		item_details.margin_rate_or_amount = pricing_rule.margin_rate_or_amount

		if pricing_rule.margin_type == "Amount" and args.item_code and args.uom:
			item_details.margin_rate_or_amount = convert_item_uom_for(item_details.margin_rate_or_amount, args.item_code,
				args.stock_uom, args.uom, conversion_factor=args.conversion_factor, is_rate=True)
	elif pricing_rule.margin_type:
		item_details.margin_rate_or_amount = 0.0

	if pricing_rule.rate_or_discount == "Rate":
		pricing_rule_rate = convert_item_uom_for(pricing_rule.rate, args.item_code,
			args.stock_uom, args.uom, conversion_factor=args.conversion_factor, is_rate=True)
		if pricing_rule.currency != args.currency:
			pricing_rule_rate = pricing_rule_rate / (args.conversion_rate or 1)

		item_details.update({
			"price_list_rate": pricing_rule_rate,
			"discount_percentage": 0.0,
		})

	elif pricing_rule.rate_or_discount == "Price List Rate":
		from erpnext.stock.get_item_details import get_price_list_rate_for
		pricing_rule_rate = flt(get_price_list_rate_for(
			args.item_code,
			pricing_rule.from_price_list,
			frappe._dict({
				"item_code": args.item_code,
				"price_list": args.from_price_list,
				"uom": args.uom,
				"stock_uom": args.stock_uom,
				"conversion_factor": args.conversion_factor,
				"transaction_date": args.get("transaction_date") or args.get("posting_date"),
			})))

		if pricing_rule.currency != args.currency:
			pricing_rule_rate = pricing_rule_rate / (args.conversion_rate or 1)

		item_details.update({
			"price_list_rate": pricing_rule_rate,
		})

	elif pricing_rule.rate_or_discount in ("Valuation Rate", "Last Purchase Rate", "Higher of Valuation / Last Purchase Rate"):
		from erpnext.stock.get_item_details import get_last_purchase_rate
		from erpnext.stock.stock_ledger import get_valuation_rate

		last_purchase_rate = 0
		valuation_rate = 0

		if pricing_rule.rate_or_discount in ("Last Purchase Rate", "Higher of Valuation / Last Purchase Rate"):
			last_purchase_rate = flt(get_last_purchase_rate(
				args.item_code,
				warehouse=args.warehouse,
				fallback_global_last_purchase_rate=False,
			))

		if pricing_rule.rate_or_discount in ("Valuation Rate", "Higher of Valuation / Last Purchase Rate") or not last_purchase_rate:
			valuation_rate = flt(get_valuation_rate(
				args.item_code,
				args.warehouse,
				voucher_type=args.doctype,
				voucher_no=args.name,
				raise_error_if_no_rate=False,
			))

		if pricing_rule.rate_or_discount == "Higher of Valuation / Last Purchase Rate":
			pricing_rule_rate = max(last_purchase_rate, valuation_rate)
		elif pricing_rule.rate_or_discount == "Last Purchase Rate":
			pricing_rule_rate = last_purchase_rate or valuation_rate
		else:  # Valuation Rate
			pricing_rule_rate = valuation_rate

		pricing_rule_rate = convert_item_uom_for(pricing_rule_rate, args.item_code,
			args.stock_uom, args.uom, conversion_factor=args.conversion_factor, is_rate=True)

		if pricing_rule.currency != args.currency:
			pricing_rule_rate = pricing_rule_rate / (args.conversion_rate or 1)

		item_details.update({
			"price_list_rate": pricing_rule_rate,
		})

	if (
		pricing_rule.rate_or_discount in ("Price List Rate", "Rate", "Valuation Rate", "Last Purchase Rate", "Higher of Valuation / Last Purchase Rate")
		and pricing_rule.include_margin_in_price_list_rate
		and item_details.margin_type
		and item_details.margin_rate_or_amount
	):
		if item_details.margin_type == "Percentage":
			margin_amount = flt(item_details.price_list_rate) * flt(item_details.margin_rate_or_amount) / 100
			item_details.price_list_rate += margin_amount
			item_details.price_list_rate = flt(item_details.price_list_rate, 9)
			item_details.margin_rate_or_amount = 0
		else:
			item_details.price_list_rate += flt(item_details.margin_rate_or_amount)
			item_details.margin_rate_or_amount = 0

		del item_details["margin_type"]

	for apply_on in ["Discount Amount", "Discount Percentage"]:
		if pricing_rule.rate_or_discount != apply_on:
			continue

		field = frappe.scrub(apply_on)
		if pricing_rule.apply_discount_on_rate:
			discount_field = "{0}_on_rate".format(field)
			item_details[discount_field].append(pricing_rule.get(field, 0))
		else:
			if field not in item_details:
				item_details.setdefault(field, 0)

			rule_value = pricing_rule.get(field, 0) if pricing_rule else args.get(field, 0)
			if apply_on == "Discount Amount" and args.item_code and args.uom:
				rule_value = convert_item_uom_for(rule_value, args.item_code,
					args.stock_uom, args.uom, conversion_factor=args.conversion_factor, is_rate=True)

			item_details[field] += rule_value
			if field == "discount_percentage":
				item_details[field] = min(100, item_details[field])

			if apply_on == "Discount Percentage":
				item_details["discount_amount"] = 0


def apply_product_discount_rule(
	pricing_rule,
	main_item_details,
	main_item_args=None,
	doc=None,
	for_validate=False,
):
	from erpnext.accounts.doctype.pricing_rule.utils import get_product_discount_rule

	if pricing_rule.mixed_conditions and pricing_rule.mix_and_match:
		main_item_details.mix_and_match_pricing_rule = pricing_rule.name
		return

	main_item_details.free_item_data = get_product_discount_rule(
		pricing_rule,
		main_item_details,
		main_item_args,
		doc,
		for_validate,
	)


def update_mix_and_match_pricing_rules_list(doc, pricing_rules):
	if not doc:
		return

	mix_and_match_pricing_rules = []
	for pricing_rule in pricing_rules:
		try:
			pr_doc = frappe.get_cached_doc("Pricing Rule", pricing_rule)
			if pr_doc.price_or_product_discount == "Product" and pr_doc.mixed_conditions and pr_doc.mix_and_match:
				mix_and_match_pricing_rules.append(pricing_rule)
		except frappe.DoesNotExistError:
			pass

	if mix_and_match_pricing_rules:
		if not doc.get("mix_and_match_pricing_rules"):
			doc.mix_and_match_pricing_rules = []
		for pricing_rule in mix_and_match_pricing_rules:
			if pricing_rule not in doc.mix_and_match_pricing_rules:
				doc.mix_and_match_pricing_rules.append(pricing_rule)


def set_discount_amount(rate, item_details):
	for field in ["discount_percentage_on_rate", "discount_amount_on_rate"]:
		for d in item_details.get(field):
			dis_amount = (rate * d / 100
				if field == "discount_percentage_on_rate" else d)
			rate -= dis_amount
			item_details.rate = rate


def remove_pricing_rules(item_list: str | list):
	if isinstance(item_list, str):
		item_list = json.loads(item_list)

	out = []
	for item_details in item_list:
		item_details = frappe._dict(item_details)
		if item_details.get("pricing_rules"):
			out.append(remove_pricing_rules_for_item(
				item_details.get("pricing_rules"),
				item_details,
				item_code=item_details.item_code,
				price_list_rate=item_details.price_list_rate,
			))

	return out


def remove_pricing_rules_for_item(
	pricing_rules,
	item_details,
	item_code=None,
	price_list_rate=None,
	is_free_item=False,
	force=False,
	to_remove=None,
):
	from erpnext.accounts.doctype.pricing_rule.utils import get_applied_pricing_rules, get_pricing_rules_str

	applied_pricing_rules = get_applied_pricing_rules(pricing_rules)
	keep_pricing_rules = []

	for d in applied_pricing_rules:
		if not d or not frappe.db.exists("Pricing Rule", d):
			continue
		if to_remove and d != to_remove:
			keep_pricing_rules.append(d)
			continue

		pricing_rule = frappe.get_cached_doc("Pricing Rule", d)

		if pricing_rule.prevent_ignore_pricing_rule and not force:
			keep_pricing_rules.append(pricing_rule.name)
			continue

		# Keep pricing rule in str so client / backend can find the row to remove
		if (
			is_free_item
			and pricing_rule.price_or_product_discount == "Product"
			and not pricing_rule.mix_and_match
			and not force
		):
			keep_pricing_rules.append(pricing_rule.name)

		remove_one_pricing_rule_for_item(
			pricing_rule,
			item_details,
			item_code=item_code,
			price_list_rate=price_list_rate,
			is_free_item=is_free_item,
		)

	item_details.pricing_rules = get_pricing_rules_str(keep_pricing_rules)

	return item_details


def remove_one_pricing_rule_for_item(
	pricing_rule,
	item_details,
	item_code=None,
	price_list_rate=None,
	is_free_item=False,
):
	item_details.price_or_product_discount = pricing_rule.get("price_or_product_discount")

	if pricing_rule.price_or_product_discount == "Price":
		item_details.pricing_rule_for = pricing_rule.rate_or_discount

		if pricing_rule.rate_or_discount in ("Discount Percentage", "Discount Amount"):
			item_details.discount_percentage = 0.0
			item_details.discount_amount = 0.0
			item_details.pricing_rule_removed = True

		if pricing_rule.rate_or_discount == "Rate" and flt(price_list_rate):
			item_details.price_list_rate = flt(price_list_rate)
			item_details.pricing_rule_removed = True

		if (
			pricing_rule.margin_type in ("Percentage", "Amount")
			and pricing_rule.margin_rate_or_amount
			and pricing_rule.rate_or_discount not in ("Valuation Rate", "Last Purchase Rate", "Higher of Valuation / Last Purchase Rate", "Price List Rate")
		):
			item_details.margin_rate_or_amount = 0.0
			item_details.pricing_rule_removed = True

	elif pricing_rule.price_or_product_discount == "Product":
		if pricing_rule.mixed_conditions and pricing_rule.mix_and_match:
			if is_free_item:
				item_details.discount_percentage = 0.0
				item_details.discount_amount = 0.0
				item_details.is_free_item = 0
				item_details.pricing_rule_removed = True
		else:
			item_details.remove_free_item = item_code if pricing_rule.get("same_item") else pricing_rule.get("free_item")
			item_details.free_item_pricing_rule = pricing_rule.name


@frappe.whitelist()
def make_pricing_rule(doctype: str, docname: str):
	doc = frappe.new_doc("Pricing Rule")
	doc.applicable_for = doctype
	doc.set(frappe.scrub(doctype), docname)
	doc.selling = 1 if doctype == "Customer" else 0
	doc.buying = 1 if doctype == "Supplier" else 0

	return doc


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_item_uoms(doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None):
	items = [filters.get("value")]
	if filters.get("apply_on") != "Item Code":
		field = frappe.scrub(filters.get("apply_on"))
		items = [d.name for d in frappe.db.get_all("Item", filters={field: filters.get("value")})]

	return frappe.get_all("UOM Conversion Detail", filters={
			"parent": ("in", items),
			"uom": ("like", "{0}%".format(txt)),
		}, fields=["distinct uom"], as_list=1)


def on_doctype_update():
	frappe.db.add_index("Pricing Rule", ["valid_from", "valid_upto"])
