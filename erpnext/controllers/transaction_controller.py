import json
import math
from collections import OrderedDict

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import (
	cint,
	clean_whitespace,
	cstr,
	flt,
	format_date,
	getdate,
	round_based_on_smallest_currency_fraction,
)

from erpnext.accounts.doctype.pricing_rule.utils import (
	apply_free_item_pricing_rule,
	apply_mix_and_match_product_discount_rules,
	apply_pricing_rule_on_transaction,
	get_applied_pricing_rules,
	get_product_discount_rule,
	remove_free_item_pricing_rules,
	update_pricing_rule_table,
)
from erpnext.controllers.sales_and_purchase_return import validate_return
from erpnext.controllers.stock_controller import StockController
from erpnext.controllers.taxes_and_totals import calculate_taxes_and_totals, get_itemised_tax_breakup_html
from erpnext.setup.utils import get_exchange_rate
from erpnext.stock.doctype.item.item import validate_item_carton_type
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from erpnext.stock.get_item_details import (
	get_applies_to_details,
	get_force_applies_to_fields,
	get_item_details,
)

tax_master_doctypes = ["Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"]


class TransactionController(StockController):
	selling_or_buying = None

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)

		self.force_party_fields = [
			"customer_name", "bill_to_name", "supplier_name",
			"customer_group", "supplier_group",
			"account_manager",
			"contact_display", "contact_mobile", "contact_phone", "contact_email",
			"address_display", "company_address_display",
			"customer_credit_limit", "customer_credit_balance", "customer_outstanding_amount",
			"previous_outstanding_amount",
			"tax_id", "tax_cnic", "tax_strn",
			"retail_price_list",
		]

		self.force_item_fields = [
			"item_group", "brand", "item_source",
			"stock_uom", "alt_uom", "alt_uom_size", "conversion_factor",
			"item_tax_rate", "pricing_rules", "allow_zero_valuation_rate",
			"is_stock_item", "is_fixed_asset", "has_batch_no", "has_serial_no", "is_vehicle",
			"claim_customer", "force_default_warehouse", "is_prepaid_deferred_revenue",
			"sales_commission_category", "commission_rate", "retail_rate",

			"pallet_type", "qty_per_carton", "carton_per_pallet",
			"tare_weight_per_carton", "tare_weight_per_pallet",

			"actual_qty", "actual_batch_qty", "projected_qty", "reserved_qty",
			"in_transit_qty", "avg_monthly_sales", "last_billed_rate",
		]

		self.merge_items_sum_fields = [
			"qty", "stock_qty", "alt_uom_qty", "net_weight", "gross_weight",
			"amount", "taxable_amount", "net_amount", "total_discount", "amount_before_discount",
			"item_taxes", "item_taxes_before_discount", "tax_inclusive_amount", "tax_inclusive_amount_before_discount",
			"amount_before_depreciation", "depreciation_amount", "underinsurance_amount",
		]

		self.merge_items_rate_fields = [
			("rate", "amount", "qty"),
			("taxable_rate", "taxable_amount", "qty"),
			("net_rate", "net_amount", "qty"),
			("discount_amount", "total_discount", "qty"),
			("price_list_rate", "amount_before_discount", "qty"),
			("tax_inclusive_rate", "tax_inclusive_amount", "qty"),
			("tax_inclusive_rate_before_discount", "tax_inclusive_amount_before_discount", "qty"),
			("net_weight_per_unit", "net_weight", "stock_qty"),
			("gross_weight_per_unit", "gross_weight", "stock_qty"),
			("alt_uom_rate", "amount", "stock_qty"),
		]

		self.print_total_fields_from_items = [
			("total_qty", "qty"),
			("total_alt_uom_qty", "alt_uom_qty"),
			("total_stock_qty", "stock_qty"),
			("total_net_weight", "net_weight"),
			("total_gross_weight", "gross_weight"),

			("total", "amount"),
			("tax_exclusive_total", "tax_exclusive_amount"),
			("retail_total", "retail_amount"),
			("net_total", "net_amount"),
			("taxable_total", "taxable_amount"),

			("total_discount", "total_discount"),
			("tax_exclusive_total_discount", "tax_exclusive_total_discount"),
			("total_before_discount", "amount_before_discount"),
			("tax_exclusive_total_before_discount", "tax_exclusive_amount_before_discount"),

			("total_before_depreciation", "amount_before_depreciation"),
			("tax_exclusive_total_before_depreciation", "tax_exclusive_amount_before_depreciation"),
			("total_depreciation", "depreciation_amount"),
			("tax_exclusive_total_depreciation", "tax_exclusive_depreciation_amount"),
			("total_underinsurance", "underinsurance_amount"),
			("tax_exclusive_total_underinsurance", "tax_exclusive_underinsurance_amount"),

			("grand_total", "tax_inclusive_amount"),
			("grand_total_before_discount", "tax_inclusive_amount_before_discount"),
			("total_taxes_and_charges", "item_taxes"),
			("total_taxes_and_charges_before_discount", "item_taxes_before_discount"),
		]

		self.force_applies_to_fields = get_force_applies_to_fields(self.doctype)

		frappe.utils.call_hook_method("transaction_controller_init", self)

	def onload(self):
		super().onload()
		self.set_onload("enable_dynamic_bundling", self.dynamic_bundling_enabled())

		if self.meta.has_field("other_charges_calculation"):
			self.set_onload("other_charges_calculation", get_itemised_tax_breakup_html(self))

	def before_print(self, print_settings=None):
		super().before_print(print_settings)

		if self.meta.has_field("set_warehouse"):
			self.set_warehouse_name = frappe.get_cached_value("Warehouse", self.set_warehouse, "warehouse_name")

		if self.meta.has_field("other_charges_calculation"):
			self.other_charges_calculation = get_itemised_tax_breakup_html(self)

		self.set_previous_document_reference_before_print()
		self.set_common_uom_before_print()
		self.set_pricing_rules_before_print()
		self.group_items_before_print()

	def validate(self):
		self.validate_qty_is_not_zero()
		super().validate()

		self.clean_item_names()

		if self.meta.get_field("currency"):
			self.validate_conversion_rate()
			self.before_calculate_taxes_and_totals()
			self.calculate_taxes_and_totals()
			self.validate_grand_total()
			validate_return(self)

		self.validate_payment_schedule()
		self.validate_enabled_taxes_and_charges()
		self.validate_tax_account_company()
		self.validate_transaction_type()
		self.validate_item_project_mandatory()

		if self.doctype != "Material Request":
			apply_pricing_rule_on_transaction(self)
			update_pricing_rule_table(self)

	def set_missing_values(self, for_validate=False):
		super().set_missing_values(for_validate=for_validate)
		self.set_project_reference_no()

	def postprocess_after_mapping(self, reset_taxes=False):
		self.run_method("set_party_account", force=True)
		self.run_method("set_missing_values")
		self.run_method("sort_items")

		if reset_taxes:
			self.run_method("reset_taxes_and_charges")
		else:
			self.run_method("set_taxes_and_charges")

		self.run_method("calculate_taxes_and_totals")

	def get_item_details_parent_args(self):
		parent_dict = frappe._dict()
		for fieldname in self.meta.get_valid_columns():
			parent_dict[fieldname] = self.get(fieldname)

		if "transaction_type" in parent_dict:
			parent_dict["transaction_type_name"] = parent_dict.pop("transaction_type")

		# party_name field used for customer in quotation
		if self.get("quotation_to") == "Customer" and parent_dict.get("party_name"):
			parent_dict.update({"customer": parent_dict.get("party_name")})

		return parent_dict

	def get_item_details_child_args(self, item, parent_dict):
		args = parent_dict.copy()
		args.update(item.as_dict())

		args["doctype"] = self.doctype
		args["name"] = self.name
		args["child_docname"] = item.name

		if not args.get("transaction_date"):
			args["transaction_date"] = args.get("posting_date")

		args["is_subcontracted"] = self.get("is_subcontracted")

		return args

	def set_missing_item_details(self, for_validate=False):
		if self.meta.has_field("items"):
			parent_dict = self.get_item_details_parent_args()
			for item in self.get("items"):
				self.set_missing_item_details_for_row(item, for_validate=for_validate, parent_dict=parent_dict)

			remove_free_item_pricing_rules(self)
			apply_mix_and_match_product_discount_rules(self)

		self.set_missing_applies_to_details()

	def set_missing_item_details_for_row(self, item, for_validate=False, skip_pricing_rules=False, parent_dict=None):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

		if not item.get("item_code"):
			return

		if not parent_dict:
			parent_dict = self.get_item_details_parent_args()

		args = self.get_item_details_child_args(item, parent_dict)
		item_details = get_item_details(args, self, for_validate=for_validate, overwrite_warehouse=False)

		for fieldname, value in item_details.items():
			if not item.meta.get_field(fieldname) or value is None:
				continue

			if item.get(fieldname) is None or fieldname in self.force_item_fields:
				item.set(fieldname, value)
			elif fieldname in [
				"cost_center",
				"customs_tariff_number",
				"net_weight_per_unit",
				"gross_weight_per_unit",
			] and not item.get(fieldname):
				item.set(fieldname, value)

		# auto serial no
		if item_details.get("serial_no") and item.meta.has_field("serial_no"):
			item_qty = abs(flt(item.get("qty"))) * flt(item.get("conversion_factor") or 1)
			if flt(item_qty, item.precision("qty")) != len(get_serial_nos(item.get("serial_no"))):
				item.set("serial_no", item_details.get("serial_no"))

		# Set Other Item Data in onload
		if item_details.get("apply_rule_on_other_items"):
			item.set_onload("apply_rule_on_other_items", item_details.get("apply_rule_on_other_items"))
			item.set_onload("apply_rule_on", item_details.get("apply_rule_on"))
		if item_details.get("free_item_data"):
			item.set_onload("free_item_data", item_details.get("free_item_data"))

		# price list rate and pricing rules
		if not skip_pricing_rules:
			if item_details.get("price_list_rate") is not None and item.meta.has_field("price_list_rate"):
				self.set_restricted_price_list_rate(item, item_details.get("price_list_rate"))
			if (item_details.get("pricing_rules") or item_details.get("pricing_rule_removed")) and not self.get("ignore_pricing_rule"):
				self.apply_pricing_rule_on_item(item, item_details, args, for_validate=for_validate)

	def set_restricted_price_list_rate(self, item, price_list_rate):
		pass

	def apply_pricing_rule_on_item(self, item, item_details, args, for_validate=False):
		item.set("pricing_rules", item_details.get("pricing_rules"))

		if item_details.get("validate_applied_rule"):
			self.validate_applied_pricing_rules_on_item(item, item_details, args)
			return

		if not item_details.get("do_not_force_pricing_rule") or item_details.get("pricing_rule_removed"):
			item.set("is_free_item", cint(item_details.get("is_free_item")))

			if item_details.get("price_or_product_discount") == "Price":
				item.set("discount_percentage", item_details.get("discount_percentage"))
				item.set("discount_amount", item_details.get("discount_amount"))

				if item_details.get("pricing_rule_for") == "Rate":
					item.set("price_list_rate", item_details.get("price_list_rate"))

				if (
					item_details.get("pricing_rule_for") in ("Valuation Rate", "Last Purchase Rate", "Price List Rate", "Higher of Valuation / Last Purchase Rate")
					and item_details.get("price_list_rate")
				):
					item.set("price_list_rate", item_details.get("price_list_rate"))

				if item.get("price_list_rate"):
					item.rate = flt(item.price_list_rate * (1.0 - (flt(item.discount_percentage) / 100.0)),
						item.precision("rate"))

					if item.get("discount_amount"):
						item.rate = item.price_list_rate - item.discount_amount

				if item.meta.has_field("margin_type") and item_details.get("margin_type"):
					item.set("margin_rate_or_amount", item_details.get("margin_rate_or_amount"))
					if item_details.get("margin_rate_or_amount"):
						item.set("margin_type", item_details.get("margin_type"))

			elif item_details.get("price_or_product_discount") == "Product":
				item.set("discount_percentage", item_details.get("discount_percentage"))
				item.set("discount_amount", item_details.get("discount_amount"))

			if item_details.get("free_item_data"):
				apply_free_item_pricing_rule(
					self,
					item_details.get("free_item_data"),
					for_validate=for_validate,
					row=item,
				)

	def validate_applied_pricing_rules_on_item(self, item, item_details, args):
		if item.get("_applied_pricing_rules_validated"):
			return

		for pricing_rule in get_applied_pricing_rules(item.get("pricing_rules")):
			pr_doc = frappe.get_cached_doc("Pricing Rule", pricing_rule)

			if pr_doc.price_or_product_discount == "Price":
				rate_or_discount_to_validate = ("Discount Percentage", "Discount Amount", "Rate")
				if pr_doc.rate_or_discount not in rate_or_discount_to_validate:
					continue

				field = frappe.scrub(pr_doc.rate_or_discount)
				item_value = flt(item.get(field), item.precision(field))
				rule_value = flt(pr_doc.get(field), item.precision(field))

				# Rate should not be higher, discount should not be lower
				if field == "rate":
					is_not_applied = item_value > rule_value
					message = _("Row {0}: Pricing Rule {1} is not applied on the Item {2}, {3} should be {4} or lower")
				else:
					is_not_applied = item_value < rule_value
					message = _("Row {0}: Pricing Rule {1} is not applied on the Item {2}, {3} should be {4} or greater")

				if is_not_applied:
					frappe.msgprint(message.format(
						item.idx,
						frappe.utils.get_link_to_form("Pricing Rule", pricing_rule),
						frappe.bold(item.item_code),
						frappe.bold(pr_doc.meta.get_label(field)),
						frappe.bold(pr_doc.get_formatted(field)),
					))
					item._applied_pricing_rules_validated = True

			elif pr_doc.price_or_product_discount == "Product":
				if pr_doc.mixed_conditions and pr_doc.mix_and_match:
					continue

				free_item_data = get_product_discount_rule(pr_doc, item_details, main_item_args=args, doc=self, for_validate=True)
				if not free_item_data or not free_item_data.item_code:
					continue

				free_item_code = free_item_data.item_code
				free_rows = [d for d in self.get("items") if d.item_code == free_item_code and (d.get("is_free_item") or not d.rate)]
				if not free_rows:
					frappe.msgprint(_("Row {0}: Pricing Rule {1} is not applied, {2} {3} of Free Item {4} should be included").format(
						item.idx,
						frappe.utils.get_link_to_form("Pricing Rule", pricing_rule),
						frappe.bold(frappe.format(free_item_data.qty, df=item.meta.get_field("qty"))),
						frappe.bold(free_item_data.uom or ""),
						frappe.bold(free_item_code),
					))
					item._applied_pricing_rules_validated = True

	def set_missing_applies_to_details(self):
		if not self.meta.has_field("applies_to_item"):
			return

		args = self.get_item_details_parent_args()
		applies_to_details = get_applies_to_details(args, for_validate=True)

		for k, v in applies_to_details.items():
			if (self.meta.has_field(k) and not self.get(k)) or k in self.force_applies_to_fields:
				self.set(k, v)

	def set_qty_as_per_stock_uom(self):
		for d in self.get("items"):
			if d.meta.get_field("stock_qty"):
				if not d.conversion_factor and d.item_code:
					frappe.throw(_("Row {0}: Conversion Factor is mandatory").format(d.idx))
				d.stock_qty = flt(flt(d.qty) * flt(d.conversion_factor), 6)

	def set_alt_uom_qty(self):
		for d in self.get("items"):
			if d.meta.get_field("alt_uom_qty"):
				if not d.alt_uom:
					d.alt_uom_size = 1.0
				d.alt_uom_qty = flt(flt(d.stock_qty) * flt(d.alt_uom_size), d.precision("alt_uom_qty"))

	def before_calculate_taxes_and_totals(self):
		pass

	def calculate_taxes_and_totals(self):
		calculate_taxes_and_totals(self)

	def dynamic_bundling_enabled(self):
		return self.doctype in ["Quotation", "Sales Order", "Delivery Note", "Sales Invoice"] and\
			frappe.get_cached_value("Stock Settings", None, "enable_dynamic_bundling")

	def set_previous_document_reference_before_print(self):
		if self.doctype == "Sales Order":
			self.quotations = list(set(item.quotation for item in self.items if item.get("quotation")))
		if self.doctype in ["Sales Invoice", "Delivery Note", "Material Request"]:
			self.sales_orders = list(set(item.sales_order for item in self.items if item.get("sales_order")))
		if self.doctype == "Sales Invoice":
			self.delivery_notes = list(set(item.delivery_note for item in self.items if item.get("delivery_note")))

		if self.doctype == "Purchase Order":
			self.supplier_quotations = list(set(item.supplier_quotation for item in self.items if item.get("supplier_quotation")))
		if self.doctype in ["Purchase Invoice", "Purchase Receipt"]:
			self.purchase_orders = list(set(item.purchase_order for item in self.items if item.get("purchase_order")))
		if self.doctype == "Purchase Invoice":
			self.purchase_receipts = list(set(item.purchase_receipt for item in self.items if item.get("purchase_receipt")))

	def set_common_uom_before_print(self):
		if self.meta.has_field("items"):
			if not self.meta.has_field("uom"):
				self.uom = self.get_common_uom(self.get("items"))
			if not self.meta.has_field("stock_uom"):
				self.stock_uom = self.get_common_uom(self.get("items"), "stock_uom")
			if not self.meta.has_field("weight_uom"):
				self.weight_uom = self.get_common_uom(self.get("items"), "weight_uom")

			for d in self.items:
				d.alt_uom_or_uom = d.get("alt_uom") or d.get("uom")
				d.alt_uom_or_stock_uom = d.get("alt_uom") or d.get("stock_uom") or d.get("uom")

	def set_pricing_rules_before_print(self):
		self.print_pricing_rules = set()
		for d in self.items:
			if not d.meta.has_field("pricing_rules"):
				continue

			d.print_pricing_rule_descriptions = []

			pricing_rules = get_applied_pricing_rules(d.pricing_rules)
			for pricing_rule in pricing_rules:
				if frappe.get_cached_value("Pricing Rule", pricing_rule, "show_in_print"):
					is_product_discount = frappe.get_cached_value("Pricing Rule", pricing_rule, "price_or_product_discount") == "Product"
					if is_product_discount and not d.get("is_free_item"):
						continue

					description = cstr(frappe.get_cached_value("Pricing Rule", pricing_rule, "rule_description")).strip()
					d.print_pricing_rule_descriptions.append(description or pricing_rule)
					self.print_pricing_rules.add(pricing_rule)

		self.print_pricing_rules = list(self.print_pricing_rules)
		self.print_pricing_rule_descriptions = []
		for pricing_rule in self.print_pricing_rules:
			description = cstr(frappe.get_cached_value("Pricing Rule", pricing_rule, "rule_description")).strip()
			self.print_pricing_rule_descriptions.append(description or pricing_rule)

	def group_items_before_print(self):
		if self.meta.has_field("items"):
			self.set_batch_and_serial_no_list_before_print()
			self.original_items = [frappe.copy_doc(d) for d in self.items]

			if self.dynamic_bundling_enabled():
				self.merge_bundled_items()

			if self.get("group_same_items"):
				self.group_similar_items()

			self.items_by_item_group = self.group_items_by_item_group(self.items)
			self.items_by_item_tax_and_item_group = self.group_items_by_item_tax_and_item_group()

			if self.meta.has_field("taxes"):
				self.calculate_tax_rates_for_print()

		self.warehouses = list(set([frappe.get_cached_value("Warehouse", item.warehouse, "warehouse_name")
			for item in self.items if item.get("warehouse")]))

	def merge_bundled_items(self):
		bundles = {}
		item_meta = frappe.get_meta("Stock Entry Detail" if self.doctype == "Stock Entry" else self.doctype + " Item")
		count = 0

		copy_fields = ["qty", "stock_qty", "alt_uom_qty"]

		sum_fields = [f for f in self.merge_items_sum_fields if item_meta.has_field(f)]
		sum_fields = [f for f in sum_fields if f not in copy_fields]
		sum_fields += ["tax_exclusive_" + f for f in sum_fields if item_meta.has_field("tax_exclusive_" + f)]

		rate_fields = [(t, s, qf) for t, s, qf in self.merge_items_rate_fields if item_meta.has_field(s)]
		rate_fields += [("tax_exclusive_" + t, "tax_exclusive_" + s, qf) for t, s, qf in rate_fields
			if item_meta.has_field("tax_exclusive_" + s)]

		base_fields = [("base_" + f, f) for f in sum_fields if item_meta.has_field("base_" + f)]
		base_fields += [("base_" + t, t) for t, s, qf in rate_fields if item_meta.has_field("base_" + t)]
		base_fields += [("base_" + f, f) for f in copy_fields if item_meta.has_field("base_" + f)]

		# Sum amounts
		in_bundle = 0
		for item in self.items:
			if item.get("bundling_state") == "Start":
				in_bundle = item.idx

			if not in_bundle or item.get("bundling_state") == "Start":
				new_bundle = frappe._dict()
				for f in copy_fields:
					new_bundle[f] = item.get(f)
				bundles[item.idx] = new_bundle

			group_item = bundles[in_bundle or item.idx]

			if item.get("bundling_state") == "Terminate":
				in_bundle = 0

			self.merge_similar_item_aggregate(item, group_item, sum_fields)

		# Calculate average rates and get serial nos string
		for group_item in bundles.values():
			self.merge_similar_items_postprocess(group_item, rate_fields)

		# Calculate company currency values
		for group_item in bundles.values():
			for target, source in base_fields:
				group_item[target] = group_item.get(source, 0) * self.conversion_rate

		# Remove duplicates and set aggregated values
		to_remove = []
		for item in self.items:
			if item.idx in bundles.keys():
				count += 1
				item.update(bundles[item.idx])
				del bundles[item.idx]
				item.idx = count
			else:
				to_remove.append(item)

		for item in to_remove:
			self.remove(item)

		self.total_qty = sum([d.qty for d in self.items])
		self.total_alt_uom_qty = sum([d.alt_uom_qty for d in self.items])

	def group_similar_items(self, additional_sum_fields=None, additional_rate_fields=None):
		def get_group_key(it):
			if self.get("group_same_items_separate_rate"):
				return cstr(it.item_code), cstr(it.item_name), it.uom, flt(item.rate, item.precision("rate"))
			else:
				return cstr(it.item_code), cstr(it.item_name), it.uom, cint(it.get("is_free_item"))

		group_item_data = {}
		item_meta = frappe.get_meta("Stock Entry Detail" if self.doctype == "Stock Entry" else self.doctype + " Item")
		count = 0

		sum_fields = [f for f in self.merge_items_sum_fields if item_meta.has_field(f)]
		sum_fields += additional_sum_fields or []
		sum_fields += ["tax_exclusive_" + f for f in sum_fields if item_meta.has_field("tax_exclusive_" + f)]

		rate_fields = [(t, s, qf) for t, s, qf in self.merge_items_rate_fields if item_meta.has_field(s)]
		rate_fields += additional_rate_fields or []
		rate_fields += [("tax_exclusive_" + t, "tax_exclusive_" + s, qf) for t, s, qf in rate_fields
			if item_meta.has_field("tax_exclusive_" + s)]

		base_fields = [("base_" + f, f) for f in sum_fields if item_meta.has_field("base_" + f)]
		base_fields += [("base_" + t, t) for t, s, qf in rate_fields if item_meta.has_field("base_" + t)]

		# Sum amounts
		for item in self.items:
			group_key = get_group_key(item)
			group_item = group_item_data.setdefault(group_key, frappe._dict())
			self.merge_similar_item_aggregate(item, group_item, sum_fields)

		# Calculate average rates and get serial nos string
		for group_item in group_item_data.values():
			self.merge_similar_items_postprocess(group_item, rate_fields)

		# Calculate company currenct values
		for group_item in group_item_data.values():
			for target, source in base_fields:
				group_item[target] = group_item.get(source, 0) * self.conversion_rate

		# Remove duplicates and set aggregated values
		duplicate_list = []
		for item in self.items:
			group_key = get_group_key(item)
			if group_key in group_item_data.keys():
				count += 1

				# Will set price_list_rate instead
				if item.get("rate_with_margin"):
					item.rate_with_margin = 0
				if item.get("tax_exclusive_rate_with_margin"):
					item.tax_exclusive_rate_with_margin = 0

				item.update(group_item_data[group_key])

				item.idx = count
				del group_item_data[group_key]
			else:
				duplicate_list.append(item)

		for item in duplicate_list:
			self.remove(item)

	def set_batch_and_serial_no_list_before_print(self):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

		for item in self.items:
			if item.meta.has_field("serial_no"):
				item.serial_no_list = []
				if item.get("serial_no"):
					item.serial_no_list = get_serial_nos(item.serial_no)

			if item.meta.has_field("batch_no"):
				item.batch_no_list = []
				if item.get("batch_no"):
					item.batch_no_list = [item.batch_no]

			if item.meta.has_field("batch_expiry_date"):
				item.batch_expiry_date_list = []
				item.formatted_batch_expiry_date = ""
				if item.get("batch_expiry_date"):
					item.batch_expiry_date_list = [item.batch_expiry_date]
					item.formatted_batch_expiry_date = format_date(item.batch_expiry_date)

	def merge_similar_item_aggregate(self, item, group_item, sum_fields):
		for f in sum_fields:
			group_item[f] = group_item.get(f, 0) + flt(item.get(f))

		if item.meta.has_field("serial_no"):
			group_item.setdefault("serial_no_list", [])
			if item.get("serial_no_list"):
				group_item["serial_no_list"] += item.get("serial_no_list")

		if item.meta.has_field("batch_no"):
			group_item.setdefault("batch_no_list", [])
			if item.get("batch_no") and item.batch_no not in group_item.batch_no_list:
				group_item["batch_no_list"].append(item.batch_no)

		if item.meta.has_field("batch_expiry_date"):
			group_item.setdefault("batch_expiry_date_list", [])
			if item.get("batch_expiry_date") and item.batch_expiry_date not in group_item.batch_expiry_date_list:
				group_item["batch_expiry_date_list"].append(getdate(item.batch_expiry_date))

		group_item_tax_detail = group_item.setdefault("item_tax_detail", {})
		item_tax_detail = json.loads(item.item_tax_detail or "{}")
		for tax_row_name, tax_amount in item_tax_detail.items():
			group_item_tax_detail.setdefault(tax_row_name, 0)
			group_item_tax_detail[tax_row_name] += flt(tax_amount)

	def merge_similar_items_postprocess(self, group_item, rate_fields):
		for target, source, qty_field in rate_fields:
			if group_item.get(qty_field):
				if target == "price_list_rate" and group_item.get("amount_before_depreciation"):
					source = "amount_before_depreciation"
				if target == "tax_exclusive_price_list_rate" and group_item.get("tax_exclusive_amount_before_depreciation"):
					source = "tax_exclusive_amount_before_depreciation"
				group_item[target] = flt(group_item[source]) / flt(group_item.qty)
			else:
				group_item[target] = 0

		group_item.serial_no = "\n".join(group_item.serial_no_list) if group_item.get("serial_no_list") else ""
		group_item.batch_no = "\n".join(group_item.batch_no_list) if group_item.get("batch_no_list") else ""

		group_item.batch_expiry_date = None
		group_item.formatted_batch_expiry_date = ""
		if group_item.get("batch_expiry_date_list"):
			group_item.batch_expiry_date_list = sorted(group_item.batch_expiry_date_list)
			group_item.batch_expiry_date = group_item.batch_expiry_date_list[0] if group_item.batch_expiry_date_list else None
			group_item.formatted_batch_expiry_date = ", ".join([format_date(exp) for exp in group_item.batch_expiry_date_list])

		group_item.item_tax_detail = json.dumps(group_item.item_tax_detail)

		group_item.discount_percentage = group_item.total_discount / group_item.amount_before_discount * 100\
			if group_item.amount_before_discount else group_item.discount_percentage

		if self.doctype == "Sales Invoice":
			group_item.depreciation_percentage = group_item.depreciation_amount / group_item.amount_before_depreciation * 100\
				if group_item.amount_before_depreciation else group_item.depreciation_percentage

			amount_after_depreciation = group_item.amount_before_depreciation - group_item.depreciation_amount
			group_item.underinsurance_percentage = group_item.underinsurance_amount / amount_after_depreciation * 100\
				if flt(amount_after_depreciation, 6) else group_item.underinsurance_percentage

	def group_items_by_item_tax_and_item_group(self):
		grouped = self.group_items_by(key="item_tax_template")
		for _item_tax_template, group_data in grouped.items():
			# group item groups in item tax template group
			group_data.item_groups = self.group_items_by_item_group(group_data["items"], idx_field=None)

		# reset item index
		item_idx = 1
		for item_tax_group in grouped.values():
			for item_group_group in item_tax_group.item_groups.values():
				for item in item_group_group["items"]:
					item.g_idx = item_idx
					item_idx += 1

		return grouped

	def group_items_by_item_group(self, items, idx_field="ig_idx"):
		grouped = self.group_items_by(key=lambda row: self.get_item_group_print_heading(row), items=items)

		# Sort by Item Group Order
		out = OrderedDict()
		price_list_settings = frappe.get_cached_doc("Price List Settings", None)
		order_list = price_list_settings.get_exploded_item_group_order()

		for d in order_list:
			if d.item_group in grouped:
				out[d.item_group] = grouped[d.item_group]
				del grouped[d.item_group]

		for item_group, _group_data in grouped.items():
			out[item_group] = grouped[item_group]

		# reset item index
		if idx_field:
			item_idx = 1
			for item_group_i, item_group_group in enumerate(out.values()):
				item_group_group.index = item_group_i + 1
				for item in item_group_group["items"]:
					item.set(idx_field, item_idx)
					item_idx += 1

		return out

	def group_items_into_packing_list(self, items=None, postprocess_group=None):
		packing_slip_groups = self.group_items_by(key="packing_slip", items=items)
		packing_slip_groups = OrderedDict(sorted(packing_slip_groups.items(), key=lambda x: not x[0]))

		for i, (packing_slip, parent_group) in enumerate(packing_slip_groups.items()):
			parent_group["parent_packing_slip"] = None
			parent_group["parent_idx_list"] = []
			parent_group["child_idx"] = i + 1
			self.group_child_packing_slips(packing_slip, parent_group, postprocess_group=postprocess_group)

		return packing_slip_groups

	def group_child_packing_slips(self, parent_packing_slip, parent_group, postprocess_group=None):
		parent_group["packing_slip"] = parent_packing_slip

		packing_slip_doc = frappe.get_doc("Packing Slip", parent_packing_slip) if parent_packing_slip else frappe._dict({"items": []})

		child_groups = OrderedDict()
		parent_group["leaf_items"] = []
		for trn_item in parent_group.get("items"):
			ps_item = [d for d in packing_slip_doc.get("items", []) if trn_item.packing_slip_item == d.name]
			ps_item = ps_item[0] if ps_item else frappe._dict()

			child_packing_slip = cstr(ps_item.get("source_packing_slip"))
			if not child_packing_slip:
				parent_group["leaf_items"].append(trn_item)
				continue

			trn_item_child = frappe.copy_doc(trn_item)
			trn_item_child.packing_slip = child_packing_slip
			trn_item_child.packing_slip_item = ps_item.get("packing_slip_item")

			child_group = child_groups.setdefault(child_packing_slip, frappe._dict({"items": []}))
			child_group["items"].append(trn_item_child)

		child_groups = OrderedDict(sorted(child_groups.items(), key=lambda x: not x[0]))
		parent_group["packing_slips"] = child_groups

		last_idx = 0
		for i, trn_item_child in enumerate(parent_group["leaf_items"]):
			trn_item_child.parent_idx_list = parent_group["parent_idx_list"] + [parent_group["child_idx"]]
			trn_item_child.child_idx = i + 1
			last_idx = trn_item_child.child_idx

		self.group_items_by_postprocess(child_groups)

		for child_packing_slip, child_group in child_groups.items():
			last_idx += 1
			child_group["parent_packing_slip"] = parent_packing_slip
			child_group["parent_idx_list"] = parent_group["parent_idx_list"] + [parent_group["child_idx"]]
			child_group["child_idx"] = last_idx
			self.group_child_packing_slips(child_packing_slip, child_group, postprocess_group=postprocess_group)

		parent_group.total_gross_weight = flt(packing_slip_doc.total_gross_weight)
		parent_group.weight_uom = packing_slip_doc.weight_uom or self.get_common_uom(parent_group["items"], "weight_uom")
		parent_group.package_uom = packing_slip_doc.package_uom
		if postprocess_group:
			postprocess_group(parent_group)

	def group_items_by(self, key, items=None):
		grouped = OrderedDict()

		if not items:
			items = self.get("items") or []

		for item in items:
			if callable(key):
				key_value = key(item)
			elif isinstance(key, (tuple, list)):
				key_value = tuple(cstr(item.get(k)) for k in key)
			else:
				key_value = cstr(item.get(key))

			group_data = grouped.setdefault(key_value, frappe._dict({"items": []}))
			group_data["items"].append(item)

		# calculate group totals
		self.group_items_by_postprocess(grouped)
		return grouped

	def group_items_by_postprocess(self, grouped):
		item_meta = frappe.get_meta("Stock Entry Detail" if self.doctype == "Stock Entry" else self.doctype + " Item")

		for _key_value, group_data in grouped.items():
			group_data.item_code = self.get_common_item(group_data["items"])
			group_data.item_name = ""
			if group_data.item_code and group_data["items"]:
				group_data.item_name = group_data["items"][0].item_name

			group_data.uom = self.get_common_uom(group_data["items"])
			group_data.stock_uom = self.get_common_uom(group_data["items"], "stock_uom")

			for total_field, source_field in self.print_total_fields_from_items:
				if not item_meta.has_field(source_field):
					continue

				group_data[total_field] = sum([flt(d.get(source_field)) for d in group_data["items"]])
				if self.meta.has_field("conversion_rate") and self.meta.has_field("base_" + total_field):
					group_data["base_" + total_field] = group_data[total_field] * self.conversion_rate

			if self.meta.has_field("rounded_total") and self.meta.has_field("grand_total"):
				group_data.rounded_total = round_based_on_smallest_currency_fraction(
					group_data.grand_total,
					self.currency,
					self.precision("rounded_total"),
					self.get("round_to_nearest") or None,
				)

				if self.meta.has_field("previous_grand_total"):
					group_data.including_previous_grand_total = group_data.rounded_total + flt(self.previous_grand_total)

			if self.meta.has_field("discount_amount"):
				group_data.discount_amount = group_data.grand_total_before_discount - group_data.grand_total

			if self.meta.has_field("taxes"):
				self.calculate_taxes_for_group(group_data)

	def calculate_taxes_for_group(self, group_data, taxes_as_dict=False):
		tax_copy_fields = ["name", "idx", "account_head", "description", "charge_type", "row_id"]

		# initialize tax rows for item tax template group
		group_data.taxes = OrderedDict()
		for tax in self.taxes:
			new_tax_row = frappe._dict({k: v for (k, v) in tax.as_dict().items() if k in tax_copy_fields})
			new_tax_row.tax_amount_after_discount_amount = 0
			new_tax_row.tax_amount = 0
			new_tax_row.total = 0
			new_tax_row.default_rate = flt(tax.rate)

			group_data.taxes[tax.name] = new_tax_row

		# sum up tax amounts
		for item in group_data["items"]:
			item_tax_detail = json.loads(item.item_tax_detail or "{}")
			for tax_row_name, tax_amount in item_tax_detail.items():
				group_data.taxes[tax_row_name].tax_amount_after_discount_amount += flt(tax_amount)

			item_tax_detail_before_discount = json.loads(item.item_tax_detail_before_discount or "{}")
			for tax_row_name, tax_amount in item_tax_detail_before_discount.items():
				group_data.taxes[tax_row_name].tax_amount += flt(tax_amount)

		# calculate total after taxes
		for i, tax in enumerate(group_data.taxes.values()):
			if i == 0:
				tax.total = group_data.taxable_total + tax.tax_amount_after_discount_amount
			else:
				tax.total = list(group_data.taxes.values())[i - 1].total + tax.tax_amount_after_discount_amount

		# get default tax rate
		default_tax_rate = {}
		default_tax_item_rates = {}
		for item in group_data["items"]:
			item_tax_rate = json.loads(item.item_tax_rate or "{}")
			for tax in group_data.taxes.values():
				rate = tax.default_rate
				if tax.account_head in item_tax_rate:
					rate = flt(item_tax_rate[tax.account_head])

				default_tax_item_rates.setdefault(tax.account_head, []).append(rate)

		for account_head, rate_list in default_tax_item_rates.items():
			if len(set(rate_list)) == 1:
				default_tax_rate[account_head] = rate_list[0]

		# calculate tax rates
		for _i, tax in enumerate(group_data.taxes.values()):
			if tax.charge_type in ("On Previous Row Total", "On Previous Row Amount"):
				fieldname = "total" if tax.charge_type == "On Previous Row Total" else "tax_amount_after_discount_amount"
				prev_row_taxable = list(group_data.taxes.values())[cint(tax.row_id) - 1].get(fieldname)
				tax.rate = (tax.tax_amount_after_discount_amount / prev_row_taxable) * 100 if prev_row_taxable else 0
			else:
				tax.rate = (tax.tax_amount_after_discount_amount / group_data.taxable_total) * 100 if group_data.taxable_total\
					else flt(default_tax_rate.get(tax.account_head))

		if not taxes_as_dict:
			group_data.taxes = list(group_data.taxes.values())

	def get_taxes_for_item(self, item):
		group_data = frappe._dict()
		group_data.items = [item]
		group_data.taxable_total = item.taxable_amount
		self.calculate_taxes_for_group(group_data)
		return group_data.taxes

	def calculate_tax_rates_for_print(self):
		for tax in self.taxes:
			self.calculate_tax_rate(tax)

	def calculate_tax_rate(self, tax):
		group_data = frappe._dict({"items": [], "taxable_total": 0})
		for item in self.items:
			item_tax_detail = json.loads(item.item_tax_detail or "{}")
			if item_tax_detail.get(tax.name):
				group_data["items"].append(item)
				group_data.taxable_total += item.taxable_amount

		self.calculate_taxes_for_group(group_data, taxes_as_dict=True)
		tax.calculated_rate = group_data.taxes[tax.name].rate

		if not tax.rate and tax.charge_type in ("On Net Total", "On Previous Row Total", "On Previous Row Amount"):
			tax.rate = tax.calculated_rate

	@staticmethod
	def get_common_item(items, item_field="item_code"):
		unique_group_item_codes = list(set(row.get(item_field) for row in items if row.get(item_field)))
		return unique_group_item_codes[0] if len(unique_group_item_codes) == 1 else ""

	@staticmethod
	def get_common_uom(items, uom_field="uom"):
		unique_group_uoms = list(set(row.get(uom_field) for row in items if row.get(uom_field)))
		return unique_group_uoms[0] if len(unique_group_uoms) == 1 else ""

	@staticmethod
	def get_item_group_print_heading(item):
		from erpnext.setup.doctype.item_group.item_group import get_item_group_print_heading
		return get_item_group_print_heading(item.item_group)

	def validate_item_code_mandatory(self):
		for d in self.items:
			if not d.item_code:
				frappe.throw(_("Row #{0}: Item Code is mandatory").format(d.idx))

	def validate_qty_is_not_zero(self):
		if self.get("is_return") and self.doctype in ("Sales Invoice", "Purchase Invoice"):
			return

		for item in self.get("items"):
			if not item.qty and not item.get("rejected_qty"):
				frappe.throw(_("Row #{0}: Item Quantity can not be zero").format(item.idx))

	def validate_grand_total(self):
		if not self.get("is_return"):
			self.validate_value("base_grand_total", ">=", 0)
		else:
			self.validate_value("base_grand_total", "<=", 0)

	def clean_item_names(self):
		if not self.meta.has_field("items"):
			return

		for d in self.get("items"):
			if d.meta.has_field("item_name"):
				d.item_name = clean_whitespace(d.item_name)

	def set_project_reference_no(self):
		if self.meta.has_field("project_reference_no"):
			if self.get("project"):
				self.project_reference_no = frappe.db.get_value("Project", self.project, "reference_no")
			else:
				self.project_reference_no = None

	def trigger_project_status(self, action=None):
		projects = []
		if self.get("project"):
			projects.append(self.get("project"))
		for d in self.items:
			if d.get("project"):
				projects.append(d.get("project"))

		projects = list(set(projects))
		for project in projects:
			doc = frappe.get_doc("Project", project)

			doc.validate_project_status_for_transaction(self)
			if self.docstatus == 1:
				doc.validate_for_transaction(self)

			doc.set_status(update=True, from_doctype=self.doctype, action=action or self.get("_action"))
			doc.notify_update()

	def validate_transaction_type(self):
		if self.get("transaction_type"):
			doc = frappe.get_cached_doc("Transaction Type", self.get("transaction_type"))
			dt_not_allowed = [d.document_type for d in doc.document_types_not_allowed]
			if self.doctype in dt_not_allowed:
				frappe.throw(_("Not allowed to create {0} for Transaction Type {1}")
					.format(frappe.bold(self.doctype), frappe.bold(self.get("transaction_type"))))

			if self.meta.has_field("allocate_advances_automatically") and doc.allocate_advances_automatically:
				self.allocate_advances_automatically = cint(doc.allocate_advances_automatically == "Yes")

			if self.meta.has_field("disable_rounded_total") and doc.disable_rounded_total:
				self.disable_rounded_total = cint(doc.disable_rounded_total == "Yes")

			if self.meta.has_field("calculate_tax_on_company_currency") and doc.calculate_tax_on_company_currency:
				self.calculate_tax_on_company_currency = cint(doc.calculate_tax_on_company_currency == "Yes")

	def validate_zero_outstanding(self):
		if self.get("transaction_type"):
			validate_zero_outstanding = cint(frappe.get_cached_value("Transaction Type", self.get("transaction_type"),
				"validate_zero_outstanding"))

			if validate_zero_outstanding and self.outstanding_amount != 0:
				frappe.throw(_("Outstanding Amount must be 0 for Transaction Type {0}")
					.format(frappe.bold(self.get("transaction_type"))))

	def validate_item_project_mandatory(self):
		from erpnext.stock.get_item_details import get_project_validation

		if not self.meta.has_field("items") or self.get("project"):
			return

		for d in self.get("items"):
			if not d.meta.has_field("project"):
				return
			if not d.get("item_code") or d.get("project"):
				continue

			selling_or_buying = is_doctype_selling_or_buying(self.doctype)
			project_validation = get_project_validation(d.item_code, self)

			if (
				project_validation == "Mandatory"
				or (project_validation == "Mandatory for Purchase" and selling_or_buying == "buying")
				or (project_validation == "Mandatory for Sales" and selling_or_buying == "selling")
			):
				frappe.throw(_("Row #{0}: {1} is mandatory for Item {2}").format(
					d.idx, _("Project"), frappe.bold(d.item_code),
				))

	def validate_items_carton_type(self):
		validate_doc_items_carton_type(self)

	def is_rounded_total_disabled(self):
		if self.meta.get_field("calculate_tax_on_company_currency") and cint(self.get("calculate_tax_on_company_currency")) and self.currency != self.company_currency:
			return True

		if (
			flt(self.get("prepaid_deferred_revenue"))
			and self.get("party_account_currency") == self.currency
			and flt(self.prepaid_deferred_revenue) == flt(self.grand_total)
		):
			return True

		if self.meta.get_field("disable_rounded_total"):
			return self.disable_rounded_total
		else:
			return frappe.db.get_single_value("Global Defaults", "disable_rounded_total")

	def auto_update_item_prices(self):
		selling_or_buying = is_doctype_selling_or_buying(self.doctype)

		if selling_or_buying == "selling":
			settings = frappe.get_cached_doc("Selling Settings", None)
			price_list_field = "selling_price_list"
		elif selling_or_buying == "buying":
			settings = frappe.get_cached_doc("Buying Settings", None)
			price_list_field = "buying_price_list"
		else:
			return

		price_list = self.get(price_list_field)
		if not price_list:
			return

		price_list_currency = frappe.get_cached_value("Price List", price_list, "currency")
		if self.get("currency") != price_list_currency or not price_list_currency or not self.get("currency"):
			return

		rate_field = "rate" if settings.update_prices_based_on == "Actual Rate" else "price_list_rate"

		party_specific_prices = settings.update_prices_party_specific
		party_type, party = None, None
		if party_specific_prices:
			party_type, party, _party_name = self.get_party()

		item_codes_visited = set()
		for item in self.get("items"):
			if not item.get("item_code"):
				continue
			if item.get("is_free_item") or item.get("pricing_rules"):
				continue

			if item.item_code in item_codes_visited:
				continue

			item_codes_visited.add(item.item_code)

			new_rate = flt(item.get(rate_field))
			if not new_rate or not flt(item.get("rate")):
				continue

			# do not update if there are multiple rows with different prices
			other_item_code_rows = [d for d in self.get("items") if d.item_code == item.item_code and d != item]
			if other_item_code_rows:
				mismatch = False
				for d in other_item_code_rows:
					other_rate = flt(d.get(rate_field))
					if abs(flt(other_rate - new_rate)) >= 0.01:
						mismatch = True
						break

				if mismatch:
					continue

			self.update_item_price_for_row(item, price_list, new_rate, party_type=party_type, party=party)

	def update_item_price_for_row(self, row, price_list, new_rate, party_type=None, party=None):
		from erpnext.stock.get_item_details import get_price_list_data, process_args
		from erpnext.stock.report.item_prices.item_prices import _set_item_pl_rate

		if not row.get("item_code") or not price_list or not new_rate:
			return

		# Check if no change in price
		parent_dict = self.get_item_details_parent_args()
		args = self.get_item_details_child_args(row, parent_dict)
		args = process_args(args)
		item_price_data = frappe._dict()
		get_price_list_data(args, frappe.get_cached_doc("Item", row.item_code), item_price_data)

		if abs(flt(item_price_data.price_list_rate) - new_rate) <= 0.01:
			return

		_set_item_pl_rate(
			self.get("posting_date") or self.get("transaction_date"),
			row.item_code,
			price_list,
			new_rate,
			row.uom,
			row.conversion_factor,
			party_type=party_type,
			party=party,
			ignore_permissions=True,
		)

	def is_inclusive_tax(self):
		is_inclusive = cint(frappe.get_cached_value("Accounts Settings", None, "show_inclusive_tax_in_print"))

		if is_inclusive:
			is_inclusive = 0
			if self.get("taxes", filters={"included_in_print_rate": 1}):
				is_inclusive = 1

		return is_inclusive

	def reset_taxes_and_charges(self):
		if not self.meta.get_field("taxes"):
			return

		self.set("taxes", [])
		self.set_taxes_and_charges()

	def set_taxes_and_charges(self):
		if not self.meta.get_field("taxes"):
			return
		if not self.get("company"):
			return
		if self.get("taxes"):
			return
		if not self.is_new():
			return

		if self.get("bill_to"):
			party_type = "Customer"
			party = self.get("bill_to")
		else:
			party_type, party, _party_name = self.get_party()

		billing_address = None
		shipping_address = None
		if party_type in ("Customer", "Lead"):
			billing_address = self.get("customer_address")
			shipping_address = self.get("shipping_address_name")
		elif party_type == "Supplier":
			billing_address = self.get("supplier_address")
			shipping_address = self.get("company_address")

		from erpnext.accounts.party import set_taxes

		self.taxes_and_charges = set_taxes(
			company=self.company,
			party=party,
			party_type=party_type,
			posting_date=self.get("transaction_date") or self.get("posting_date"),
			customer_group=self.get("customer_group"),
			supplier_group=self.get("supplier_group"),
			tax_category=self.get("tax_category"),
			transaction_type=self.get("transaction_type"),
			cost_center=self.get("cost_center"),
			tax_id=self.get("tax_id"),
			tax_cnic=self.get("tax_cnic"),
			tax_strn=self.get("tax_strn"),
			has_stin=self.get("has_stin") if self.meta.has_field("has_stin") else None,
			billing_address=billing_address,
			shipping_address=shipping_address,
			doctype=self.doctype,
		)

		self.append_taxes_from_master()

	def append_taxes_from_master(self):
		if self.get("taxes_and_charges"):
			tax_master_doctype = self.meta.get_field("taxes_and_charges").options
			self.extend("taxes", get_taxes_and_charges(tax_master_doctype, self.get("taxes_and_charges")))

	def validate_enabled_taxes_and_charges(self):
		if not self.meta.has_field("taxes_and_charges"):
			return

		taxes_and_charges_doctype = self.meta.get_options("taxes_and_charges")
		if self.taxes_and_charges and frappe.get_cached_value(taxes_and_charges_doctype, self.taxes_and_charges, "disabled"):
			frappe.throw(_("{0} '{1}' is disabled").format(taxes_and_charges_doctype, self.taxes_and_charges))

	def validate_tax_account_company(self):
		if not self.meta.has_field("taxes"):
			return

		for d in self.get("taxes"):
			if d.get("account_head"):
				tax_account_company = frappe.get_cached_value("Account", d.account_head, "company")
				if tax_account_company != self.company:
					frappe.throw(_("Row #{0}: Account {1} does not belong to company {2}").format(
						d.idx, d.account_head, self.company,
					))

	@frappe.whitelist()
	def apply_shipping_rule(self):
		if self.shipping_rule:
			shipping_rule = frappe.get_doc("Shipping Rule", self.shipping_rule)
			shipping_rule.apply(self)
			self.calculate_taxes_and_totals()

	def get_shipping_address(self):
		"""Returns Address object from shipping address fields if present"""

		# shipping address fields can be `shipping_address_name` or `shipping_address`
		# try getting value from both

		for fieldname in ("shipping_address_name", "shipping_address"):
			shipping_field = self.meta.get_field(fieldname)
			if shipping_field and shipping_field.fieldtype == "Link":
				if self.get(fieldname):
					return frappe.get_doc("Address", self.get(fieldname))

		return {}

	def validate_conversion_rate(self):
		from erpnext.controllers.accounts_controller import validate_conversion_rate

		if not self.meta.get_field("currency") or not self.meta.get_field("conversion_rate"):
			return

		if self.currency == self.company_currency:
			self.conversion_rate = 1

		validate_conversion_rate(
			self.currency,
			self.conversion_rate,
			self.meta.get_label("conversion_rate"),
			self.company,
		)

	def set_price_list_currency(self, selling_or_buying):
		if not self.meta.get_field("currency"):
			return

		transaction_date = self.get("posting_date") or self.get("transaction_date")
		if selling_or_buying.lower() == "selling":
			fieldname = "selling_price_list"
			args = "for_selling"
		else:
			fieldname = "buying_price_list"
			args = "for_buying"

		# missing exchange rate
		if self.currency:
			if self.currency == self.company_currency:
				self.conversion_rate = 1.0
			elif not self.conversion_rate:
				self.conversion_rate = get_exchange_rate(
					self.currency,
					self.company_currency,
					transaction_date,
					args=args,
				)

		# price list part
		if self.meta.get_field(fieldname) and self.get(fieldname):
			self.price_list_currency = frappe.get_cached_value("Price List", self.get(fieldname), "currency")

			if self.price_list_currency == self.company_currency:
				self.plc_conversion_rate = 1.0
			elif self.price_list_currency == self.currency:
				self.plc_conversion_rate = self.conversion_rate
			elif not self.plc_conversion_rate:
				self.plc_conversion_rate = get_exchange_rate(
					self.price_list_currency,
					self.company_currency,
					transaction_date,
					args=args,
				)

	def sort_items(self):
		price_list_settings = frappe.get_cached_doc("Price List Settings", None)
		sort_setting = None
		sorting_field = None

		selling_or_buying = is_doctype_selling_or_buying(self.doctype)
		if selling_or_buying == "selling":
			sort_setting = price_list_settings.sort_items_in_sales_transactions
		elif selling_or_buying == "buying":
			sort_setting = price_list_settings.sort_items_in_purchase_transactions

		if sort_setting == "Order by Item Group":
			sorting_field = "item_group"
		elif sort_setting == "Order by Brand":
			sorting_field = "brand"

		if not sorting_field:
			return

		if sorting_field == "item_group":
			order_list = price_list_settings.get_exploded_item_group_order()
		else:
			order_list = price_list_settings.get(f"{sorting_field}_order", [])

		order_map = {d.get(sorting_field): cint(d.idx) for d in order_list}

		if not order_map:
			return

		def sorter(d):
			if sorting_field == "item_group":
				key = self.get_item_group_print_heading(d)
			else:
				key = d.get(sorting_field)

			sorting_idx = order_map[key] if key in order_map else 99999
			return sorting_idx

		self.items = sorted(self.items, key=sorter)
		for i, d in enumerate(self.items):
			d.idx = i + 1


