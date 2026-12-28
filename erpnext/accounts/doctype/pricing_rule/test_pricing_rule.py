# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


from unittest.mock import patch

import frappe
from frappe import MandatoryError
from frappe.tests import IntegrationTestCase, change_settings

from erpnext.accounts.doctype.pricing_rule.pricing_rule import apply_pricing_rule, remove_pricing_rules
from erpnext.accounts.doctype.pricing_rule.utils import get_qty_amount_data_for_cumulative
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.get_item_details import get_item_details


class TestPricingRule(IntegrationTestCase):
	def setUp(self):
		delete_existing_pricing_rules()

	def tearDown(self):
		delete_existing_pricing_rules()

	def test_pricing_rule_for_discount(self):
		test_record = {
			"doctype": "Pricing Rule",
			"title": "_Test Pricing Rule",
			"apply_on": "Item Code",
			"items": [{
				"item_code": "_Test Item",
			}],
			"currency": "USD",
			"selling": 1,
			"rate_or_discount": "Discount Percentage",
			"rate": 0,
			"discount_percentage": 10,
			"company": "_Test Company",
		}
		frappe.get_doc(test_record.copy()).insert()

		args = frappe._dict({
			"item_code": "_Test Item",
			"company": "_Test Company",
			"price_list": "_Test Price List",
			"currency": "_Test Currency",
			"doctype": "Sales Order",
			"conversion_rate": 1,
			"price_list_currency": "_Test Currency",
			"plc_conversion_rate": 1,
			"order_type": "Sales",
			"customer": "_Test Customer",
			"name": None,
		})
		details = get_item_details(args)
		self.assertEqual(details.get("discount_percentage"), 10)

		prule = frappe.get_doc(test_record.copy())
		prule.applicable_for = "Customer"
		prule.title = "_Test Pricing Rule for Customer"
		self.assertRaises(MandatoryError, prule.insert)

		prule.customer = "_Test Customer"
		prule.discount_percentage = 20
		prule.insert()
		details = get_item_details(args)
		self.assertEqual(details.get("discount_percentage"), 20)

		prule = frappe.get_doc(test_record.copy())
		prule.apply_on = "Item Group"
		prule.items = []
		prule.append("item_groups", {
			"item_group": "All Item Groups",
		})
		prule.title = "_Test Pricing Rule for Item Group"
		prule.discount_percentage = 15
		prule.insert()

		args.customer = "_Test Customer 1"
		details = get_item_details(args)
		self.assertEqual(details.get("discount_percentage"), 10)

		prule = frappe.get_doc(test_record.copy())
		prule.applicable_for = "Campaign"
		prule.campaign = "_Test Campaign"
		prule.title = "_Test Pricing Rule for Campaign"
		prule.discount_percentage = 5
		prule.priority = 8
		prule.insert()

		args.campaign = "_Test Campaign"
		details = get_item_details(args)
		self.assertEqual(details.get("discount_percentage"), 5)

		frappe.db.sql("update `tabPricing Rule` set priority=NULL where campaign='_Test Campaign'")
		from erpnext.accounts.doctype.pricing_rule.utils import MultiplePricingRuleConflict
		self.assertRaises(MultiplePricingRuleConflict, get_item_details, args)

		args.item_code = "_Test Item 2"
		details = get_item_details(args)
		self.assertEqual(details.get("discount_percentage"), 15)

	def test_pricing_rule_for_margin(self):
		test_record = {
			"doctype": "Pricing Rule",
			"title": "_Test Pricing Rule",
			"apply_on": "Item Code",
			"items": [{
				"item_code": "_Test FG Item 2",
			}],
			"selling": 1,
			"currency": "USD",
			"rate_or_discount": "Discount Percentage",
			"rate": 0,
			"margin_type": "Percentage",
			"margin_rate_or_amount": 10,
			"company": "_Test Company",
		}
		frappe.get_doc(test_record.copy()).insert()

		item_price = frappe.get_doc({
			"doctype": "Item Price",
			"price_list": "_Test Price List 2",
			"item_code": "_Test FG Item 2",
			"price_list_rate": 100,
		})

		item_price.insert(ignore_permissions=True)

		args = frappe._dict({
			"item_code": "_Test FG Item 2",
			"company": "_Test Company",
			"price_list": "_Test Price List",
			"currency": "_Test Currency",
			"doctype": "Sales Order",
			"conversion_rate": 1,
			"price_list_currency": "_Test Currency",
			"plc_conversion_rate": 1,
			"order_type": "Sales",
			"customer": "_Test Customer",
			"name": None,
		})
		details = get_item_details(args)
		self.assertEqual(details.get("margin_type"), "Percentage")
		self.assertEqual(details.get("margin_rate_or_amount"), 10)

	def test_mixed_conditions_for_item_group(self):
		# the setup wizard creates these groups, the test site doesn't have them
		for item_group in ("Products", "Seed"):
			if not frappe.db.exists("Item Group", item_group):
				frappe.get_doc({
					"doctype": "Item Group",
					"item_group_name": item_group,
					"parent_item_group": "All Item Groups",
				}).insert()

		for item in ["Mixed Cond Item 1", "Mixed Cond Item 2"]:
			make_item(item, {"item_group": "Products"})
			make_item_price(item, "_Test Price List", 100)

		test_record = {
			"doctype": "Pricing Rule",
			"title": "_Test Pricing Rule for Item Group",
			"apply_on": "Item Group",
			"item_groups": [
				{
					"item_group": "Products",
				},
				{
					"item_group": "Seed",
				},
			],
			"selling": 1,
			"mixed_conditions": 1,
			"currency": "USD",
			"rate_or_discount": "Discount Percentage",
			"discount_percentage": 10,
			"applicable_for": "Customer Group",
			"customer_group": "All Customer Groups",
			"company": "_Test Company",
		}
		frappe.get_doc(test_record.copy()).insert()

		args = frappe._dict({
			"item_code": "Mixed Cond Item 1",
			"item_group": "Products",
			"company": "_Test Company",
			"price_list": "_Test Price List",
			"currency": "_Test Currency",
			"doctype": "Sales Order",
			"conversion_rate": 1,
			"price_list_currency": "_Test Currency",
			"plc_conversion_rate": 1,
			"order_type": "Sales",
			"customer": "_Test Customer",
			"customer_group": "_Test Customer Group",
			"name": None,
		})
		details = get_item_details(args)
		self.assertEqual(details.get("discount_percentage"), 10)

	def test_pricing_rule_for_variants(self):
		if not frappe.db.exists("Item", "Test Variant PRT"):
			frappe.get_doc({
				"doctype": "Item",
				"item_code": "Test Variant PRT",
				"item_name": "Test Variant PRT",
				"description": "Test Variant PRT",
				"item_group": "_Test Item Group",
				"is_stock_item": 1,
				"variant_of": "_Test Variant Item",
				"default_warehouse": "_Test Warehouse - _TC",
				"stock_uom": "_Test UOM",
				"attributes": [
					{
					  "attribute": "Test Size",
					  "attribute_value": "Medium",
					},
				],
			}).insert()

		frappe.get_doc({
			"doctype": "Pricing Rule",
			"title": "_Test Pricing Rule 1",
			"apply_on": "Item Code",
			"currency": "USD",
			"items": [{
				"item_code": "_Test Variant Item",
			}],
			"selling": 1,
			"rate_or_discount": "Discount Percentage",
			"rate": 0,
			"discount_percentage": 7.5,
			"company": "_Test Company",
		}).insert()

		args = frappe._dict({
			"item_code": "Test Variant PRT",
			"company": "_Test Company",
			"price_list": "_Test Price List",
			"currency": "_Test Currency",
			"doctype": "Sales Order",
			"conversion_rate": 1,
			"price_list_currency": "_Test Currency",
			"plc_conversion_rate": 1,
			"order_type": "Sales",
			"customer": "_Test Customer",
			"name": None,
		})

		details = get_item_details(args)
		self.assertEqual(details.get("discount_percentage"), 7.5)

		# add a new pricing rule for that item code, it should take priority
		frappe.get_doc({
			"doctype": "Pricing Rule",
			"title": "_Test Pricing Rule 2",
			"apply_on": "Item Code",
			"items": [{
				"item_code": "Test Variant PRT",
			}],
			"currency": "USD",
			"selling": 1,
			"rate_or_discount": "Discount Percentage",
			"rate": 0,
			"discount_percentage": 17.5,
			"company": "_Test Company",
		}).insert()

		details = get_item_details(args)
		self.assertEqual(details.get("discount_percentage"), 17.5)

	@change_settings("Selling Settings", {"restrict_price_list_rate": 0})
	def test_pricing_rule_for_stock_qty(self):
		test_record = {
			"doctype": "Pricing Rule",
			"title": "_Test Pricing Rule",
			"apply_on": "Item Code",
			"currency": "USD",
			"items": [{
				"item_code": "_Test Item",
			}],
			"selling": 1,
			"rate_or_discount": "Discount Percentage",
			"rate": 0,
			"min_qty": 5,
			"max_qty": 7,
			"discount_percentage": 17.5,
			"company": "_Test Company",
		}
		frappe.get_doc(test_record.copy()).insert()

		if not frappe.db.get_value("UOM Conversion Detail",
			{"parent": "_Test Item", "uom": "box"}):
			item = frappe.get_doc("Item", "_Test Item")
			item.append("uom_conversion_graph", {
				"from_qty": 1,
				"from_uom": "Box",
				"to_qty": 5,  # conversion factor
				"to_uom": item.stock_uom,
			})
			item.save(ignore_permissions=True)

		# With pricing rule
		so = make_sales_order(item_code="_Test Item", qty=1, uom="Box", do_not_submit=True)
		so.items[0].price_list_rate = 100
		so.submit()
		so = frappe.get_doc("Sales Order", so.name)
		self.assertEqual(so.items[0].discount_percentage, 17.5)
		self.assertEqual(so.items[0].rate, 82.5)

		# Without pricing rule
		so = make_sales_order(item_code="_Test Item", qty=2, uom="Box", do_not_submit=True)
		so.items[0].price_list_rate = 100
		so.submit()
		so = frappe.get_doc("Sales Order", so.name)
		self.assertEqual(so.items[0].discount_percentage, 0)
		self.assertEqual(so.items[0].rate, 100)

	@change_settings("Selling Settings", {"restrict_price_list_rate": 0})
	def test_pricing_rule_with_margin_and_discount(self):
		frappe.delete_doc_if_exists("Pricing Rule", "_Test Pricing Rule")
		make_pricing_rule(selling=1, margin_type="Percentage", margin_rate_or_amount=10, discount_percentage=10)
		si = create_sales_invoice(do_not_save=True)
		si.items[0].price_list_rate = 1000
		si.payment_schedule = []
		si.insert(ignore_permissions=True)

		item = si.items[0]
		self.assertEqual(item.margin_rate_or_amount, 10)
		self.assertEqual(item.rate_with_margin, 1100)
		self.assertEqual(item.discount_percentage, 10)
		self.assertEqual(item.discount_amount, 110)
		self.assertEqual(item.rate, 990)

	def test_pricing_rule_for_product_discount_on_same_item(self):
		frappe.delete_doc_if_exists("Pricing Rule", "_Test Pricing Rule")
		test_record = {
			"doctype": "Pricing Rule",
			"title": "_Test Pricing Rule",
			"apply_on": "Item Code",
			"currency": "USD",
			"items": [{
				"item_code": "_Test Item",
			}],
			"selling": 1,
			"rate_or_discount": "Discount Percentage",
			"rate": 0,
			"min_qty": 0,
			"max_qty": 7,
			"discount_percentage": 17.5,
			"price_or_product_discount": "Product",
			"same_item": 1,
			"free_qty": 1,
			"company": "_Test Company",
		}
		frappe.get_doc(test_record.copy()).insert()

		# With pricing rule
		so = make_sales_order(item_code="_Test Item", qty=1)
		so.load_from_db()
		self.assertEqual(so.items[1].is_free_item, 1)
		self.assertEqual(so.items[1].item_code, "_Test Item")

	def test_pricing_rule_for_product_discount_on_different_item(self):
		frappe.delete_doc_if_exists("Pricing Rule", "_Test Pricing Rule")
		test_record = {
			"doctype": "Pricing Rule",
			"title": "_Test Pricing Rule",
			"apply_on": "Item Code",
			"currency": "USD",
			"items": [{
				"item_code": "_Test Item",
			}],
			"selling": 1,
			"rate_or_discount": "Discount Percentage",
			"rate": 0,
			"min_qty": 0,
			"max_qty": 7,
			"discount_percentage": 17.5,
			"price_or_product_discount": "Product",
			"same_item": 0,
			"free_item": "_Test Item 2",
			"free_qty": 1,
			"company": "_Test Company",
		}
		frappe.get_doc(test_record.copy()).insert()

		# With pricing rule
		so = make_sales_order(item_code="_Test Item", qty=1)
		so.load_from_db()
		self.assertEqual(so.items[1].is_free_item, 1)
		self.assertEqual(so.items[1].item_code, "_Test Item 2")

	def test_cumulative_pricing_rule(self):
		frappe.delete_doc_if_exists("Pricing Rule", "_Test Cumulative Pricing Rule")
		test_record = {
			"doctype": "Pricing Rule",
			"title": "_Test Cumulative Pricing Rule",
			"apply_on": "Item Code",
			"currency": "USD",
			"items": [{
				"item_code": "_Test Item",
			}],
			"is_cumulative": 1,
			"selling": 1,
			"applicable_for": "Customer",
			"customer": "_Test Customer",
			"rate_or_discount": "Discount Percentage",
			"rate": 0,
			"min_amt": 0,
			"max_amt": 10000,
			"discount_percentage": 17.5,
			"price_or_product_discount": "Price",
			"company": "_Test Company",
			"valid_from": frappe.utils.nowdate(),
			"valid_upto": frappe.utils.nowdate(),
		}
		frappe.get_doc(test_record.copy()).insert()

		args = frappe._dict({
			"item_code": "_Test Item",
			"company": "_Test Company",
			"price_list": "_Test Price List",
			"currency": "_Test Currency",
			"doctype": "Sales Invoice",
			"conversion_rate": 1,
			"price_list_currency": "_Test Currency",
			"plc_conversion_rate": 1,
			"order_type": "Sales",
			"customer": "_Test Customer",
			"name": None,
			"transaction_date": frappe.utils.nowdate(),
		})
		details = get_item_details(args)

		self.assertTrue(details)


