# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.model.utils import get_fetch_values
from frappe.utils import cint, cstr, flt

from erpnext.accounts.doctype.pricing_rule.utils import (
	get_applied_pricing_rules,
	is_product_discount_rule_free_item,
)
from erpnext.accounts.general_ledger import get_round_off_account_and_cost_center
from erpnext.accounts.party import get_party_account
from erpnext.accounts.utils import get_account_currency
from erpnext.controllers.stock_controller import WarehouseRequired
from erpnext.controllers.transaction_controller import (
	TransactionController,
	update_item_batch_serial_based_on_purchase_and_production,
)
from erpnext.overrides.campaign.campaign_hooks import validate_campaign_voucher_code
from erpnext.overrides.sales_person.sales_person_hooks import get_sales_person_commission_details
from erpnext.permissions import has_valuation_read_permission
from erpnext.setup.doctype.item_group.item_group import get_item_group_subtree
from erpnext.stock.doctype.batch.batch import auto_select_and_split_batches, validate_batches
from erpnext.stock.get_item_details import (
	get_last_purchase_rate,
	get_min_margin_validation,
	get_skip_delivery_note,
	get_target_warehouse_validation,
)
from erpnext.stock.utils import get_incoming_rate

# Qty billed After Depreciation Amount that leaves the customer a share (depreciation or underinsurance) to be billed
AFTER_DEPRECIATION_WITH_CUSTOMER_SHARE = "After Depreciation Amount with Customer Share"