@frappe.whitelist()
def get_default_taxes_and_charges(master_doctype: str, tax_template: str | None = None, company: str | None = None):
	if not company:
		return {}

	if tax_template and company:
		tax_template_company = frappe.db.get_value(master_doctype, tax_template, "company")
		if tax_template_company == company:
			return

	default_tax = frappe.db.get_value(master_doctype, {"is_default": 1, "company": company})

	return {
		"taxes_and_charges": default_tax,
		"taxes": get_taxes_and_charges(master_doctype, default_tax),
	}


@frappe.whitelist()
def get_taxes_and_charges(master_doctype: str, master_name: str | None, for_payment_entry: bool = False):
	if not master_name:
		return
	from frappe.model import child_table_fields, default_fields

	if master_doctype not in tax_master_doctypes:
		frappe.throw(_("Invalid Taxes and Charges Template DocType {0}").format(master_doctype))

	tax_master = frappe.get_doc(master_doctype, master_name)

	taxes_and_charges = []
	for _i, tax in enumerate(tax_master.get("taxes")):
		tax = tax.as_dict()

		for fieldname in default_fields + child_table_fields:
			if fieldname in tax:
				del tax[fieldname]

		if cint(for_payment_entry):
			if tax.charge_type == "On Net Total":
				tax.charge_type = "On Paid Amount"
			if not tax.get("add_deduct_tax"):
				tax.add_deduct_tax = "Add"

		taxes_and_charges.append(tax)

	return taxes_and_charges


