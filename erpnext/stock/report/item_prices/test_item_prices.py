# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.pricing_rule.test_pricing_rule import delete_existing_pricing_rules
from erpnext.stock.report.item_prices.item_prices import (
	execute,
	get_comparison_ratio_field,
	set_item_pl_rate,
	set_multiple_item_pl_rate,
)

ITEM = "_Test Item Prices Item"
OTHER_ITEM = "_Test Item Prices Other Item"
STANDARD = "_Test Item Prices Standard"
OTHER = "_Test Item Prices Other"
DATE = "2026-06-15"


class TestItemPrices(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		if not frappe.db.exists("Brand", "_Test Item Prices Brand"):
			frappe.get_doc({"doctype": "Brand", "brand": "_Test Item Prices Brand"}).insert()
		make_item(ITEM, {
			"is_stock_item": 1, "stock_uom": "_Test UOM", "alt_uom": "_Test UOM 1", "alt_uom_size": 5,
			"brand": "_Test Item Prices Brand",
		})
		make_item(OTHER_ITEM, {"is_stock_item": 0, "stock_uom": "_Test UOM"})
		for price_list in (STANDARD, OTHER):
			if not frappe.db.exists("Price List", price_list):
				frappe.get_doc({
					"doctype": "Price List", "price_list_name": price_list, "currency": "INR", "selling": 1, "buying": 1,
				}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_item_prices")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_prices")
		frappe.db.set_single_value("Selling Settings", "selling_price_list", STANDARD)
		frappe.db.set_single_value("Buying Settings", "buying_price_list", OTHER)
		delete_existing_pricing_rules()

	def test_prices(self):
		make_price(STANDARD, 80, valid_from="2025-01-01", valid_upto="2025-12-31")
		make_price(STANDARD, 100, valid_from="2026-01-01")
		make_price(OTHER, 120)

		columns, data = run_report(price_list_1=OTHER, show_valid_from=1)
		row = data[0]
		self.assertEqual((row.item_code, row.uom, row.print_in_price_list), (ITEM, "_Test UOM", 1))
		self.assertEqual((row.standard_rate, row.price_list_rate, row.print_rate), (100, 100, 100))
		self.assertEqual((row.rate__test_item_prices_other, row.rate_diff__test_item_prices_other), (120, 20))
		self.assertEqual(row.rate_old__test_item_prices_standard, 80)
		self.assertEqual(str(row.standard_rate_valid_from), "2026-01-01")
		self.assertEqual(row[get_comparison_ratio_field(STANDARD, OTHER)], 100 / 120)
		# Nothing in stock or on order, so all of the rate is margin
		self.assertEqual(row.margin_rate, 100)

		fieldnames = [c["fieldname"] for c in columns]
		for fieldname in ("standard_rate", "standard_rate_valid_from", "rate__test_item_prices_other", "valid_from__test_item_prices_other", get_comparison_ratio_field(STANDARD, OTHER)):
			self.assertIn(fieldname, fieldnames)

		with patch("erpnext.stock.report.item_prices.item_prices._", side_effect=lambda message, *args, **kwargs: message) as translate:
			run_report(show_valid_from=1)
		translate.assert_any_call("Valid From {0}")

		# Buying uses the Buying Settings price list as the standard
		row = run_report(buying_selling="Buying")[1][0]
		self.assertEqual(row.standard_rate, 120)

		# Before the current price, the old one applies
		row = run_report(date="2025-06-01")[1][0]
		self.assertEqual(row.standard_rate, 80)

	def test_uoms(self):
		make_price(STANDARD, 100)
		make_price(OTHER, 100)
		make_price(OTHER, 25, uom="_Test UOM 1")

		row = run_report(default_uom="Contents UOM")[1][0]
		self.assertEqual((row.uom, row.alt_uom_size), ("_Test UOM 1", 1))
		self.assertEqual(row.standard_rate, 20)
		# A price in the shown UOM comes first
		self.assertEqual(row.rate__test_item_prices_other, 25)

		row = run_report(uom="_Test UOM")[1][0]
		self.assertEqual((row.uom, row.alt_uom_size, row.rate__test_item_prices_other), ("_Test UOM", 5, 100))

		row = run_report(default_uom="Stock UOM")[1][0]
		self.assertEqual(row.uom, "_Test UOM")

	def test_stock_and_purchase_orders(self):
		from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_price(STANDARD, 100)
		make_stock_entry(item_code=ITEM, target="_Test Warehouse - _TC", qty=10, rate=50)
		create_purchase_order(item_code=ITEM, qty=5, rate=60)

		row = run_report()[1][0]
		self.assertEqual((row.actual_qty, row.valuation_rate, row.po_qty, row.po_lc_rate), (10, 50, 5, 60))
		self.assertEqual((row.balance_qty, row.avg_lc_rate), (15, 800 / 15))
		self.assertAlmostEqual(row.margin_rate, (100 - 800 / 15))

		# In the Contents UOM
		row = run_report(default_uom="Contents UOM")[1][0]
		self.assertEqual((row.actual_qty, row.po_qty), (50, 25))

		row = run_report(only_prices=1)[1][0]
		self.assertEqual((row.actual_qty, row.po_qty), (0, 0))

	def test_pricing_rules(self):
		make_price(STANDARD, 100)
		make_price(OTHER, 200)
		make_rule(for_price_list=STANDARD, rate_or_discount="Discount Percentage", discount_percentage=10,
			margin_type="Percentage", margin_rate_or_amount=20, rule_description="Ten off")
		# For every price list, by brand
		make_rule(apply_on="Brand", rate_or_discount="Discount Amount", discount_amount=30, min_qty=5)

		row = run_report()[1][0]
		self.assertEqual((row.rate_with_margin, row.discount_percentage, row.pricing_rule_rate), (120, 10, 108))
		self.assertEqual((row.print_price_list_rate, row.print_rate, row.pricing_rule_description), (120, 108, "Ten off"))
		self.assertFalse(row.pricing_rule_conditional)
		# The price list specific rule wins for the standard price list, the brand rule applies to the other
		self.assertEqual((row.pr_rate__test_item_prices_other, row.pr_discount_amount__test_item_prices_other), (170, 30))
		self.assertTrue(row.pr_conditional__test_item_prices_other)

		# Rules for another customer don't apply
		make_rule(for_price_list=OTHER, rate_or_discount="Rate", rate=150, applicable_for="Customer", customer="_Test Customer 1")
		row = run_report(selected_price_list=OTHER, customer="_Test Customer")[1][0]
		self.assertEqual(row.pricing_rule_rate, 170)
		row = run_report(selected_price_list=OTHER, customer="_Test Customer 1")[1][0]
		self.assertEqual(row.pricing_rule_rate, 150)

	def test_pricing_rule_priority(self):
		make_price(STANDARD, 100)
		make_rule(for_price_list=STANDARD, rate_or_discount="Rate", rate=90, priority="9")
		make_rule(for_price_list=STANDARD, rate_or_discount="Rate", rate=80, priority="10")
		make_rule(for_price_list=STANDARD, rate_or_discount="Rate", rate=95)

		# Priorities compare as numbers, as when the rules are applied
		row = run_report()[1][0]
		self.assertEqual(row.pricing_rule_rate, 80)

	def test_pricing_rule_latest_valid_from(self):
		make_price(STANDARD, 100)
		older = {"rate": 70, "valid_from": "2026-01-01"}
		newer = {"rate": 60, "valid_from": "2026-03-01"}

		# Same priority: the rule valid from the latest date wins, whichever was made first
		for rules in [(older, newer), (newer, older)]:
			with self.subTest(first=rules[0]["valid_from"]):
				frappe.db.savepoint("before_valid_from_rules")
				for rule in rules:
					make_rule(for_price_list=STANDARD, rate_or_discount="Rate", priority="5", **rule)
				self.assertEqual(run_report()[1][0].pricing_rule_rate, 60)
				frappe.db.rollback(save_point="before_valid_from_rules")

	def test_free_items_and_groups(self):
		make_price(STANDARD, 100)
		make_rule(apply_on="Item Group", item_group="All Item Groups", price_or_product_discount="Product",
			same_item=1, buy_qty=3, free_qty=1)

		row = run_report()[1][0]
		self.assertEqual((row.pricing_rule_free_item, row.pricing_rule_buy_qty, row.pricing_rule_free_qty, row.pricing_rule_free_item_uom), (
			ITEM, 3, 1, "_Test UOM",
		))
		self.assertEqual(row.print_rate, 100)

	def test_filters(self):
		make_price(STANDARD, 100)

		self.assertEqual(item_codes(item_code=None, brand="_Test Item Prices Brand"), [ITEM])
		self.assertEqual(item_codes(item_code=None, item_group="Products", brand="_Test Item Prices Brand", customer_provided_items="Exclude Customer Provided Items"), [ITEM])
		self.assertEqual(item_codes(item_code=None, brand="_Test Item Prices Brand", customer_provided_items="Customer Provided Items Only"), [])

		# Items without a price can be left out
		frappe.db.set_value("Item", OTHER_ITEM, "brand", "_Test Item Prices Brand")
		self.assertEqual(sorted(item_codes(item_code=None, brand="_Test Item Prices Brand")), sorted([ITEM, OTHER_ITEM]))
		self.assertEqual(item_codes(item_code=None, brand="_Test Item Prices Brand", filter_items_without_price=1), [ITEM])

		# A template shows its variants
		frappe.db.set_value("Item", OTHER_ITEM, "variant_of", ITEM)
		frappe.db.set_value("Item", ITEM, "has_variants", 1)
		self.assertEqual(sorted(item_codes()), sorted([ITEM, OTHER_ITEM]))

		# The customer's price list is the one selected
		frappe.db.set_value("Customer", "_Test Customer", "default_price_list", OTHER)
		columns = run_report(item_code=OTHER_ITEM, customer="_Test Customer")[0]
		self.assertEqual([c["fieldname"] for c in columns if c.get("price_list")], ["standard_rate", "rate__test_item_prices_other"])

		# Without a price list, all the selling price lists
		frappe.db.set_value("Price List", OTHER, "enabled", 0)
		self.assertNotIn("rate__test_item_prices_other", [c["fieldname"] for c in run_report(filter_price_list_by="Enabled")[0]])
		self.assertIn("rate__test_item_prices_other", [c["fieldname"] for c in run_report(filter_price_list_by="Disabled")[0]])

	def test_set_item_pl_rate(self):
		frappe.clear_messages()
		set_item_pl_rate("2026-01-01", ITEM, STANDARD, 0)
		self.assertIn("because rate is 0", str(frappe.get_message_log()))
		self.assertFalse(get_prices())

		set_item_pl_rate("2026-01-01", ITEM, STANDARD, 100, uom="_Test UOM")
		self.assertEqual(get_prices(), [("2026-01-01", None, 100, "_Test UOM")])

		# The same rate, in another UOM
		frappe.clear_messages()
		set_item_pl_rate("2026-03-01", ITEM, STANDARD, 20, uom="_Test UOM 1")
		self.assertIn("because it is the same", str(frappe.get_message_log()))

		# A new rate closes the previous one
		set_item_pl_rate("2026-03-01", ITEM, STANDARD, 110, uom="_Test UOM")
		self.assertEqual(get_prices(), [("2026-01-01", "2026-02-28", 100, "_Test UOM"), ("2026-03-01", None, 110, "_Test UOM")])

		# On the same date the price is updated
		set_item_pl_rate("2026-03-01", ITEM, STANDARD, 115, uom="_Test UOM")
		self.assertEqual(get_prices()[-1], ("2026-03-01", None, 115, "_Test UOM"))

		# Before a later price, the new one ends where that one starts
		set_item_pl_rate("2026-02-01", ITEM, STANDARD, 105, uom="_Test UOM")
		self.assertEqual(get_prices(), [
			("2026-01-01", "2026-01-31", 100, "_Test UOM"),
			("2026-02-01", "2026-02-28", 105, "_Test UOM"),
			("2026-03-01", None, 115, "_Test UOM"),
		])

		set_multiple_item_pl_rate("2026-04-01", STANDARD, json.dumps([{"item_code": ITEM, "price_list_rate": 120, "uom": "_Test UOM"}]))
		self.assertEqual(get_prices()[-1], ("2026-04-01", None, 120, "_Test UOM"))

		# With filters, the report rows come back
		data = set_item_pl_rate("2026-05-01", ITEM, STANDARD, 125, uom="_Test UOM", filters=json.dumps({"buying_selling": "Selling", "date": "2026-05-15"}))[1]
		self.assertEqual(data[0].standard_rate, 125)

	def test_party_prices(self):
		from erpnext.stock.report.item_prices.item_prices import _set_item_pl_rate

		set_item_pl_rate("2026-01-01", ITEM, STANDARD, 100, uom="_Test UOM")
		_set_item_pl_rate("2026-02-01", ITEM, STANDARD, 90, uom="_Test UOM", party_type="Customer", party="_Test Customer")

		# The general price stays, the customer gets its own
		self.assertEqual(get_prices(), [("2026-01-01", None, 100, "_Test UOM")])
		self.assertEqual(get_prices(customer="_Test Customer"), [("2026-02-01", None, 90, "_Test UOM")])

		# Customer prices aren't in the report
		self.assertEqual(run_report(date="2026-03-01")[1][0].standard_rate, 100)


def run_report(**filters):
	filters = {"buying_selling": "Selling", "item_code": ITEM, "date": DATE, **filters}
	return execute(filters)


def item_codes(**filters):
	return [d.item_code for d in run_report(**filters)[1]]


def make_price(price_list, rate, uom="_Test UOM", valid_from="2026-01-01", valid_upto=None, item_code=ITEM):
	return frappe.get_doc({
		"doctype": "Item Price", "item_code": item_code, "price_list": price_list, "price_list_rate": rate,
		"uom": uom, "valid_from": valid_from, "valid_upto": valid_upto,
	}).insert()


def make_rule(apply_on="Item Code", **values):
	child = {"Item Code": ("items", "item_code", ITEM), "Brand": ("brands", "brand", "_Test Item Prices Brand"),
		"Item Group": ("item_groups", "item_group", values.pop("item_group", None))}[apply_on]
	return frappe.get_doc({
		"doctype": "Pricing Rule",
		"title": f"_Test Item Prices Rule {frappe.generate_hash(length=6)}",
		"company": "_Test Company",
		"currency": "INR",
		"apply_on": apply_on,
		"selling": 1,
		"price_or_product_discount": "Price",
		# New rules start today, after the report date
		"valid_from": "2026-01-01",
		child[0]: [{child[1]: child[2]}],
		**values,
	}).insert()


def get_prices(customer=None):
	return [(str(d.valid_from), str(d.valid_upto) if d.valid_upto else None, d.price_list_rate, d.uom) for d in frappe.get_all("Item Price",
		filters={"item_code": ITEM, "price_list": STANDARD, "customer": customer},
		fields=["valid_from", "valid_upto", "price_list_rate", "uom"], order_by="valid_from")]