class SellingController(TransactionController):
	selling_or_buying = "selling"

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self.force_item_fields += ["valuation_rate", "gross_profit"]

	def __setup__(self):
		if hasattr(self, "taxes"):
			self.flags.print_taxes_with_zero_amount = cint(frappe.get_cached_value("Print Settings", None,
				"print_taxes_with_zero_amount"))
			self.flags.show_inclusive_tax_in_print = self.is_inclusive_tax()

			self.print_templates = {
				"total": "templates/print_formats/includes/total.html",
				"taxes": "templates/print_formats/includes/taxes.html",
			}

	def get_feed(self):
		if self.get("customer_name") or self.get("customer"):
			return _("To {0} | {1} {2}").format(self.get("customer_name") or self.get("customer"), self.currency,
				self.get_formatted("grand_total"))

	def onload(self):
		super().onload()

		if self.doctype in ("Sales Order", "Delivery Note", "Sales Invoice"):
			self.set_onload("is_internal_customer",
				frappe.get_cached_value("Customer", self.get("bill_to") or self.customer, "is_internal_customer"))

		if self.docstatus == 0 and self.meta.get_field("currency"):
			self.calculate_taxes_and_totals()

	def validate(self):
		super().validate()
		self.validate_bill_to()
		self.validate_items()
		self.set_qty_as_per_stock_uom()
		self.set_alt_uom_qty()
		self.validate_uom_is_convertible()
		self.validate_uom_is_integer("uom", "qty")
		self.update_bundled_items_list()
		self.validate_bundled_items_list()
		self.validate_max_discount()
		self.validate_discount_rule()
		self.validate_selling_price()
		self.set_po_nos()
		self.set_gross_profit()
		self.validate_for_duplicate_items()
		self.validate_target_warehouse()

	def before_submit(self):
		pass

	def on_submit(self):
		if self.doctype == "Sales Order":
			if frappe.get_cached_value("Selling Settings", None, "update_prices_on_submission_of_sales_order"):
				self.auto_update_item_prices()

		if self.doctype == "Sales Invoice":
			if frappe.get_cached_value("Selling Settings", None, "update_prices_on_submission_of_sales_invoice"):
				self.auto_update_item_prices()

	def before_update_after_submit(self):
		self.calculate_sales_team_contribution(self.get("base_net_total"))

	def set_title(self):
		party_type, party, party_name = self.get_party()
		party_name = party_name or party

		if self.meta.has_field("bill_to") and self.get("bill_to") and self.bill_to != party:
			self.title = "{0} ({1})".format(self.bill_to_name or self.bill_to, party_name)
		else:
			self.title = party_name

	def get_party(self):
		party_type = "Customer"
		party = self.get("customer")

		if not party and self.get("quotation_to") and self.get("party_name"):
			party_type = self.quotation_to
			party = self.party_name

		party_name = self.get("customer_name") if party else None
		return party_type, party, party_name

	def get_billing_party(self):
		if self.get("bill_to"):
			return "Customer", self.get("bill_to"), self.get("bill_to_name")

		return super().get_billing_party()

	def get_party_account(self):
		if self.meta.has_field("debit_to"):
			return self.debit_to
		else:
			return super().get_party_account()

	def get_stock_availability_context(self):
		"""The customer, orders and packages whose stock is available to this document"""
		party_type, party, _party_name = self.get_party()
		return frappe._dict({
			"customer": party if party_type == "Customer" else None,
			"sales_orders": list({d.sales_order for d in self.get("items") if d.get("sales_order")}),
			"packing_slips": list({d.packing_slip for d in self.get("items") if d.get("packing_slip")}),
		})

	def set_party_account(self, force=False):
		if self.meta.has_field("debit_to") and (not self.get("debit_to") or force):
			billing_party_type, billing_party, _billing_party_name = self.get_billing_party()
			self.debit_to = get_party_account(
				billing_party_type,
				billing_party,
				self.company,
				transaction_type=self.get("transaction_type"),
				currency=self.get("currency"),
			)

		super().set_party_account(force=force)

	def set_missing_values(self, for_validate=False):
		super().set_missing_values(for_validate)

		# set contact and address details for customer, if they are not mentioned
		self.set_missing_lead_customer_details()
		self.set_party_account()
		self.set_sales_person_details()
		self.set_price_list_and_item_details(for_validate=for_validate)

	def update_status_on_cancel(self):
		to_update = {}
		if self.meta.has_field("status"):
			to_update["status"] = "Cancelled"

		not_applicable_fields = ["billing_status", "delivery_status", "packing_status", "installation_status"]
		for f in not_applicable_fields:
			if self.meta.has_field(f):
				to_update[f] = "Not Applicable"

		if to_update:
			self.db_set(to_update)

	def set_missing_lead_customer_details(self):
		party_type, party = None, None

		if self.get("customer"):
			party_type = "Customer"
			party = self.customer
		elif self.get("quotation_to") and self.get("party_name"):
			party_type = self.quotation_to
			party = self.party_name

		if party_type and party:
			from erpnext.accounts.party import get_party_details

			if self.meta.has_field("customer") and self.get("customer"):
				self.update(get_fetch_values(self.doctype, "customer", self.customer))

			party_details = get_party_details(
				party_type=party_type,
				party=party,
				bill_to=self.get("bill_to"),
				doctype=self.doctype,
				company=self.company,
				branch=self.get("branch"),
				posting_date=self.get("posting_date") or self.get("transaction_date"),
				delivery_date=self.get("delivery_date"),
				party_address=self.get("customer_address"),
				shipping_address=self.get("shipping_address_name"),
				company_address=self.get("company_address"),
				contact_person=self.get("contact_person"),
				transaction_type=self.get("transaction_type"),
				project=self.get("project"),
				currency=self.get("currency"),
				price_list=self.get("selling_price_list"),
				payment_terms_template=self.get("payment_terms_template"),
				account=self.get("debit_to"),
				cost_center=self.get("cost_center"),
				has_stin=self.get("has_stin"),
				set_warehouse=self.get("set_warehouse"),
				pos_profile=self.get("pos_profile"),
			)

			if not self.meta.get_field("sales_team"):
				party_details.pop("sales_team", None)

			self.update_if_missing(party_details, force_fields=self.force_party_fields)

	def set_sales_person_details(self):
		sales_team = self.get("sales_team") or []
		for d in sales_team:
			d.update(get_sales_person_commission_details(d.sales_person))

	def set_price_list_and_item_details(self, for_validate=False):
		self.set_price_list_currency("Selling")
		self.set_missing_item_details(for_validate=for_validate)

	def calculate_taxes_and_totals(self):
		super().calculate_taxes_and_totals()
		self.calculate_commission()
		self.calculate_sales_team_contribution(self.get("base_net_total"))

	def remove_shipping_charge(self):
		if self.shipping_rule:
			shipping_rule = frappe.get_doc("Shipping Rule", self.shipping_rule)
			existing_shipping_charge = self.get("taxes", {
				"doctype": "Sales Taxes and Charges",
				"charge_type": "Actual",
				"account_head": shipping_rule.account,
				"cost_center": shipping_rule.cost_center,
			})
			if existing_shipping_charge:
				self.get("taxes").remove(existing_shipping_charge[-1])
				self.calculate_taxes_and_totals()

	def calculate_commission(self):
		if self.meta.get_field("commission_rate"):
			self.round_floats_in(self, ["base_net_total", "commission_rate"])
			if self.commission_rate > 100.0:
				frappe.throw(_("Commission rate cannot be greater than 100"))

			self.total_commission = flt(self.base_net_total * self.commission_rate / 100.0,
				self.precision("total_commission"))

	def set_restricted_price_list_rate(self, item, price_list_rate):
		if not item.get("item_code"):
			return

		selling_settings = frappe.get_cached_doc("Selling Settings", None)
		if not cint(selling_settings.restrict_price_list_rate):
			return

		# restriction override for role / item group
		for override in selling_settings.restrict_price_list_rate_overrides:
			if not override.role or override.role not in frappe.get_roles():
				continue

			if override.item_group:
				override_for_item_groups = get_item_group_subtree(override.item_group)
				current_item_group = frappe.get_cached_value("Item", item.item_code, "item_group")
				if current_item_group and current_item_group in override_for_item_groups:
					return
			else:
				return

		# if no change, do not force new price
		if not item.is_new():
			price_list_rate_before = flt(item.db_get("price_list_rate"), item.precision("price_list_rate"))
			price_list_rate_now = flt(item.price_list_rate, item.precision("price_list_rate"))
			if price_list_rate_before == price_list_rate_now:
				return

		previous_doc_rate = self.get_previous_doc_price_list_rate(item)
		if previous_doc_rate is not None:
			item.set("price_list_rate", previous_doc_rate)
		else:
			item.set("price_list_rate", price_list_rate)

	def get_previous_doc_price_list_rate(self, item):
		if not item.item_code:
			return None

		if item.get("sales_invoice") and item.get("sales_invoice_item"):
			return frappe.db.get_value("Sales Invoice Item", {
				"name": item.sales_invoice_item, "item_code": item.item_code,
			}, "price_list_rate")

		elif item.get("proforma_invoice") and item.get("proforma_invoice_item"):
			return frappe.db.get_value("Proforma Invoice Item", {
				"name": item.proforma_invoice_item, "item_code": item.item_code,
			}, "price_list_rate")

		elif item.get("delivery_note") and item.get("delivery_note_item"):
			return frappe.db.get_value("Delivery Note Item", {
				"name": item.delivery_note_item, "item_code": item.item_code,
			}, "price_list_rate")

		elif item.get("sales_order") and item.get("sales_order_item"):
			return frappe.db.get_value("Sales Order Item", {
				"name": item.sales_order_item, "item_code": item.item_code,
			}, "price_list_rate")

		elif item.get("quotation") and item.get("quotation_item"):
			return frappe.db.get_value("Quotation Item", {
				"name": item.quotation_item, "item_code": item.item_code,
			}, "price_list_rate")

		return None

	def validate_max_discount(self):
		for d in self.get("items"):
			if not d.get("item_code") or is_product_discount_rule_free_item(d):
				continue

			max_discount = flt(frappe.get_cached_value("Item", d.item_code, "max_discount"))
			if max_discount and flt(d.discount_percentage) > max_discount:
				frappe.throw(_("Maximum discount for Item {0} is {1}%").format(d.item_code, max_discount))

	def validate_discount_rule(self):
		from erpnext.accounts.doctype.discount_rule.discount_rule import get_discount_rule_values

		customer_changed_ = None
		previous_additional_discount = None

		def customer_changed():
			if self.is_new():
				return False

			if self.meta.has_field("bill_to"):
				if self.bill_to != self.db_get("bill_to"):
					return True
			else:
				if not self.meta.has_field("customer") and self.meta.has_field("quotation_to"):
					if self.party_name != self.db_get("party_name"):
						return True
				else:
					if self.customer != self.db_get("customer"):
						return True

			return False

		for d in self.get("items"):
			if not d.get("item_code") or is_product_discount_rule_free_item(d):
				continue

			percent_precision = d.precision("discount_percentage")
			rate_precision = d.precision("discount_amount")

			total_discount_percentage = flt(d.get("discount_percentage"))
			has_additional_discount = flt(self.get("discount_amount")) != 0
			if has_additional_discount:
				if not flt(d.get("discount_percentage")) and flt(self.get("additional_discount_percentage")):
					total_discount_percentage = flt(self.get("additional_discount_percentage"))
				else:
					total_discount = flt(d.tax_exclusive_amount_before_discount) - flt(d.net_amount)
					total_discount_percentage = total_discount / flt(d.tax_exclusive_amount_before_discount) * 100\
						if flt(d.tax_exclusive_amount_before_discount) else 0

			if not total_discount_percentage:
				continue

			discount_rule_values = get_discount_rule_values(d.item_code, self)
			if not discount_rule_values:
				continue

			max_discount = flt(discount_rule_values.get("max_discount"))
			if flt(total_discount_percentage, percent_precision) <= max_discount:
				continue

			# skip if pricing rule discount applied
			discount_from_pricing_rule = False
			for pricing_rule in get_applied_pricing_rules(d.get("pricing_rules")):
				pricing_rule_doc = frappe.get_cached_doc("Pricing Rule", pricing_rule)
				if not self.get("ignore_pricing_rule") or pricing_rule_doc.prevent_ignore_pricing_rule:
					if pricing_rule_doc.rate_or_discount == "Discount Percentage":
						if flt(d.discount_percentage, percent_precision) == flt(pricing_rule_doc.discount_percentage, percent_precision):
							discount_from_pricing_rule = True
							break
					elif pricing_rule_doc.rate_or_discount == "Discount Amount":
						if flt(d.discount_amount, rate_precision) == flt(pricing_rule_doc.discount_amount, rate_precision):
							discount_from_pricing_rule = True
							break

			if discount_from_pricing_rule and not has_additional_discount:
				continue

			if d.is_new():
				previous_discount = self.get_previous_doc_discount_percentage(d)
			else:
				previous_discount = flt(d.db_get("discount_percentage"))

			check_rule = False
			if flt(d.discount_percentage, percent_precision) != flt(previous_discount, percent_precision):
				check_rule = True

			if not check_rule:
				if customer_changed_ is None:
					customer_changed_ = customer_changed()
				if customer_changed_:
					check_rule = True

			if not check_rule and has_additional_discount:
				if previous_additional_discount is None:
					if self.is_new():
						previous_additional_discount = self.get_previous_doc_additional_discount()
					else:
						previous_additional_discount = flt(self.db_get("discount_amount"))

				if flt(previous_additional_discount, rate_precision) != flt(self.discount_amount, rate_precision):
					check_rule = True

			if check_rule:
				frappe.throw(_("Row #{0}: Maximum discount allowed for Item {1} and Customer {2} is {3}").format(
					d.idx,
					frappe.bold(d.item_code),
					frappe.bold(self.get("bill_to_name") or self.get("bill_to") or self.customer_name or self.customer),
					frappe.bold(frappe.format(max_discount, df={"fieldtype": "Percent"})),
				))

	def get_previous_doc_discount_percentage(self, item):
		if not item.item_code:
			return 0

		if item.get("sales_invoice") and item.get("sales_invoice_item"):
			return flt(frappe.db.get_value("Sales Invoice Item", {
				"name": item.sales_invoice_item, "item_code": item.item_code,
			}, "discount_percentage"))

		elif item.get("proforma_invoice") and item.get("proforma_invoice_item"):
			return flt(frappe.db.get_value("Proforma Invoice Item", {
				"name": item.proforma_invoice_item, "item_code": item.item_code,
			}, "discount_percentage"))

		elif item.get("delivery_note") and item.get("delivery_note_item"):
			return flt(frappe.db.get_value("Delivery Note Item", {
				"name": item.delivery_note_item, "item_code": item.item_code,
			}, "discount_percentage"))

		elif item.get("sales_order") and item.get("sales_order_item"):
			return flt(frappe.db.get_value("Sales Order Item", {
				"name": item.sales_order_item, "item_code": item.item_code,
			}, "discount_percentage"))

		elif item.get("quotation") and item.get("quotation_item"):
			return flt(frappe.db.get_value("Quotation Item", {
				"name": item.quotation_item, "item_code": item.item_code,
			}, "discount_percentage"))

		return 0

	def get_previous_doc_additional_discount(self):
		prev_docs = set()
		for d in self.get("items"):
			if d.get("sales_invoice"):
				prev_docs.add(("Sales Invoice", d.sales_invoice))
			elif d.get("proforma_invoice"):
				prev_docs.add(("Proforma Invoice", d.proforma_invoice))
			elif d.get("delivery_note"):
				prev_docs.add(("Delivery Note", d.delivery_note))
			elif d.get("sales_order"):
				prev_docs.add(("Sales Order", d.sales_order))
			elif d.get("quotation"):
				prev_docs.add(("Quotation", d.quotation))

		if len(prev_docs) == 1:
			doctype, name = list(prev_docs)[0]
			return flt(frappe.db.get_value(doctype, name, "discount_amount", cache=1))

		return 0

	def validate_selling_price(self):
		from erpnext.accounts.report.gross_profit.gross_profit import get_sle_outgoing_rate
		from erpnext.stock.doctype.bundled_item.bundled_item import is_product_bundle

		def throw_message(row, min_rate):
			frappe.throw(_("Row #{0}: Net Selling Rate for Item {1} cannot be less than {2}").format(
				row.idx,
				frappe.bold(row.item_code),
				frappe.bold(frappe.format(min_rate, df=row.meta.get_field("rate"), doc=row)),
			))

		# Determine if validation is required
		if self.get("is_return"):
			return

		validate_selling_price = cint(frappe.get_cached_value("Selling Settings", None, "validate_selling_price"))
		rows_to_validate = []
		for d in self.get("items"):
			if not d.get("item_code") or is_product_discount_rule_free_item(d):
				continue

			is_stock_item = frappe.get_cached_value("Item", d.item_code, "is_stock_item")
			if not is_stock_item and not is_product_bundle(d.item_code):
				continue

			min_margin = get_min_margin_validation(d.item_code, self)
			d._min_margin = min_margin
			if not validate_selling_price and min_margin is None:
				continue

			rows_to_validate.append(d)

		if not rows_to_validate:
			return

		# Preload Outgoing Rates
		delivery_note_items = []
		for d in rows_to_validate:
			if d.get("delivery_note_item"):
				delivery_note_items.append(("Delivery Note", d.delivery_note_item))

		sle_outgoing_rate = get_sle_outgoing_rate(delivery_note_items)

		# Validate Each Row
		for d in rows_to_validate:
			if d.get("delivery_note_item") and flt(sle_outgoing_rate.get(("Delivery Note", d.delivery_note_item))):
				# Use Delivery Note Outgoing Rate if available
				valuation_rate = flt(sle_outgoing_rate.get(("Delivery Note", d.delivery_note_item)))
			else:
				# Otherwise use Valuation Rate
				valuation_rate = self.get_valuation_rate_for_validation(d)

			# Use Last Purchase Rate if valuation rate is 0
			if valuation_rate <= 0:
				last_purchase_rate = get_last_purchase_rate(d.item_code, d.get("warehouse"))
				if last_purchase_rate > 0:
					valuation_rate = last_purchase_rate

			# Skip validation if neither valuation rate nor last purchase rate is available
			if valuation_rate <= 0:
				continue

			# Convert UOM and add margin
			valuation_rate_in_sales_uom = valuation_rate * (d.conversion_factor or 1)
			valuation_rate_with_margin = valuation_rate_in_sales_uom
			if d._min_margin and d._min_margin < 100:
				valuation_rate_with_margin = valuation_rate_in_sales_uom / (1 - d._min_margin / 100)

			selling_rate = d.base_rate if self.get("depreciation_type") and not d.get("ignore_depreciation") else d.base_net_rate
			if flt(selling_rate, d.precision("rate")) < flt(valuation_rate_with_margin, d.precision("rate")):
				throw_message(d, valuation_rate_with_margin)

	def update_bundled_items_list(self):
		from erpnext.stock.doctype.bundled_item.bundled_item import make_bundled_item_list

		if self.meta.has_field("bundled_items"):
			make_bundled_item_list(self)

	def validate_bundled_items_list(self):
		from erpnext.stock.doctype.bundled_item.bundled_item import validate_bundled_item_list

		if self.meta.has_field("bundled_items"):
			validate_bundled_item_list(self)

	def get_valuation_rate_for_validation(self, row):
		from erpnext.stock.doctype.bundled_item.bundled_item import get_product_bundle_from_item_code
		from erpnext.stock.stock_ledger import get_valuation_rate

		if not row.item_code:
			return 0

		product_bundle = get_product_bundle_from_item_code(row.item_code)
		if product_bundle:
			parent_valuation_rate = 0
			for child_row in self.get("bundled_items") or []:
				if not child_row.item_code:
					continue
				if child_row.parent_detail_docname != row.name:
					continue

				child_valuation_rate = flt(get_valuation_rate(
					child_row.item_code,
					child_row.get("warehouse") or row.get("warehouse"),
					self.doctype,
					self.name,
					raise_error_if_no_rate=False,
					ignore_zero_rate=True,
				))
				parent_valuation_rate += child_valuation_rate * flt(child_row.stock_qty) / (flt(row.stock_qty) or 1)

			return parent_valuation_rate
		else:
			return flt(get_valuation_rate(
				row.item_code,
				row.get("warehouse"),
				self.doctype,
				self.name,
				raise_error_if_no_rate=False,
				ignore_zero_rate=True,
			))

	def set_skip_delivery_note(self):
		for d in self.get("items"):
			self.set_skip_delivery_note_for_row(d)

		self.set_skip_delivery_note_for_transaction()

	def set_skip_delivery_note_for_row(self, row, update=False, update_modified=True):
		if row.item_code:
			item = frappe.get_cached_doc("Item", row.item_code)
			row.skip_delivery_note = get_skip_delivery_note(
				item,
				delivered_by_supplier=cint(row.get("delivered_by_supplier")),
				doc=self,
				row_name=row.name,
			)
			if not row.skip_delivery_note:
				hooked_skip_delivery_note = self.run_method("get_skip_delivery_note", row)
				if hooked_skip_delivery_note is not None:
					row.skip_delivery_note = 1 if hooked_skip_delivery_note else 0
				else:
					row.skip_delivery_note = 0
		else:
			row.skip_delivery_note = 1

		if update:
			row.db_set("skip_delivery_note", row.skip_delivery_note, update_modified=update_modified)

	def get_skip_delivery_note(self, row):
		return None

	def set_skip_delivery_note_for_transaction(self, update=False, update_modified=True):
		all_skip_delivery_note = all(d.skip_delivery_note for d in self.get("items"))
		self.skip_delivery_note = cint(all_skip_delivery_note)

		if update:
			self.db_set("skip_delivery_note", self.skip_delivery_note, update_modified=update_modified)

	def get_item_list(self):
		from erpnext.stock.doctype.bundled_item.bundled_item import is_product_bundle

		il = []
		for d in self.get("items"):
			if d.qty is None:
				frappe.throw(_("Row {0}: Qty is mandatory").format(d.idx))

			if is_product_bundle(d.item_code):
				for p in self.get("bundled_items"):
					if p.parent_detail_docname == d.name and p.parent_item == d.item_code:
						# the packing details table's qty is already multiplied with parent's qty
						il.append(frappe._dict({
							"item_code": p.item_code,
							"warehouse": p.warehouse or d.warehouse,
							"qty": flt(p.qty),
							"bundle_qty": flt(d.qty),
							"uom": p.uom,
							"stock_uom": p.get("stock_uom") or p.uom,
							"conversion_factor": flt(d.get("conversion_factor")) or 1,
							"batch_no": p.get("batch_no"),
							"packing_slip": p.get("packing_slip"),
							"serial_no": cstr(p.get("serial_no")).strip(),
							"name": d.name,
							"target_warehouse": p.get("target_warehouse"),
							"company": self.company,
							"voucher_type": self.doctype,
							"allow_zero_valuation": d.get("allow_zero_valuation_rate"),
							"delivery_note": d.get("delivery_note"),
						}))
			else:
				il.append(frappe._dict({
					"item_code": d.item_code,
					"warehouse": d.warehouse,
					"qty": flt(d.stock_qty),
					"uom": d.uom,
					"stock_uom": d.stock_uom,
					"conversion_factor": flt(d.conversion_factor),
					"batch_no": d.get("batch_no"),
					"packing_slip": d.get("packing_slip"),
					"serial_no": cstr(d.get("serial_no")).strip(),
					"name": d.name,
					"target_warehouse": d.get("target_warehouse"),
					"company": self.company,
					"voucher_type": self.doctype,
					"allow_zero_valuation": d.get("allow_zero_valuation_rate"),
					"delivery_note": d.get("delivery_note"),
					"delivery_note_item": d.get("delivery_note_item"),
					"sales_invoice_item": d.get("sales_invoice_item"),
					"skip_delivery_note": d.get("skip_delivery_note"),
				}))
		return il

	@frappe.whitelist()
	def auto_select_batches(self):
		if (self.doctype == "Delivery Note" or self.get("update_stock")) and not self.get("is_return"):
			auto_select_and_split_batches(self, "warehouse", additional_group_fields=[
				"sales_order", "sales_order_item",
				"delivery_note", "delivery_note_item",
				"proforma_invoice", "proforma_invoice_item",
				"sales_invoice", "sales_invoice_item",
				"quotation",
			])
			self.run_method("calculate_taxes_and_totals")

	def auto_select_batches_based_on_purchase_and_production(self):
		if (self.doctype == "Delivery Note" or self.get("update_stock")) and not self.get("is_return"):
			update_item_batch_serial_based_on_purchase_and_production(self)
			self.run_method("calculate_taxes_and_totals")

	def get_already_delivered_qty(self, current_docname, so, sales_order_item):
		delivered_via_dn = frappe.db.sql("""select sum(qty) from `tabDelivery Note Item`
			where sales_order_item = %s and docstatus = 1
			and sales_order = %s
			and parent != %s""", (sales_order_item, so, current_docname))

		delivered_via_si = frappe.db.sql("""select sum(si_item.qty)
			from `tabSales Invoice Item` si_item, `tabSales Invoice` si
			where si_item.parent = si.name and si.update_stock = 1
			and si_item.sales_order_item = %s and si.docstatus = 1
			and si_item.sales_order = %s
			and si.name != %s""", (sales_order_item, so, current_docname))

		total_delivered_qty = (flt(delivered_via_dn[0][0]) if delivered_via_dn else 0) \
			+ (flt(delivered_via_si[0][0]) if delivered_via_si else 0)

		return total_delivered_qty

	def get_so_qty_and_warehouse(self, sales_order_item):
		so_item = frappe.db.sql("""select qty, warehouse from `tabSales Order Item`
			where name = %s and docstatus = 1""", sales_order_item, as_dict=1)
		so_qty = (so_item and flt(so_item[0]["qty"])) or 0.0
		so_warehouse = (so_item and so_item[0]["warehouse"]) or ""
		return so_qty, so_warehouse

	def check_order_on_hold_or_closed(self):
		for d in self.get("items"):
			if d.get("sales_order") and not d.get("delivery_note"):
				status = frappe.db.get_value("Sales Order", d.get("sales_order"), "status", cache=1)
				if status == "Closed" and not cint(self.get("is_return")):
					frappe.throw(_("Row #{0}: {1} is {2}").format(d.idx, frappe.get_desk_link("Sales Order", d.get("sales_order")), status))
				if status == "On Hold":
					frappe.throw(_("Row #{0}: {1} is {2}").format(d.idx, frappe.get_desk_link("Sales Order", d.get("sales_order")), status))

			if d.get("proforma_invoice"):
				status = frappe.db.get_value("Proforma Invoice", d.get("proforma_invoice"), "status", cache=1)
				if status == "Closed" and not cint(self.get("is_return")):
					frappe.throw(_("Row #{0}: {1} is {2}").format(d.idx, frappe.get_desk_link("Proforma Invoice", d.get("proforma_invoice")), status))

	def update_reserved_qty(self):
		so_map = {}
		for d in self.get("items"):
			if d.sales_order_item:
				if self.doctype == "Delivery Note" and d.sales_order:
					so_map.setdefault(d.sales_order, []).append(d.sales_order_item)
				elif self.doctype == "Sales Invoice" and d.sales_order and self.update_stock:
					so_map.setdefault(d.sales_order, []).append(d.sales_order_item)

		for so, so_item_rows in so_map.items():
			if so and so_item_rows:
				sales_order = frappe.get_doc("Sales Order", so)

				if sales_order.status in ["Closed", "Cancelled"] and not frappe.flags.ignored_closed_or_disabled:
					frappe.throw(_("{0} {1} is cancelled or closed").format(_("Sales Order"), so),
						frappe.InvalidStatusError)

				sales_order.update_reserved_qty(so_item_rows)

	def update_stock_ledger(self):
		if not frappe.flags.do_not_update_reserved_qty:
			self.update_reserved_qty()

		sl_entries = []
		for d in self.get_item_list():
			if frappe.db.get_value("Item", d.item_code, "is_stock_item", cache=1) and flt(d.qty):
				return_rate = 0
				return_dependency = []

				if (cint(self.is_return) or flt(d.qty) < 0) and self.docstatus == 1:
					delivery_note = self.return_against if self.doctype == "Delivery Note" else d.get("delivery_note")
					if d.get("delivery_note_item") and delivery_note:
						return_dependency = [{
							"dependent_voucher_type": "Delivery Note",
							"dependent_voucher_no": delivery_note,
							"dependent_voucher_detail_no": d.delivery_note_item,
							"dependency_type": "Rate",
						}]
						return_rate = self.get_incoming_rate_for_sales_return(voucher_detail_no=d.delivery_note_item,
							against_document_type="Delivery Note", against_document=delivery_note)
					elif self.doctype == "Sales Invoice" and d.get("sales_invoice_item") and self.get("return_against")\
							and frappe.db.get_value("Sales Invoice", self.return_against, "update_stock", cache=1):
						return_dependency = [{
							"dependent_voucher_type": "Sales Invoice",
							"dependent_voucher_no": self.return_against,
							"dependent_voucher_detail_no": d.sales_invoice_item,
							"dependency_type": "Rate",
						}]
						return_rate = self.get_incoming_rate_for_sales_return(voucher_detail_no=d.sales_invoice_item,
							against_document_type="Sales Invoice", against_document=self.return_against)
					else:
						return_rate = self.get_incoming_rate_for_sales_return(item_code=d.item_code,
							warehouse=d.warehouse, batch_no=d.batch_no)

				# On cancellation or if return entry submission, make stock ledger entry for
				# target warehouse first, to update serial no values properly

				if d.warehouse and ((not cint(self.is_return) and self.docstatus == 1)
					or (cint(self.is_return) and self.docstatus == 2)):
						sl_entries.append(self.get_sl_entries(d, {
							"actual_qty": -1 * flt(d.qty),
							"bundle_qty": -1 * flt(d.bundle_qty),
							"incoming_rate": return_rate,
							"is_transfer": cint(bool(d.get("target_warehouse"))),
						}))

				target_warehouse_dependency = []
				if d.target_warehouse:
					if self.docstatus == 1:
						target_warehouse_dependency = [{
							"dependent_voucher_type": self.doctype,
							"dependent_voucher_no": self.name,
							"dependent_voucher_detail_no": d.name,
							"dependency_type": "Amount",
						}]

					if self.is_return:
						target_warehouse_dependency, return_dependency = return_dependency, target_warehouse_dependency
						if target_warehouse_dependency:
							target_warehouse_dependency[0]["dependency_qty_filter"] = "Positive"

					target_warehouse_sle = self.get_sl_entries(d, {
						"actual_qty": flt(d.qty),
						"bundle_qty": flt(d.bundle_qty),
						"warehouse": d.target_warehouse,
						"dependencies": target_warehouse_dependency,
						"is_transfer": 1,
					})

					if self.docstatus == 1:
						if not cint(self.is_return):
							args = frappe._dict({
								"item_code": d.item_code,
								"warehouse": d.warehouse,
								"batch_no": d.batch_no,
								"posting_date": self.posting_date,
								"posting_time": self.posting_time,
								"qty": -1 * flt(d.qty),
								"serial_no": d.serial_no,
								"company": d.company,
								"voucher_type": d.voucher_type,
								"voucher_no": d.name,
								"allow_zero_valuation": d.allow_zero_valuation,
							})
							target_warehouse_sle.update({
								"incoming_rate": get_incoming_rate(args),
							})
						else:
							target_warehouse_sle.update({
								"outgoing_rate": return_rate,
							})
					sl_entries.append(target_warehouse_sle)

				if d.warehouse and ((not cint(self.is_return) and self.docstatus == 2)
					or (cint(self.is_return) and self.docstatus == 1)):
						sl_entries.append(self.get_sl_entries(d, {
							"actual_qty": -1 * flt(d.qty),
							"bundle_qty": -1 * flt(d.bundle_qty),
							"incoming_rate": return_rate,
							"dependencies": return_dependency,
							"is_transfer": cint(bool(d.get("target_warehouse"))),
						}))
		self.make_sl_entries(sl_entries)

	def remove_partial_packing_slip_for_return(self):
		if not self.get("is_return"):
			return

		packing_slip_map = {}
		for d in self.get("items"):
			if d.get("packing_slip") and d.get("packing_slip_item"):
				packing_slip_map.setdefault(d.packing_slip, {}).setdefault(d.packing_slip_item, 0)
				packing_slip_map[d.packing_slip][d.packing_slip_item] += -1 * d.qty

		to_remove = []
		for packing_slip, returned_qty_map in packing_slip_map.items():
			packed_qty_map = dict(frappe.db.sql("""
				select name, qty
				from `tabPacking Slip Item`
				where parent = %s and docstatus = 1 and qty != 0
			""", packing_slip))

			if returned_qty_map != packed_qty_map:
				to_remove.append(packing_slip)

		if to_remove:
			for d in self.get("items"):
				if d.get("packing_slip") and d.packing_slip in to_remove:
					d.packing_slip = None
					d.packing_slip_item = None

	def set_po_nos(self):
		if not self.meta.has_field("po_no"):
			return

		if self.get("project"):
			project_po_no = frappe.db.get_value("Project", self.get("project"), "po_no")
			if project_po_no:
				self.po_no = project_po_no
				return

		if self.doctype in ("Delivery Note", "Sales Invoice") and hasattr(self, "items"):
			sales_orders = list(set([d.get("sales_order") for d in self.items if d.get("sales_order")]))
			if sales_orders:
				po_nos = frappe.db.sql_list("""
					select distinct po_no
					from `tabSales Order`
					where name in %s and ifnull(po_no, '') != ''
					order by transaction_date
				""", [sales_orders])
				if po_nos:
					self.po_no = ", ".join(po_nos)
					if len(self.po_no) > 140:
						self.po_no = self.po_no[:137] + "..."

	def set_gross_profit(self):
		if self.doctype == "Sales Order":
			for item in self.items:
				item.gross_profit = flt(((item.base_net_rate - item.valuation_rate) * item.stock_qty), self.precision("amount", item))

	def validate_bill_to(self):
		if not self.meta.get_field("bill_to"):
			return

		if not self.get("bill_to"):
			if self.doctype == "Quotation":
				if self.quotation_to == "Customer":
					self.bill_to = self.party_name
					self.bill_to_name = self.customer_name
			else:
				self.bill_to = self.customer
				self.bill_to_name = self.customer_name

	def validate_debit_to_acc(self):
		if not self.meta.has_field("debit_to"):
			return

		if not self.debit_to:
			frappe.throw(_("Debit To account is mandatory"), title=_("Account Missing"))

		account = frappe.get_cached_value("Account", self.debit_to,
			["account_type", "report_type", "account_currency"], as_dict=True)
		if not account:
			frappe.throw(_("Invalid Debit To Account {0}").format(self.debit_to))

		if account.report_type != "Balance Sheet":
			frappe.throw(_("Please ensure {} account is a Balance Sheet account. \
					You can change the parent account to a Balance Sheet account or select a different account.")
				.format(frappe.bold("Debit To")), title=_("Invalid Account"))

		if self.customer and account.account_type != "Receivable":
			frappe.throw(_("Please ensure {} account is a Receivable account. \
					Change the account type to Receivable or select a different account.")
				.format(frappe.bold("Debit To")), title=_("Invalid Account"))

		self.party_account_currency = account.account_currency

	def validate_for_duplicate_items(self):
		check_list, chk_dupl_itm = [], []
		if cint(frappe.get_cached_value("Selling Settings", None, "allow_multiple_items")):
			return

		for d in self.get("items"):
			if self.doctype in ["Sales Invoice", "Proforma Invoice"]:
				e = [d.item_code, d.description, d.warehouse, d.sales_order or d.delivery_note, d.batch_no or ""]
				f = [d.item_code, d.description, d.sales_order or d.delivery_note]
			elif self.doctype == "Delivery Note":
				e = [d.item_code, d.description, d.warehouse, d.sales_order or d.sales_invoice, d.batch_no or ""]
				f = [d.item_code, d.description, d.sales_order or d.sales_invoice]
			elif self.doctype in ["Sales Order", "Quotation"]:
				e = [d.item_code, d.description, d.warehouse, ""]
				f = [d.item_code, d.description]

			if frappe.get_cached_value("Item", d.item_code, "is_stock_item"):
				if e in check_list:
					frappe.throw(_("Note: Item {0} entered multiple times").format(d.item_code))
				else:
					check_list.append(e)
			else:
				if f in chk_dupl_itm:
					frappe.throw(_("Note: Item {0} entered multiple times").format(d.item_code))
				else:
					chk_dupl_itm.append(f)

	def validate_items(self):
		# validate items to see if they have is_sales_item enabled
		from erpnext.controllers.buying_controller import validate_item_type
		validate_item_type(self, "is_sales_item", "sales")

		for d in self.get("items"):
			self.validate_item_row(d)

	def validate_item_row(self, row):
		from erpnext.stock.doctype.item.item import validate_end_of_life, validate_is_not_template_item
		if row.get("item_code"):
			if not row.get("sales_order") and not row.get("delivery_note"):
				validate_end_of_life(row.item_code)

			validate_is_not_template_item(row.item_code)

	def validate_warehouse_mandatory(self):
		for d in self.get_item_list():
			if d.get("warehouse"):
				continue
			if not d.get("item_code"):
				continue

			is_stock_item = cint(frappe.get_cached_value("Item", d.item_code, "is_stock_item"))
			if is_stock_item and not cint(d.get("skip_delivery_note")):
				frappe.throw(_("Delivery Warehouse is mandatory for Stock Item {0}").format(
					frappe.bold(d.get("item_code")),
				), WarehouseRequired)

	def validate_batches(self):
		if self.get("is_return"):
			return

		validate_batches(self, ["items", "bundled_items"], transaction_date=self.get("posting_date"))

	def validate_target_warehouse(self):
		if frappe.get_meta(self.doctype + " Item").has_field("target_warehouse"):
			items = self.get("items") + (self.get("bundled_items") or [])

			for d in items:
				if d.get("target_warehouse") and d.get("warehouse") == d.get("target_warehouse"):
					warehouse = frappe.bold(d.get("target_warehouse"))
					frappe.throw(_("Row {0}: Source Warehouse ({1}) and Target Warehouse ({2}) can not be same")
						.format(d.idx, warehouse, warehouse))

				if d.get("item_code"):
					target_warehouse_validation = get_target_warehouse_validation(d.item_code, self)

					if target_warehouse_validation:
						if target_warehouse_validation == "Mandatory" and not d.target_warehouse:
							frappe.throw(_("Row #{0}: Target Warehouse must be set for Item {1}").format(d.idx, d.item_code))
						if target_warehouse_validation == "Not Allowed" and d.target_warehouse:
							frappe.throw(_("Row #{0}: Target Warehouse must be not set for Item {1}").format(d.idx, d.item_code))

	def validate_transaction_type(self):
		super().validate_transaction_type()

		if self.get("transaction_type"):
			if not frappe.get_cached_value("Transaction Type", self.transaction_type, "selling"):
				frappe.throw(_("Transaction Type {0} is not allowed for sales transactions").format(frappe.bold(self.transaction_type)))

	def validate_project(self):
		if not self.get("project"):
			return

		project_details = frappe.db.get_value("Project", self.project, ["customer", "status"], as_dict=1)

		if not project_details:
			frappe.throw(_("{0} does not exist").format(self.project))

		if project_details.status == "Cancelled":
			frappe.throw(_("{0} is cancelled").format(
				frappe.get_desk_link("Project", self.project),
			))

		party_type, party, party_name = self.get_party()
		if project_details.customer and party_type == "Customer" and party != project_details.customer:
			frappe.throw(_("Customer {0} does not belong to {1}").format(
				frappe.bold(party_name or party), frappe.get_desk_link("Project", self.project),
			))

	def update_project_billing_and_sales(self, material_cost_of_sales=False, validate_insurance_excess=False):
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

			if self.doctype == "Sales Order":
				doc.set_service_template_has_transaction(update=True)

			doc.set_billing_and_delivery_status(update=True)
			doc.set_sales_amount(update=True)
			doc.set_pending_quotation_amount(update=True)

			if material_cost_of_sales:
				doc.set_material_cost_of_sales(update=True)

			if validate_insurance_excess:
				self.validate_insurance_excess(doc)

			doc.set_gross_margin(update=True)
			doc.set_status(update=True, from_doctype=self.doctype, action=self.get("_action"))
			doc.notify_update()

	def validate_insurance_excess(self, project):
		insurance_excess_item = frappe.get_cached_value("Projects Settings", None, "insurance_excess_item")
		if not insurance_excess_item:
			return

		if not any(d.item_code == insurance_excess_item for d in self.items):
			return

		project.validate_insurance_excess_billed_amount(for_proforma_invoice=self.doctype == "Proforma Invoice")

	def validate_campaign(self):
		validate_campaign_voucher_code(self)

	@frappe.whitelist()
	def set_rate_as_cost(self):
		if not has_valuation_read_permission():
			frappe.throw(_("You do not have permission to set rate as cost"))

		for item in self.items:
			if item.get("item_code"):
				item.rate = self.get_item_cost_rate(item)
				if flt(item.price_list_rate):
					if item.rate <= flt(item.price_list_rate):
						item.margin_rate_or_amount = 0
						item.discount_amount = flt(item.price_list_rate) - flt(item.rate)
						item.discount_percentage = item.discount_amount / item.price_list_rate * 100
					else:
						item.discount_percentage = 0
						item.discount_amount = 0
						item.margin_type = "Amount"
						item.margin_rate_or_amount = flt(item.rate) - flt(item.price_list_rate)
				else:
					item.discount_percentage = 0
					item.margin_rate_or_amount = 0

		self.calculate_taxes_and_totals()

	def get_item_cost_rate(self, item):
		transaction_qty = flt(item.qty)

		if item.get("delivery_note") and item.get("delivery_note_item"):
			sle_totals = frappe.db.sql("""
				SELECT SUM(stock_value_difference) as stock_value_difference, SUM(actual_qty) as actual_qty
				FROM `tabStock Ledger Entry`
				WHERE voucher_type = 'Delivery Note' AND voucher_no = %s AND voucher_detail_no = %s
			""", (item.delivery_note, item.delivery_note_item), as_dict=1)

			sle_totals = sle_totals[0] if sle_totals else None

			if sle_totals:
				qty = flt(sle_totals.actual_qty) or transaction_qty or 1
				cost_rate = flt(sle_totals.stock_value_difference) / qty
			else:
				cost_rate = 0

		else:
			from erpnext.stock.utils import get_incoming_rate
			args = frappe._dict({
				"item_code": item.item_code,
				"warehouse": item.warehouse,
				"batch_no": item.batch_no,
				"serial_no": item.serial_no,
				"posting_date": self.posting_date,
				"posting_time": self.posting_time,
				"qty": item.qty,
				"voucher_type": self.doctype,
				"voucher_no": self.name,
				"company": self.company,
			})
			cost_rate = get_incoming_rate(args, raise_error_if_no_rate=False)

		return cost_rate

	def adjust_rate_for_claim_item(self, source_row, target_row):
		if not source_row.get("claim_customer"):
			return

		if source_row.discount_amount:
			self.adjust_rate_for_claim_discount_item(source_row, target_row)
		else:
			self.adjust_rate_for_claim_free_item(source_row, target_row)

	def adjust_rate_for_claim_discount_item(self, source_row, target_row):
		bill_to = self.get("bill_to") or self.get("customer")
		if bill_to == source_row.claim_customer:
			target_row.price_list_rate = source_row.discount_amount
			target_row.rate = source_row.discount_amount
			target_row.margin_rate_or_amount = 0
			target_row.discount_percentage = 0
			target_row.discount_amount = 0

	def adjust_rate_for_claim_free_item(self, source_row, target_row):
		bill_to = self.get("bill_to") or self.get("customer")
		if bill_to and bill_to != source_row.claim_customer:
			target_row.price_list_rate = 0
			target_row.rate = 0
			target_row.margin_rate_or_amount = 0
			target_row.discount_percentage = 0
			target_row.discount_amount = 0

	def validate_zero_outstanding(self):
		super().validate_zero_outstanding()

		if not self.get("is_return") and self.get("is_opening") != "Yes":
			bill_to = self.get("bill_to") or self.customer

			if self.get("project"):
				project_details = frappe.db.get_value("Project", self.project,
					["cash_billing", "insurance_company"], as_dict=1) or frappe._dict()

				if (
					project_details.cash_billing
					and self.outstanding_amount != 0
					and (not project_details.insurance_company or bill_to != project_details.insurance_company)
				):
					frappe.throw(_("Outstanding Amount must be 0 for Cash {0}").format(
						frappe.get_desk_link("Project", self.project),
					))

			cash_billing = frappe.get_cached_value("Customer", bill_to, "cash_billing")
			if cash_billing and self.outstanding_amount != 0:
				frappe.throw(_("Outstanding Amount must be 0 for Cash Customer {0}").format(
					frappe.utils.get_link_to_form("Customer", bill_to),
				))

	def get_billed_qty_map(self, billing_data, item_ref_field):
		billed_qty_map = {}
		depreciation_type_qty = {}

		for d in billing_data:
			item_row_name = d.get(item_ref_field)

			bill_to = d.bill_to or d.customer
			so_row = self.getone("items", {"name": item_row_name})
			claim_customer = so_row.claim_customer if so_row else None

			depreciation_type = add_depreciation_type_qty(depreciation_type_qty.setdefault(item_row_name, {}), d)

			if (
				depreciation_type != "Depreciation Amount Only"
				and (not claim_customer or bill_to == claim_customer)
				and not d.for_depreciation_qty
			):
				billed_qty_map.setdefault(item_row_name, 0)
				billed_qty_map[item_row_name] += d.qty

		for row_name, depreciation_types in depreciation_type_qty.items():
			if not has_depreciation_invoices(depreciation_types):
				billed_qty_map[row_name] = 0

		return billed_qty_map

	def validate_coupon_code(self):
		if not self.get("coupon_code"):
			return

		from erpnext.accounts.doctype.pricing_rule.utils import validate_coupon_code
		validate_coupon_code(self.coupon_code)

	def update_coupon_code(self, transaction_type):
		if not self.get("coupon_code"):
			return

		already_updated = False
		if self.doctype != "Sales Order":
			sales_orders = set([d.sales_order for d in self.get("items") if d.get("sales_order")])
			already_updated = frappe.db.exists("Sales Order", {
				"coupon_code": self.coupon_code, "name": ["in", sales_orders], "docstatus": 1,
			})

		if already_updated:
			return

		from erpnext.accounts.doctype.pricing_rule.utils import update_coupon_code_count
		update_coupon_code_count(self.coupon_code, transaction_type)

	def reset_sales_team(self, sales_person):
		if not self.meta.has_field("sales_team"):
			return

		row = self.sales_team[0] if self.sales_team else frappe.new_doc("Sales Team")
		row.update({
			"sales_person": sales_person,
			"allocated_percentage": 100,
		})

		self.sales_team = []
		self.append("sales_team", row)
		self.calculate_sales_team_contribution(self.get("base_net_total"))

	def make_tax_gl_entries(self, gl_entries):
		_billing_party_type, billing_party, billing_party_name = self.get_billing_party()

		for tax in self.get("taxes"):
			if flt(tax.base_tax_amount_after_discount_amount):
				account_currency = get_account_currency(tax.account_head)
				gl_entries.append(
					self.get_gl_dict({
						"account": tax.account_head,
						"against": billing_party_name or billing_party,
						"credit": flt(tax.base_tax_amount_after_discount_amount,
							tax.precision("tax_amount_after_discount_amount")),
						"credit_in_account_currency": (flt(tax.base_tax_amount_after_discount_amount,
							tax.precision("base_tax_amount_after_discount_amount")) if account_currency == self.company_currency else
							flt(tax.tax_amount_after_discount_amount, tax.precision("tax_amount_after_discount_amount"))),
						"cost_center": tax.cost_center or self.cost_center,
					}, account_currency, item=tax),
				)

	def make_advance_reversal_gl_entries(self, gl_entries):
		debit_to = self.get_party_account()
		billing_party_type, billing_party, billing_party_name = self.get_billing_party()

		for tax in self.get("taxes"):
			if flt(tax.base_advance_tax):
				reference_no = set([adv.reference_name for adv in self.advances if adv.advance_tax])
				reference_no = ", ".join(reference_no)

				account_currency = get_account_currency(tax.account_head)
				gl_entries.append(
					self.get_gl_dict({
						"account": tax.account_head,
						"against": billing_party_name or billing_party,
						"debit": flt(tax.base_advance_tax, tax.precision("tax_amount_after_discount_amount")),
						"debit_in_account_currency": (
							flt(tax.base_advance_tax, tax.precision("base_advance_tax"))
							if account_currency == self.company_currency else
							flt(tax.advance_tax, tax.precision("advance_tax"))
						),
						"cost_center": tax.cost_center or self.cost_center,
						"reference_no": reference_no,
					}, account_currency, item=tax),
				)

				gl_entries.append(
					self.get_gl_dict({
						"account": debit_to,
						"party_type": billing_party_type,
						"party": billing_party,
						"against": tax.account_head,
						"credit": flt(tax.base_advance_tax, self.precision("grand_total")),
						"credit_in_account_currency": (
							flt(tax.base_advance_tax, self.precision("grand_total"))
							if account_currency == self.company_currency else
							flt(tax.advance_tax, self.precision("grand_total"))
						),
						"against_voucher": self.get("return_against")
							if cint(self.get("is_return")) and self.get("return_against") else self.name,
						"against_voucher_type": self.doctype,
						"cost_center": self.get("cost_center"),
						"project": self.get("project"),
						"reference_no": reference_no,
					}, self.party_account_currency, item=self),
				)

	def make_gle_for_rounding_adjustment(self, gl_entries):
		if flt(self.rounding_adjustment, self.precision("rounding_adjustment")) and self.base_rounding_adjustment:
			_billing_party_type, billing_party, billing_party_name = self.get_billing_party()

			round_off_account, round_off_cost_center = get_round_off_account_and_cost_center(self.company)
			round_off_account_currency = get_account_currency(round_off_account)

			gl_entries.append(
				self.get_gl_dict({
					"account": round_off_account,
					"against": billing_party_name or billing_party,
					"credit_in_account_currency": (
						flt(self.base_rounding_adjustment, self.precision("base_rounding_adjustment"))
						if round_off_account_currency == self.company_currency
						else flt(self.rounding_adjustment, self.precision("rounding_adjustment"))
					),
					"credit": flt(self.base_rounding_adjustment, self.precision("base_rounding_adjustment")),
					"cost_center": self.cost_center or round_off_cost_center,
				}, round_off_account_currency, item=self))