def validate_taxes_and_charges(tax):
	if tax.charge_type not in ["On Previous Row Amount", "On Previous Row Total"] and tax.row_id:
		frappe.throw(_("Can refer row only if the charge type is 'On Previous Row Amount' or 'Previous Row Total'"))
	elif tax.charge_type in ("On Previous Row Amount", "On Previous Row Total"):
		if cint(tax.idx) == 1:
			frappe.throw(_("Cannot select charge type as 'On Previous Row Amount' or 'On Previous Row Total' for first row"))
		elif not tax.row_id:
			frappe.throw(_("Please specify a valid Row ID for row {0} in table {1}".format(tax.idx, _(tax.doctype))))
		elif tax.row_id and cint(tax.row_id) >= cint(tax.idx):
			frappe.throw(_("Cannot refer row number greater than or equal to current row number for this Charge type"))

	if tax.charge_type == "Actual":
		tax.rate = None


def validate_inclusive_tax(tax, doc):
	def _on_previous_row_error(row_range):
		frappe.throw(_("To include tax in row {0} in Item rate, taxes in rows {1} must also be included").format(
			tax.idx, row_range,
		))

	if cint(getattr(tax, "included_in_print_rate", None)):
		if tax.charge_type == "Actual":
			# inclusive tax cannot be of type Actual
			frappe.throw(_("Charge of type 'Actual' in row {0} cannot be included in Item Rate").format(tax.idx))
		elif tax.charge_type == "Weighted Distribution":
			# inclusive tax cannot be of type Actual
			frappe.throw(_("Charge of type 'Weighted Distribution' in row {0} cannot be included in Item Rate").format(tax.idx))
		elif tax.charge_type == "On Item Quantity":
			# the tax would be added on top of the rate: the inclusive calculation doesn't support it yet
			frappe.throw(_("Charge of type 'On Item Quantity' in row {0} cannot be included in Item Rate").format(tax.idx))
		elif tax.charge_type == "On Previous Row Amount" and \
				not cint(doc.get("taxes")[cint(tax.row_id) - 1].included_in_print_rate):
			# referred row should also be inclusive
			_on_previous_row_error(tax.row_id)
		elif tax.charge_type == "On Previous Row Total" and \
				not all([cint(t.included_in_print_rate) for t in doc.get("taxes")[:cint(tax.row_id) - 1]]):
			# all rows about the reffered tax should be inclusive
			_on_previous_row_error("1 - %d" % (tax.row_id,))
		elif tax.get("category") == "Valuation":
			frappe.throw(_("Valuation type charges can not be marked as Inclusive"))