ITEM_A = "_Test Pricing Rule Item A"
ITEM_B = "_Test Pricing Rule Item B"
FREE_ITEM = "_Test Pricing Rule Free Item"
STOCK_ITEM = "_Test Pricing Rule Stock Item"
PRICE_LIST = "_Test Price List"
WAREHOUSE = "_Test Warehouse - _TC"


class TestPricingRuleApplication(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for item_code in (ITEM_A, ITEM_B, FREE_ITEM):
			make_item(item_code, {"is_stock_item": 0})
		make_item(STOCK_ITEM, {"is_stock_item": 1})

	def setUp(self):
		# The tests set their own price list rates, and the restriction is on by default
		self.enterContext(change_settings("Selling Settings", {"restrict_price_list_rate": 0}))
		frappe.db.savepoint("before_test_pricing_rule")
		self.addCleanup(frappe.db.rollback, save_point="before_test_pricing_rule")
		delete_existing_pricing_rules()
		frappe.local.message_log = []

	def test_pricing_rule_validations(self):
		def make_invalid_rule(**args):
			self.assertRaises(frappe.ValidationError, create_pricing_rule, **args)

		make_invalid_rule(items=[{"item_code": ITEM_A}, {"item_code": ITEM_A}])
		make_invalid_rule(min_qty=10, max_qty=5)
		make_invalid_rule(min_amt=100, max_amt=50)
		make_invalid_rule(selling=0)
		make_invalid_rule(rate_or_discount="Price List Rate")
		make_invalid_rule(valid_from=frappe.utils.add_days(frappe.utils.nowdate(), 1), valid_upto=frappe.utils.nowdate())
		make_invalid_rule(is_cumulative=1)
		make_invalid_rule(rate_or_discount="Rate", rate=-1)
		make_invalid_rule(price_or_product_discount="Product", mixed_conditions=1)
		make_invalid_rule(apply_rule_on_other="Item Code")

		# Max discount allowed on the item
		frappe.db.set_value("Item", ITEM_A, "max_discount", 5)
		# set_value also clears the cached Item, which the rollback doesn't
		self.addCleanup(frappe.db.set_value, "Item", ITEM_A, "max_discount", 0)
		with self.assertRaises(frappe.ValidationError) as cm:
			create_pricing_rule(discount_percentage=10)
		self.assertIn(ITEM_A, str(cm.exception))

		# Selling or Buying must match Applicable For, and the messages are translated before the value is put in
		with patch("erpnext.accounts.doctype.pricing_rule.pricing_rule._", side_effect=lambda message, *args, **kwargs: message) as translate:
			make_invalid_rule(selling=0, buying=1, applicable_for="Customer", customer="_Test Customer")
			make_invalid_rule(selling=1, buying=0, applicable_for="Supplier", supplier="_Test Supplier")
		translate.assert_any_call("Selling must be checked, if Applicable For is selected as {0}")
		translate.assert_any_call("Buying must be checked, if Applicable For is selected as {0}")

		# A Product rule without a free item gives the same item free
		rule = create_pricing_rule(price_or_product_discount="Product", free_qty=1)
		self.assertEqual(rule.same_item, 1)

	def test_price_rules_on_item_details(self):
		make_item_price(ITEM_A, "_Test Price List 2", 80)
		create_pricing_rule(rate_or_discount="Price List Rate", from_price_list="_Test Price List 2",
			margin_type="Percentage", margin_rate_or_amount=10, include_margin_in_price_list_rate=1)
		details = get_item_details(get_item_details_args(ITEM_A))
		self.assertEqual(details.price_list_rate, 88)
		self.assertFalse(details.margin_rate_or_amount)

		delete_existing_pricing_rules()
		create_pricing_rule(rate_or_discount="Rate", rate=70)
		details = get_item_details(get_item_details_args(ITEM_A))
		self.assertEqual((details.price_list_rate, details.discount_percentage), (70, 0))

		delete_existing_pricing_rules()
		create_pricing_rule(rate_or_discount="Discount Amount", discount_amount=15)
		details = get_item_details(get_item_details_args(ITEM_A))
		self.assertEqual(details.discount_amount, 15)

	def test_valuation_rate_rule(self):
		make_stock_entry(item_code=STOCK_ITEM, target=WAREHOUSE, qty=10, basic_rate=60)
		create_pricing_rule(items=[{"item_code": STOCK_ITEM}], rate_or_discount="Valuation Rate")

		details = get_item_details(get_item_details_args(STOCK_ITEM, warehouse=WAREHOUSE))
		self.assertEqual(details.price_list_rate, 60)

	def test_remove_pricing_rules(self):
		discount_rule = create_pricing_rule(discount_percentage=10)
		rate_rule = create_pricing_rule(title="_Test Rate Rule", items=[{"item_code": ITEM_B}],
			rate_or_discount="Rate", rate=70)
		product_rule = create_pricing_rule(title="_Test Product Rule", items=[{"item_code": FREE_ITEM}],
			price_or_product_discount="Product", free_item=ITEM_B, free_qty=1)

		out = remove_pricing_rules(frappe.as_json([
			{"item_code": ITEM_A, "pricing_rules": discount_rule.name, "discount_percentage": 10},
			{"item_code": ITEM_B, "pricing_rules": rate_rule.name, "price_list_rate": 100},
			{"item_code": FREE_ITEM, "pricing_rules": product_rule.name},
		]))

		self.assertEqual((out[0].discount_percentage, out[0].pricing_rules, out[0].pricing_rule_removed), (0, "", True))
		self.assertEqual((out[1].price_list_rate, out[1].pricing_rule_removed), (100, True))
		self.assertEqual((out[2].remove_free_item, out[2].free_item_pricing_rule), (ITEM_B, product_rule.name))

		# A rule that prevents ignoring isn't removed
		frappe.db.set_value("Pricing Rule", discount_rule.name, "prevent_ignore_pricing_rule", 1)
		frappe.clear_document_cache("Pricing Rule", discount_rule.name)
		out = remove_pricing_rules([{"item_code": ITEM_A, "pricing_rules": discount_rule.name, "discount_percentage": 10}])
		self.assertEqual(out[0].pricing_rules, discount_rule.name)
		self.assertFalse(out[0].pricing_rule_removed)

	def test_ignore_pricing_rule(self):
		create_pricing_rule(discount_percentage=10)
		so = make_test_sales_order([(ITEM_A, 1, 100)], ignore_pricing_rule=1)
		self.assertEqual(so.items[0].discount_percentage, 0)
		self.assertFalse(so.items[0].pricing_rules)

		# Unless the rule prevents it
		create_pricing_rule(title="_Test Prevent Ignore", items=[{"item_code": ITEM_B}], discount_percentage=5,
			prevent_ignore_pricing_rule=1)
		so = make_test_sales_order([(ITEM_B, 1, 100)], ignore_pricing_rule=1)
		self.assertEqual(so.items[0].discount_percentage, 5)

	def test_apply_pricing_rule_from_form(self):
		discount_rule = create_pricing_rule(discount_percentage=10, min_qty=10)
		rate_rule = create_pricing_rule(title="_Test Rate Rule", items=[{"item_code": ITEM_B}],
			rate_or_discount="Rate", rate=70)

		def apply(items, **args):
			# The form sends both as JSON
			form_args = get_item_details_args(None, **args)
			form_args["items"] = [{
				"doctype": "Sales Order Item",
				"name": f"row-{i}",
				"conversion_factor": 1,
				"price_list_rate": 100,
				**item,
			} for i, item in enumerate(items)]
			return apply_pricing_rule(frappe.as_json(form_args), frappe.as_json({"doctype": "Sales Order"}))

		# The minimum quantity is checked in stock units: 1 box of 12 reaches 10
		out = apply([
			{"item_code": ITEM_A, "qty": 1, "conversion_factor": 12},
			{"item_code": ITEM_B, "qty": 1},
		])
		self.assertEqual([d.name for d in out], ["row-0", "row-1"])
		self.assertEqual((out[0].discount_percentage, out[0].pricing_rules),
			(10, discount_rule.name))
		self.assertEqual((out[1].price_list_rate, out[1].pricing_rules), (70, rate_rule.name))

		out = apply([{"item_code": ITEM_A, "qty": 9}])
		self.assertFalse(out[0].pricing_rules)

		# Ignoring pricing rules takes off the ones already applied
		out = apply([{"item_code": ITEM_A, "qty": 12, "pricing_rules": discount_rule.name, "discount_percentage": 10}],
			ignore_pricing_rule=1)
		self.assertEqual((out[0].discount_percentage, out[0].pricing_rules), (0, ""))

		# Material Requests get no pricing rules
		self.assertEqual(apply([{"item_code": ITEM_A, "qty": 12}], doctype="Material Request"), [])

	def test_rule_on_other_item(self):
		# Buy 2 of A, get 10% off B
		create_pricing_rule(apply_rule_on_other="Item Code", other_item_code=ITEM_B, min_qty=2, discount_percentage=10)

		so = make_test_sales_order([(ITEM_A, 2, 100), (ITEM_B, 1, 50)])
		self.assertEqual([d.discount_percentage for d in so.items], [0, 10])
		self.assertEqual(so.items[1].rate, 45)

		so = make_test_sales_order([(ITEM_A, 1, 100), (ITEM_B, 1, 50)])
		self.assertEqual([d.discount_percentage for d in so.items], [0, 0])

	def test_mix_and_match_free_items(self):
		# Buy 2 of A or B, get the cheapest one free
		create_pricing_rule(items=[{"item_code": ITEM_A}, {"item_code": ITEM_B}], price_or_product_discount="Product",
			mixed_conditions=1, mix_and_match=1, buy_qty=2, free_qty=1, free_qty_recursive=1)

		so = make_test_sales_order([(ITEM_A, 2, 100), (ITEM_B, 1, 50)])
		self.assertEqual([(d.item_code, d.qty, d.is_free_item, d.rate) for d in so.items], [
			(ITEM_A, 2, 0, 100),
			(ITEM_B, 1, 1, 0),
		])

		# With 6 in all, 2 are free: B, then the next cheapest, A, split into a paid and a free row
		so.items[0].qty = 5
		so.save()
		self.assertEqual([(d.item_code, d.qty, d.is_free_item) for d in so.items], [
			(ITEM_A, 4, 0),
			(ITEM_A, 1, 1),
			(ITEM_B, 1, 1),
		])
		self.assertEqual(so.grand_total, 400)

		# Below the minimum, nothing is free and the free rows turn back into paid rows
		so.items[0].qty = 1
		so.remove(so.items[1])
		so.save()
		self.assertEqual([(d.item_code, d.qty, d.is_free_item) for d in so.items], [(ITEM_A, 1, 0), (ITEM_B, 1, 0)])

	def test_mix_and_match_free_qty_modes(self):
		def get_free_qty(**rule):
			delete_existing_pricing_rules()
			create_pricing_rule(items=[{"item_code": ITEM_A}, {"item_code": ITEM_B}], price_or_product_discount="Product",
				mixed_conditions=1, mix_and_match=1, **rule)
			so = make_test_sales_order([(ITEM_A, 4, 100), (ITEM_B, 2, 50)])
			return sum(d.qty for d in so.items if d.is_free_item)

		# 6 items: one free; every other one free; one free for every 2 bought
		self.assertEqual(get_free_qty(free_qty=1), 1)
		self.assertEqual(get_free_qty(free_qty=1, free_qty_recursive=1), 3)
		self.assertEqual(get_free_qty(buy_qty=2, free_qty=1, free_qty_recursive=1), 2)

	def test_free_item_at_a_rate(self):
		make_item_price(FREE_ITEM, PRICE_LIST, 100)
		create_pricing_rule(price_or_product_discount="Product", free_item=FREE_ITEM, free_qty=1, free_item_rate=30)

		so = make_test_sales_order([(ITEM_A, 1, 100)])
		free_row = [d for d in so.items if d.is_free_item][0]
		self.assertEqual((free_row.price_list_rate, free_row.rate, free_row.discount_percentage, free_row.discount_amount),
			(100, 30, 70, 70))

	def test_free_rows_removed_with_their_rule(self):
		create_pricing_rule(price_or_product_discount="Product", free_item=FREE_ITEM, free_qty=1)
		so = make_test_sales_order([(ITEM_A, 1, 100), (ITEM_B, 1, 100)])
		self.assertEqual([(d.item_code, d.is_free_item) for d in so.items], [(ITEM_A, 0), (FREE_ITEM, 1), (ITEM_B, 0)])

		# A duplicate free row is merged
		so.append("items", so.items[1].as_dict(), position=-1).name = None
		so.save()
		self.assertEqual([(d.item_code, d.is_free_item) for d in so.items], [(ITEM_A, 0), (FREE_ITEM, 1), (ITEM_B, 0)])

		# Without the item that earned it, the free row goes
		so.remove(so.items[0])
		so.save()
		self.assertEqual([(d.item_code, d.idx) for d in so.items], [(ITEM_B, 1)])

	def test_validate_applied_rule(self):
		create_pricing_rule(discount_percentage=10, validate_applied_rule=1)
		create_pricing_rule(title="_Test Rate Rule", items=[{"item_code": ITEM_B}], rate_or_discount="Rate", rate=70,
			validate_applied_rule=1)

		def make_order(item_code, discount_percentage=0):
			# Rate and discount as the form sends them
			so = make_sales_order(item_list=[{"item_code": item_code, "qty": 1, "price_list_rate": 100,
				"discount_percentage": discount_percentage, "rate": 100 - discount_percentage, "warehouse": WAREHOUSE,
			}], selling_price_list=PRICE_LIST, do_not_save=True)
			so.insert()
			messages = [str(m) for m in frappe.local.message_log]
			frappe.local.message_log = []
			return so, any("is not applied" in m for m in messages)

		# The rule isn't applied, only checked: a lower discount or higher rate gets a warning
		so, warned = make_order(ITEM_A, discount_percentage=5)
		self.assertEqual((so.items[0].discount_percentage, warned), (5, True))
		so, warned = make_order(ITEM_A, discount_percentage=15)
		self.assertEqual((so.items[0].discount_percentage, warned), (15, False))
		so, warned = make_order(ITEM_B, discount_percentage=20)
		self.assertEqual((so.items[0].rate, warned), (80, True))
		so, warned = make_order(ITEM_B, discount_percentage=40)
		self.assertEqual((so.items[0].rate, warned), (60, False))

		# Free items must be on the order
		delete_existing_pricing_rules()
		create_pricing_rule(price_or_product_discount="Product", free_item=FREE_ITEM, free_qty=1, validate_applied_rule=1)
		so, warned = make_order(ITEM_A)
		self.assertEqual(([d.item_code for d in so.items], warned), ([ITEM_A], True))

	def test_mix_and_match_validate_applied_rule(self):
		create_pricing_rule(items=[{"item_code": ITEM_A}, {"item_code": ITEM_B}], price_or_product_discount="Product",
			mixed_conditions=1, mix_and_match=1, buy_qty=2, free_qty=1, free_qty_recursive=1, validate_applied_rule=1)

		so = make_test_sales_order([(ITEM_A, 2, 100), (ITEM_B, 1, 50)])
		self.assertFalse(any(d.is_free_item for d in so.items))
		self.assertTrue(any("is not applied" in str(m) for m in frappe.local.message_log))

	def test_transaction_rules(self):
		create_pricing_rule(apply_on="Transaction", items=[], min_amt=100, discount_percentage=5)
		so = make_test_sales_order([(ITEM_A, 2, 100)])
		self.assertEqual(so.additional_discount_percentage, 5)
		self.assertEqual(so.grand_total, 190)

		# Free item for the whole transaction
		delete_existing_pricing_rules()
		create_pricing_rule(apply_on="Transaction", items=[], min_amt=100, price_or_product_discount="Product",
			free_item=FREE_ITEM, free_qty=2)
		so = make_test_sales_order([(ITEM_A, 2, 100)])
		self.assertEqual([(d.item_code, d.qty, d.is_free_item) for d in so.items], [(ITEM_A, 2, 0), (FREE_ITEM, 2, 1)])

	def test_qty_suggestion(self):
		create_pricing_rule(min_qty=10, discount_percentage=10, threshold_percentage=20, rule_description="Bulk Discount")

		so = make_test_sales_order([(ITEM_A, 9, 100)])
		self.assertEqual(so.items[0].discount_percentage, 0)
		self.assertTrue(any("If you sell 10" in str(m) for m in frappe.local.message_log))

	def test_cumulative_qty_in_warehouse(self):
		rule = create_pricing_rule(is_cumulative=1, warehouse=WAREHOUSE, discount_percentage=5,
			valid_from=frappe.utils.nowdate(), valid_upto=frappe.utils.nowdate())
		# Only submitted orders count
		make_test_sales_order([(ITEM_A, 3, 100)]).submit()

		qty, amount = get_qty_amount_data_for_cumulative(rule, frappe._dict({"doctype": "Sales Order"}), [ITEM_A])
		# The rule's own 5% discount applies to the order
		self.assertEqual((qty, amount), (3, 285))

		# Orders from another warehouse don't count
		qty, amount = get_qty_amount_data_for_cumulative(
			frappe._dict(rule.as_dict(), warehouse="_Test Warehouse 1 - _TC"),
			frappe._dict({"doctype": "Sales Order"}),
			[ITEM_A],
		)
		self.assertEqual((qty, amount), (0, 0))


def create_pricing_rule(**args):
	doc = frappe.new_doc("Pricing Rule")
	doc.update({
		"title": "_Test Pricing Rule",
		"company": "_Test Company",
		"currency": "INR",
		"apply_on": "Item Code",
		"items": [{"item_code": ITEM_A}],
		"selling": 1,
		"price_or_product_discount": "Price",
		"rate_or_discount": "Discount Percentage",
	})
	doc.update(args)
	doc.insert()
	return doc


def get_item_details_args(item_code, **args):
	return frappe._dict({
		"item_code": item_code,
		"company": "_Test Company",
		"price_list": PRICE_LIST,
		"currency": "INR",
		"price_list_currency": "INR",
		"conversion_rate": 1,
		"plc_conversion_rate": 1,
		"doctype": "Sales Order",
		"customer": "_Test Customer",
		"transaction_date": frappe.utils.nowdate(),
		"qty": 1,
		"name": None,
		**args,
	})


def make_test_sales_order(items, **args):
	so = make_sales_order(item_list=[{
		"item_code": item_code,
		"qty": qty,
		"rate": rate,
		"price_list_rate": rate,
		"warehouse": WAREHOUSE,
	} for item_code, qty, rate in items], selling_price_list=PRICE_LIST, do_not_save=True)
	so.update(args)
	so.insert()
	return so


def make_item_price(item, price_list_name, item_price):
	frappe.get_doc({
		"doctype": "Item Price",
		"price_list": price_list_name,
		"item_code": item,
		"price_list_rate": item_price,
	}).insert()


def make_pricing_rule(**args):
	args = frappe._dict(args)

	doc = frappe.get_doc({
		"doctype": "Pricing Rule",
		"title": args.title or "_Test Pricing Rule",
		"company": args.company or "_Test Company",
		"apply_on": args.apply_on or "Item Code",
		"applicable_for": args.applicable_for,
		"selling": args.selling or 0,
		"currency": "USD",
		"buying": args.buying or 0,
		"min_qty": args.min_qty or 0.0,
		"max_qty": args.max_qty or 0.0,
		"rate_or_discount": args.rate_or_discount or "Discount Percentage",
		"discount_percentage": args.discount_percentage or 0.0,
		"rate": args.rate or 0.0,
		"margin_type": args.margin_type,
		"margin_rate_or_amount": args.margin_rate_or_amount or 0.0,
	})

	apply_on = doc.apply_on.replace(" ", "_").lower()
	child_table = {"Item Code": "items", "Item Group": "item_groups", "Brand": "brands"}
	doc.append(child_table.get(doc.apply_on), {
		apply_on: args.get(apply_on) or "_Test Item",
	})

	doc.insert(ignore_permissions=True)
	if args.get(apply_on) and apply_on != "item_code":
		doc.db_set(apply_on, args.get(apply_on))

	applicable_for = doc.applicable_for.replace(" ", "_").lower()
	if args.get(applicable_for):
		doc.db_set(applicable_for, args.get(applicable_for))


def delete_existing_pricing_rules():
	for doctype in ["Pricing Rule", "Pricing Rule Item Code",
		"Pricing Rule Item Group", "Pricing Rule Brand"]:

		frappe.db.sql("delete from `tab{0}`".format(doctype))
