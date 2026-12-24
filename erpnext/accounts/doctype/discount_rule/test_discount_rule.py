# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.discount_rule.discount_rule import (
	clear_discount_rule_cache,
	get_applicable_rules,
	get_discount_rule_values,
	get_discount_rule_values_dict,
	get_discount_rule_values_for_filters,
	get_filters_dict,
)
from erpnext.stock.doctype.item.test_item import make_item

COMPANY = "_Test Company"
ITEM = "_Test Discount Rule Item"
OTHER_ITEM = "_Test Discount Rule Other Item"
MODEL = "_Test Discount Rule Model"


class TestDiscountRule(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Brand", "_Test Discount Rule Brand"):
			frappe.get_doc({"doctype": "Brand", "brand": "_Test Discount Rule Brand"}).insert()
		make_item(ITEM, {"is_stock_item": 0, "item_group": "_Test Item Group Desktops", "brand": "_Test Discount Rule Brand"})
		make_item(OTHER_ITEM, {"is_stock_item": 0, "item_group": "_Test Item Group"})
		make_item(MODEL, {"is_stock_item": 0, "item_group": "_Test Item Group Desktops", "brand": "_Test Discount Rule Brand"})

	def setUp(self):
		# The cached list of rule names outlives the rollback
		self.addCleanup(clear_discount_rule_cache)
		frappe.db.savepoint("before_test_discount_rule")
		self.addCleanup(frappe.db.rollback, save_point="before_test_discount_rule")

	def test_validations(self):
		make_rule(5, item_code=ITEM)
		self.assertRaises(frappe.ValidationError, make_rule, 10, item_code=ITEM)
		make_rule(10, item_code=ITEM, customer="_Test Customer")

		for max_discount in (-1, 101):
			self.assertRaises(frappe.ValidationError, make_rule, max_discount, item_code=OTHER_ITEM)

		# Saving a rule refreshes the cached rules
		rule = make_rule(20)
		self.assertEqual(max_discount_for(OTHER_ITEM), 20)
		rule.max_discount = 25
		rule.save()
		self.assertEqual(max_discount_for(OTHER_ITEM), 25)

	def test_item_and_item_group(self):
		make_rule(30)
		make_rule(20, item_group="_Test Item Group")
		make_rule(15, item_group="_Test Item Group Desktops")
		make_rule(10, item_code=ITEM)

		# The most specific rule wins: item, then the nearest item group, then any
		self.assertEqual(max_discount_for(ITEM), 10)
		self.assertEqual(max_discount_for(MODEL), 15)
		self.assertEqual(max_discount_for(OTHER_ITEM), 20)
		filters = {"company": COMPANY, "customer_group": "_Test Customer Group", "territory": "_Test Territory"}
		self.assertEqual(get_discount_rule_values_for_filters(filters).max_discount, 30)

		# Without a customer, rules with the default customer group and territory don't apply
		self.assertEqual(get_discount_rule_values(ITEM, {"company": COMPANY}), {})

		# A variant gets its template's rule
		frappe.db.set_value("Item", MODEL, "variant_of", ITEM)
		# Item caches outlive the rollback
		self.addCleanup(frappe.db.set_value, "Item", MODEL, "variant_of", None)
		self.assertEqual(max_discount_for(MODEL), 10)

		# Its own rule comes first
		make_rule(5, item_code=MODEL)
		self.assertEqual(max_discount_for(MODEL), 5)

	def test_customer_filters(self):
		make_rule(30, customer_group="All Customer Groups")
		make_rule(25, territory="_Test Territory")
		make_rule(20, customer_group="_Test Customer Group")
		make_rule(10, customer="_Test Customer")

		self.assertEqual(max_discount_for(ITEM, customer="_Test Customer"), 10)
		self.assertEqual(max_discount_for(ITEM, customer="_Test Customer 1"), 20)

		# Rules matching more filters come first
		make_rule(5, customer_group="_Test Customer Group", territory="_Test Territory")
		self.assertEqual(max_discount_for(ITEM, customer="_Test Customer 1"), 5)

		# The customer comes from Bill To, or a Quotation's party
		self.assertEqual(max_discount_for(ITEM, customer="_Test Customer 1", bill_to="_Test Customer"), 10)
		quotation = {"doctype": "Quotation", "company": COMPANY, "quotation_to": "Customer", "party_name": "_Test Customer"}
		self.assertEqual(get_discount_rule_values(ITEM, quotation).max_discount, 10)

	def test_user_and_role(self):
		make_rule(30, role="System Manager")
		make_rule(20, user="Administrator")
		make_rule(40, role="Accounts User")

		self.assertEqual(max_discount_for(ITEM), 20)

		# Another user's roles
		with patch.object(frappe, "get_roles", return_value=["Accounts User"]):
			self.assertEqual(max_discount_for(ITEM, user="test@example.com"), 40)
		with patch.object(frappe, "get_roles", return_value=["Sales User"]):
			self.assertIsNone(max_discount_for(ITEM, user="test@example.com"))

	def test_brand_and_company(self):
		make_rule(20, brand="_Test Discount Rule Brand")
		make_rule(10, brand="_Test Discount Rule Brand", company="_Test Company 1")

		self.assertEqual(max_discount_for(ITEM), 20)
		self.assertIsNone(max_discount_for(OTHER_ITEM))
		self.assertEqual(get_discount_rule_values(ITEM, {"company": "_Test Company 1", "customer": "_Test Customer"}).max_discount, 10)

	def test_applies_to(self):
		brand_rule = make_rule(30, applies_to_item_brand="_Test Discount Rule Brand")
		make_rule(20, applies_to_item_group="_Test Item Group Desktops")
		make_rule(10, applies_to_item=MODEL)

		# The applies-to item first, then its brand, then its item group
		self.assertEqual(max_discount_for(ITEM, applies_to_item=MODEL), 10)
		self.assertEqual(max_discount_for(ITEM, applies_to_item=ITEM), 30)
		brand_rule.delete()
		self.assertEqual(max_discount_for(ITEM, applies_to_item=ITEM), 20)
		self.assertIsNone(max_discount_for(ITEM, applies_to_item=OTHER_ITEM))
		self.assertIsNone(max_discount_for(ITEM))

	def test_applies_to_item_group_precedence(self):
		make_rule(20, applies_to_item_group="All Item Groups")
		make_rule(10, applies_to_item_group="_Test Item Group Desktops")

		# The nearer group comes first
		rules = get_applicable_rules(ITEM, {"company": COMPANY, "customer": "_Test Customer", "applies_to_item": MODEL})
		lft = {d.applies_to_item_group: d.applies_to_item_group_lft for d in rules}
		self.assertEqual(lft, {
			"All Item Groups": frappe.db.get_value("Item Group", "All Item Groups", "lft"),
			"_Test Item Group Desktops": frappe.db.get_value("Item Group", "_Test Item Group Desktops", "lft"),
		})
		self.assertEqual(max_discount_for(ITEM, applies_to_item=MODEL), 10)

	def test_filters_dict(self):
		so = frappe.new_doc("Sales Order")
		so.company = COMPANY
		so.customer = "_Test Customer"
		filters = get_filters_dict(ITEM, so)

		self.assertEqual((filters.item_code, filters.item_group, filters.brand), (ITEM, "_Test Item Group Desktops", "_Test Discount Rule Brand"))
		self.assertEqual((filters.company, filters.customer, filters.customer_group), (COMPANY, "_Test Customer", "_Test Customer Group"))
		self.assertEqual(filters.user, frappe.session.user)
		self.assertIn("System Manager", filters.role)
		self.assertEqual(get_filters_dict(None, None).item_code, None)

	def test_filter_sort_without_a_required_filter(self):
		# A required filter that isn't in filter_sort goes last
		rules = [
			frappe._dict(required_filters=["brand"], brand="_Test Discount Rule Brand", max_discount=20),
			frappe._dict(required_filters=["item_code"], item_code=ITEM, max_discount=10),
		]
		self.assertEqual(get_discount_rule_values_dict(rules, filter_sort=["item_code"]).max_discount, 10)


def make_rule(max_discount, **filters):
	return frappe.get_doc({
		"doctype": "Discount Rule",
		"discount_rule_name": f"_Test Discount Rule {frappe.generate_hash(length=6)}",
		"company": filters.pop("company", COMPANY),
		"max_discount": max_discount,
		**filters,
	}).insert()


def max_discount_for(item_code, user=None, **transaction):
	# New rules default to the root Customer Group and Territory, so they need a customer
	transaction = {"company": COMPANY, "customer": "_Test Customer 2", **transaction}
	return get_discount_rule_values(item_code, transaction, user=user).get("max_discount")