def validate_doc_items_carton_type(doc):
	for d in doc.items:
		validate_item_carton_type(d.get("item_code"), d.get("carton_type"))


def is_doctype_selling_or_buying(doctype):
	from frappe.model.document import get_controller

	if not doctype:
		return None

	try:
		controller = get_controller(doctype)
	except Exception:
		return None

	selling_or_buying = getattr(controller, "selling_or_buying", None)
	return selling_or_buying


def set_invoice_as_overdue():
	# Daily update the status of the invoices

	frappe.db.sql(""" update `tabSales Invoice` set status = 'Overdue'
		where due_date < CURDATE() and docstatus = 1 and outstanding_amount > 0""")

	frappe.db.sql(""" update `tabPurchase Invoice` set status = 'Overdue'
		where due_date < CURDATE() and docstatus = 1 and outstanding_amount > 0""")


@frappe.whitelist()
def update_child_items(parent_doctype: str, parent_name: str, data: str):
	from frappe.model.workflow import WorkflowPermissionError, get_workflow_name, is_transition_condition_satisfied

	from erpnext.stock.doctype.bundled_item.bundled_item import (
		get_bundle_stock_qty,
		make_bundled_item_list,
		scale_entered_bundled_items,
		validate_bundled_item_list,
	)

	def check_doc_permissions(doc, perm_type="create"):
		try:
			doc.check_permission(perm_type)
		except frappe.PermissionError:
			actions = {
				"create": "add",
				"write": "update",
				"cancel": "remove",
			}

			frappe.throw(_("You do not have permissions to {} items in a {}.").format(
				actions[perm_type], parent_doctype,
			), title=_("Insufficient Permissions"), exc=frappe.PermissionError)

	def validate_workflow_conditions(doc):
		workflow = get_workflow_name(doc.doctype)
		if not workflow:
			return

		workflow_doc = frappe.get_cached_doc("Workflow", workflow)
		current_state = doc.get(workflow_doc.workflow_state_field)
		roles = frappe.get_roles()

		permitted = False

		# Has permission to transition
		for transition in workflow_doc.transitions:
			if transition.next_state == current_state and transition.allowed in roles:
				if is_transition_condition_satisfied(transition, doc):
					permitted = True
					break

		# Has permission to edit in current state
		if not permitted:
			states_edit_roles = [
				each_state.allow_edit for each_state in workflow_doc.states if each_state.state == current_state
			]
			for each_states_edit_roles in states_edit_roles:
				if each_states_edit_roles in roles:
					permitted = True
					break

		if not permitted:
			frappe.throw(
				_("You are not allowed to update as per the {0} Workflow.").format(workflow),
				title=_("Insufficient Permissions"),
				exc=WorkflowPermissionError,
			)

	def validate_and_delete_children(parent_doc, user_data):
		to_remove = []
		updated_item_names = [d.get("docname") for d in user_data]
		for item in parent_doc.items:
			if item.name not in updated_item_names and not item.is_new():
				to_remove.append(item)

		for d in to_remove:
			if parent_doc.doctype == "Sales Order":
				if flt(d.get("packed_qty")):
					frappe.throw(_("Row #{0}: Cannot remove Item {1} which has already been packed").format(
						d.idx, frappe.bold(d.item_code),
					))
				if flt(d.get("delivered_qty")) or flt(d.get("returned_qty")):
					frappe.throw(_("Row #{0}: Cannot remove Item {1} which has already been delivered").format(
						d.idx, frappe.bold(d.item_code),
					))
				if flt(d.get("work_order_qty")):
					frappe.throw(_("Row #{0}: Cannot remove Item {1} which has Work Orders against it").format(
						d.idx, frappe.bold(d.item_code),
					))
				if flt(d.get("ordered_qty")):
					frappe.throw(_("Row #{0}: Cannot remove Item {1} which has Purchase Orders against it").format(
						d.idx, frappe.bold(d.item_code),
					))

			if parent_doc.doctype == "Purchase Order":
				if flt(d.get("received_qty")) or flt(d.get("returned_qty")):
					frappe.throw(_("Row #{0}: Cannot remove Item {1} which has already been received").format(
						d.idx, frappe.bold(d.item_code),
					))

			if flt(d.get("billed_amt")) or flt(d.get("billed_qty")) or flt(d.get("proforma_qty")):
				frappe.throw(_("Row #{0}: Cannot remove Item {1} which has already been billed.").format(
					d.idx, frappe.bold(d.item_code),
				))

		for d in to_remove:
			parent_doc.remove(d)

	def should_maintain_same_rate():
		setting_doctype_config = {
			"Sales Order": ("Selling Settings", "maintain_same_sales_rate"),
			"Purchase Order": ("Buying Settings", "maintain_same_rate"),
		}
		if parent_doctype not in setting_doctype_config:
			return False

		settings_doctype, setting_field = setting_doctype_config[parent_doctype]
		return cint(frappe.get_cached_value(settings_doctype, None, setting_field))

	allowed_doctypes = ["Sales Order", "Purchase Order"]
	if parent_doctype not in allowed_doctypes:
		frappe.throw(_("Not allowed to update {0} items after submission").format(parent_doctype))

	user_data = json.loads(data)

	parent_doc = frappe.get_doc(parent_doctype, parent_name, for_update=True)
	check_doc_permissions(parent_doc, "cancel")

	for user_row in user_data:
		qty_changed = False
		rate_changed = False

		# Find or add item
		if not user_row.get("docname"):
			if not user_row.get("item_code"):
				continue

			check_doc_permissions(parent_doc, "create")

			doc_row = parent_doc.append("items", frappe.new_doc(parent_doc.doctype + " Item"))
			doc_row.item_code = user_row.get("item_code")
			doc_row.item_name = user_row.get("item_name") or None

			qty_changed = True
			rate_changed = True
		else:
			doc_row = [d for d in parent_doc.items if d.name == user_row.get("docname")]
			doc_row = doc_row[0] if doc_row else None
			if not doc_row:
				continue

			check_doc_permissions(parent_doc, "write")

			# Skip if no change
			qty_changed = flt(doc_row.get("qty"), doc_row.precision("qty")) != flt(user_row.get("qty"), doc_row.precision("qty"))
			rate_changed = flt(doc_row.get("rate"), doc_row.precision("rate")) != flt(user_row.get("rate"), doc_row.precision("rate"))
			if not rate_changed and not qty_changed:
				continue

		# Set missing values
		parent_doc.set_missing_item_details_for_row(doc_row, for_validate=True, skip_pricing_rules=not doc_row.is_new())

		# Change and validate qty
		if qty_changed:
			previous_bundle_qty = get_bundle_stock_qty(doc_row)
			doc_row.qty = flt(user_row.get("qty"), doc_row.precision("qty"))
			if parent_doctype == "Sales Order" and not doc_row.is_new():
				scale_entered_bundled_items(parent_doc, doc_row, previous_bundle_qty)
			if doc_row.qty < 0:
				frappe.throw(_("Row #{0}: Qty cannot be negative for Item {1}").format(
					doc_row.idx,
					frappe.bold(doc_row.item_code),
				))
			if doc_row.is_new() and doc_row.qty <= 0:
				frappe.throw(_("Row #{0}: Qty must be positive for Item {1}").format(
					doc_row.idx,
					frappe.bold(doc_row.item_code),
				))

			for field in ["packed_qty", "delivered_qty", "received_qty", "proforma_qty", "billed_qty"]:
				if doc_row.meta.has_field(field):
					if doc_row.qty < flt(doc_row.get(field), doc_row.precision("qty")):
						frappe.throw(_("Row #{0}: Cannot set Qty less than {1} for Item {2}").format(
							doc_row.idx,
							doc_row.meta.get_label(field),
							frappe.bold(doc_row.item_code),
						))

		if rate_changed:
			doc_row.rate = flt(user_row.get("rate"))
			new_amount = flt(doc_row.rate * flt(doc_row.qty))

			if flt(doc_row.billed_amt, doc_row.precision("amount")) > flt(new_amount, doc_row.precision("amount")):
				frappe.throw(_("Row #{0}: Cannot set Rate if Amount is greater than Billed Amount for Item {1}").format(
					doc_row.idx, doc_row.item_code,
				))

			if should_maintain_same_rate() and any(
				doc_row.meta.has_field(field) and flt(doc_row.get(field)) != 0
				for field in ["delivered_qty", "received_qty", "proforma_qty", "billed_qty", "billed_amt"]
			):
				frappe.throw(_("Row #{0}: Cannot change rate because there are transactions against Item {1}").format(
					doc_row.idx, frappe.bold(doc_row.item_code),
				))

			if flt(doc_row.price_list_rate):
				if flt(doc_row.rate) > flt(doc_row.price_list_rate):
					doc_row.discount_percentage = 0
					doc_row.discount_amount = 0
					if doc_row.meta.has_field("margin_type"):
						doc_row.margin_type = "Amount"
						doc_row.margin_rate_or_amount = flt(doc_row.rate - doc_row.price_list_rate,
							doc_row.precision("margin_rate_or_amount"))
						doc_row.rate_with_margin = doc_row.rate
					else:
						doc_row.price_list_rate = 0
				else:
					doc_row.discount_percentage = (1 - flt(doc_row.rate) / flt(doc_row.price_list_rate)) * 100.0
					doc_row.discount_amount = flt(doc_row.price_list_rate) - flt(doc_row.rate)

					if doc_row.meta.has_field("margin_type"):
						doc_row.margin_rate_or_amount = 0
						doc_row.rate_with_margin = 0

	# Remove and Sort Items
	validate_and_delete_children(parent_doc, user_data)
	parent_doc.run_method("sort_items")
	for i, doc_row in enumerate(parent_doc.items):
		doc_row.idx = i + 1

	# Calculate Taxes and Totals
	parent_doc.calculate_taxes_and_totals()
	parent_doc.set_payment_schedule()

	# Validate before Save
	if parent_doctype == "Sales Order":
		parent_doc.set_skip_delivery_note_for_transaction()
		parent_doc.set_gross_profit()
		parent_doc.validate_delivery_date()
		parent_doc.validate_max_discount()
		parent_doc.validate_discount_rule()
		parent_doc.validate_selling_price()
		# bundled rows link to their parent row by name, which new rows only get on save
		parent_doc.set_name_in_children()
		make_bundled_item_list(parent_doc)
		validate_bundled_item_list(parent_doc)

	elif parent_doctype == "Purchase Order":
		parent_doc.validate_schedule_date()
		parent_doc.validate_minimum_order_qty()
		parent_doc.validate_budget()
		parent_doc.validate_zero_amount()

	frappe.get_doc("Authorization Control").validate_approving_authority(
		parent_doc.doctype,
		parent_doc.company,
		parent_doc.base_grand_total,
	)

	parent_doc.flags.ignore_validate_update_after_submit = True
	parent_doc.save()

	# Update after save
	if parent_doctype == "Sales Order":
		parent_doc.set_delivery_status(update=True)
		parent_doc.set_billing_status(update=True)
		parent_doc.check_credit_limit()
		parent_doc.update_reserved_qty()

	elif parent_doctype == "Purchase Order":
		parent_doc.set_receipt_status(update=True)
		parent_doc.set_billing_status(update=True)
		# requested qty is computed from the ordered qty in Material Requests, so update them first
		parent_doc.update_previous_doc_status()
		parent_doc.update_requested_qty()
		parent_doc.update_ordered_qty()
		parent_doc.update_last_purchase_rate()
		if parent_doc.get("is_subcontracted"):
			parent_doc.update_reserved_qty_for_subcontract()

	validate_workflow_conditions(parent_doc)

	parent_doc.update_blanket_order()
	parent_doc.set_status(update=True)
	if parent_doctype == "Sales Order":
		parent_doc.update_previous_doc_status()

	update_removed_item_rows(parent_doc.get_doc_before_save(), parent_doc)