@frappe.whitelist()
def update_customer_name_from_master(doctype: str, name: str):
	from erpnext.accounts.party import get_party_name

	if doctype not in ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice"):
		frappe.throw(_("DocType {0} not allowed").format(doctype))

	doc = frappe.get_doc(doctype, name)

	if doc.docstatus != 1:
		frappe.throw(_("{0} {1} is not submitted").format(doctype, name))

	doc.check_permission("submit")

	doc._doc_before_save = frappe.get_doc(doc.as_dict())

	if doc.doctype == "Quotation":
		party_type = doc.party_type
		party = doc.party_name
	else:
		party_type = "Customer"
		party = doc.get("customer")

	if party_type and party:
		doc.customer_name = get_party_name(party_type, party)
		doc.db_set("customer_name", doc.customer_name)

	if doc.get("bill_to"):
		doc.bill_to_name = get_party_name("Customer", doc.bill_to)
		doc.db_set("bill_to_name", doc.bill_to_name)

	if doc.meta.has_field("title"):
		doc.run_method("set_title")
		if doc.get("title"):
			doc.db_set("title", doc.get("title"))

	doc.notify_update()
	doc.save_version()


@frappe.whitelist()
def update_applies_to_details_from_master(doctype: str, name: str):
	if doctype not in ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice"):
		frappe.throw(_("DocType {0} not allowed").format(doctype))

	doc = frappe.get_doc(doctype, name)

	if doc.docstatus != 1:
		frappe.throw(_("{0} {1} is not submitted").format(doctype, name))

	doc.check_permission("submit")
	doc._doc_before_save = frappe.get_doc(doc.as_dict())

	doc.set_missing_applies_to_details()
	doc.db_update()

	doc.notify_update()
	doc.save_version()