def update_removed_item_rows(previous_doc, doc):
	# The updates above go through the rows left on the order, so the Bins and previous documents of removed rows
	# would keep counting them. Recalculate those through the order as it was before saving.
	current_rows = {d.name for d in doc.items}
	removed_rows = [d.name for d in previous_doc.items if d.name not in current_rows]
	if not removed_rows:
		return

	if doc.doctype == "Sales Order":
		previous_doc.update_reserved_qty(removed_rows)
		previous_doc.update_previous_doc_status()

	elif doc.doctype == "Purchase Order":
		previous_doc.update_previous_doc_status()
		previous_doc.update_ordered_qty(removed_rows)

		# Not through update_requested_qty, which refuses a stopped Material Request: removing the row stays allowed
		material_requests = {d.material_request for d in previous_doc.items if d.name in removed_rows}
		for name in material_requests:
			if name:
				frappe.get_doc("Material Request", name).update_requested_qty()

	previous_doc.update_blanket_order()


@frappe.whitelist()
def add_multiple_items(item_codes: str | list, target_doc: str | Document, items_field: str = "items"):
	if isinstance(item_codes, str):
		item_codes = json.loads(item_codes)

	if isinstance(target_doc, str):
		target_doc = frappe.get_doc(json.loads(target_doc))

	if not item_codes:
		frappe.throw(_("Items not selected"))
	if not target_doc:
		frappe.throw(_("Target Document not provided"))

	# remove first empty row
	if target_doc.get("items") and not target_doc.items[0].item_code and not target_doc.items[0].item_name:
		target_doc.remove(target_doc.items[0])

	child_doctype = target_doc.meta.get_field(items_field).options

	existing_item_codes = set([d.item_code for d in target_doc.get("items") if d.get("item_code")])
	for item_code in item_codes:
		if item_code in existing_item_codes:
			continue

		row = target_doc.append(items_field, frappe.new_doc(child_doctype))
		row.item_code = item_code
		row.qty = 0

		existing_item_codes.add(item_code)

	target_doc.run_method("set_missing_values")
	target_doc.run_method("calculate_taxes_and_totals")
	target_doc.run_method("sort_items")

	return target_doc


def update_item_batch_serial_based_on_purchase_and_production(target):
	updated_rows = []

	for target_item in target.get("items"):
		updated_rows.append(target_item)

		if flt(target_item.get("qty")) <= 0:
			continue
		if target_item.get("packing_slip"):
			continue

		item = frappe.get_cached_value("Item", target_item.item_code,
			["has_batch_no", "has_serial_no"], as_dict=1)
		if not item:
			continue
		if not item.has_batch_no and not item.has_serial_no:
			continue

		if not target_item.get("sales_order") and not target_item.get("work_order"):
			continue

		based_on_field = "sales_order_item" if target_item.get("sales_order") else "work_order"
		wo_based_on_field = "name" if based_on_field == "work_order" else based_on_field

		values = frappe._dict({
			"item_code": target_item.get("item_code"),
			"conversion_factor": flt(target_item.get("conversion_factor") or 1),
			"sales_order": target_item.get("sales_order"),
			"sales_order_item": target_item.get("sales_order_item"),
			"work_order": target_item.get("work_order"),
		})

		purchase_receipt_items = frappe.db.sql(f"""
			select i.batch_no, i.serial_no, i.qty
			from `tabPurchase Receipt Item` i
			inner join `tabPurchase Receipt` prec on prec.name = i.parent
			inner join `tabPurchase Order Item` po_item on po_item.name = i.purchase_order_item
			where i.docstatus = 1 and (prec.is_return = 0 or prec.reopen_order = 1)
				and po_item.{based_on_field} = %({based_on_field})s
			order by prec.posting_date, prec.posting_time, prec.creation, i.idx
		""", values, as_dict=1)

		purchase_invoice_items = frappe.db.sql(f"""
			select i.batch_no, i.serial_no, i.qty
			from `tabPurchase Invoice Item` i
			inner join `tabPurchase Invoice` pinv on pinv.name = i.parent
			inner join `tabPurchase Order Item` po_item on po_item.name = i.purchase_order_item
			where pinv.docstatus = 1 and pinv.update_stock = 1 and (pinv.is_return = 0 or pinv.reopen_order = 1)
				and po_item.{based_on_field} = %({based_on_field})s
			order by pinv.posting_date, pinv.posting_time, pinv.creation, i.idx
		""", values, as_dict=1)

		produced_items = frappe.db.sql(f"""
			select i.batch_no, i.serial_no, i.stock_qty / %(conversion_factor)s as qty
			from `tabStock Entry Detail` i
			inner join `tabStock Entry` ste on ste.name = i.parent
			inner join `tabWork Order` wo on wo.name = ste.work_order
			where ste.docstatus = 1
				and ste.purpose = 'Manufacture'
				and ifnull(i.s_warehouse, '') = ''
				and ifnull(i.t_warehouse, '') != ''
				and wo.{wo_based_on_field} = %({based_on_field})s
				and i.item_code = %(item_code)s
			order by ste.posting_date, ste.posting_time, ste.creation, i.idx
		""", values, as_dict=1)

		unpacked_delivery_condition = ""
		if target.doctype == "Packing Slip":
			unpacked_delivery_condition = " and ifnull(i.packing_slip, '') = ''"

		delivery_note_items = []
		sales_invoice_items = []
		if target_item.get("sales_order_item"):
			delivery_note_items = frappe.db.sql(f"""
				select i.batch_no, i.serial_no, i.qty
				from `tabDelivery Note Item` i
				inner join `tabDelivery Note` dn on dn.name = i.parent
				where i.docstatus = 1 and (dn.is_return = 0 or dn.reopen_order = 1)
					and i.sales_order_item = %(sales_order_item)s
					{unpacked_delivery_condition}
				order by dn.posting_date, dn.posting_time, dn.creation, i.idx
			""", values, as_dict=1)

			sales_invoice_items = frappe.db.sql(f"""
				select i.batch_no, i.serial_no, i.qty
				from `tabSales Invoice Item` i
				inner join `tabSales Invoice` sinv on sinv.name = i.parent
				where sinv.docstatus = 1 and sinv.update_stock = 1 and (sinv.is_return = 0 or sinv.reopen_order = 1)
					and i.sales_order_item = %(sales_order_item)s
					{unpacked_delivery_condition}
				order by sinv.posting_date, sinv.posting_time, sinv.creation, i.idx
			""", values, as_dict=1)

		packed_items = []
		if target.doctype == "Packing Slip":
			if target_item.get("sales_order_item"):
				based_on_condition = "and i.sales_order = %(sales_order)s and i.sales_order_item = %(sales_order_item)s"
			else:
				based_on_condition = "and i.work_order = %(work_order)s"

			packed_items = frappe.db.sql(f"""
				select i.batch_no, i.serial_no, i.qty
				from `tabPacking Slip Item` i
				inner join `tabPacking Slip` ps on ps.name = i.parent
				where i.docstatus = 1 and ifnull(i.source_packing_slip, '') = ''
					{based_on_condition}
				order by ps.posting_date, ps.posting_time, ps.creation, i.idx
			""", values, as_dict=1)

		incoming_items = (
			[d for d in purchase_receipt_items if d.qty > 0]
			+ [d for d in purchase_invoice_items if d.qty > 0]
			+ [d for d in delivery_note_items if d.qty < 0]
			+ [d for d in sales_invoice_items if d.qty < 0]
			+ [d for d in packed_items if d.qty < 0]
			+ produced_items
		)

		outgoing_items = (
			[d for d in delivery_note_items if d.qty > 0]
			+ [d for d in sales_invoice_items if d.qty > 0]
			+ [d for d in purchase_receipt_items if d.qty < 0]
			+ [d for d in purchase_invoice_items if d.qty < 0]
			+ [d for d in packed_items if d.qty > 0]
		)

		batch_wise_details = {}

		# Get received batch/serial details
		for in_item in incoming_items:
			current_batch = batch_wise_details.setdefault(cstr(in_item.batch_no), frappe._dict({
				"batch_no": in_item.batch_no, "serial_nos": [], "remaining_qty": 0,
			}))
			current_batch.remaining_qty += abs(flt(in_item.qty))
			current_batch.serial_nos += get_serial_nos(in_item.serial_no)

		# Remove batch/serial nos delivered
		for out_item in outgoing_items:
			current_batch = batch_wise_details.get(cstr(out_item.batch_no))
			if current_batch:
				current_batch.remaining_qty -= abs(flt(out_item.qty))
				if flt(current_batch.remaining_qty, target_item.precision("qty")) <= 0:
					del batch_wise_details[out_item.batch_no]
					continue

				serial_nos_to_remove = get_serial_nos(out_item.serial_no)
				current_batch.serial_nos = list(filter(lambda d: d and d not in serial_nos_to_remove, current_batch.serial_nos))

		if batch_wise_details:
			max_qty = flt(target_item.qty)
			remaining_qty = max_qty

			batches = list(batch_wise_details.values())
			for i, batch in enumerate(batches):
				if remaining_qty <= 0:
					break

				if i == 0:
					row = target_item
				else:
					row = frappe.copy_doc(target_item)
					updated_rows.append(row)

				row.qty = flt(min(batch.remaining_qty, remaining_qty), target_item.precision("qty"))
				remaining_qty = flt(remaining_qty - row.qty, target_item.precision("qty"))

				row.batch_no = batch.batch_no

				serial_no_qty = cint(math.ceil(row.qty))
				row.serial_no = "\n".join(batch.serial_nos[:serial_no_qty])

	# Replace with updated list
	for i, row in enumerate(updated_rows):
		row.idx = i + 1

	target.items = updated_rows