def add_depreciation_type_qty(depreciation_type_qty, d):
	"""Add an invoice row's qty to its depreciation type in depreciation_type_qty and return the type"""
	depreciation_type = d.depreciation_type
	if not depreciation_type or d.ignore_depreciation:
		depreciation_type = "No Depreciation"

	depreciation_type_qty.setdefault(depreciation_type, 0)
	depreciation_type_qty[depreciation_type] += d.qty

	if (
		depreciation_type == "After Depreciation Amount"
		and (flt(d.depreciation_percentage) or flt(d.underinsurance_percentage))
	):
		depreciation_type_qty.setdefault(AFTER_DEPRECIATION_WITH_CUSTOMER_SHARE, 0)
		depreciation_type_qty[AFTER_DEPRECIATION_WITH_CUSTOMER_SHARE] += d.qty

	return depreciation_type


def has_depreciation_invoices(depreciation_type_qty):
	"""Whether a row billed with depreciation has both its invoices: the customer's depreciation amount and the
	insurer's amount after depreciation. At 0% depreciation and underinsurance the customer's share is nothing,
	so the insurer's invoice is enough."""
	if "No Depreciation" in depreciation_type_qty:
		return True

	depreciation_qty = flt(depreciation_type_qty.get("Depreciation Amount Only"), 6)
	after_depreciation_qty = flt(depreciation_type_qty.get("After Depreciation Amount"), 6)
	if not after_depreciation_qty:
		return False

	return bool(depreciation_qty) or not flt(depreciation_type_qty.get(AFTER_DEPRECIATION_WITH_CUSTOMER_SHARE), 6)
