# Copyright (c) 2022, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.setup.doctype.item_default_rule import item_default_rule
from erpnext.setup.doctype.item_default_rule.item_default_rule import (
	get_default_values_dict,
	get_item_default_values,
	item_default_values_cache,
)
from erpnext.stock.doctype.item.test_item import make_item

CONDITION_ITEM = "_Test Item Default Rule Condition"
CONDITION_WAREHOUSE = "_Test Warehouse 1 - _TC"
ITEM_CODE_CONDITION_ITEM = "_Test Item Default Rule Item Code Condition"


class TestItemDefaultRule(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()

		make_condition_rule(CONDITION_ITEM, "not args.get('project')")
		make_condition_rule(
			ITEM_CODE_CONDITION_ITEM,
			f"item_code == '{ITEM_CODE_CONDITION_ITEM}' and item.name == '{ITEM_CODE_CONDITION_ITEM}'",
		)

	def test_filter_sort_without_a_required_filter(self):
		# A required filter that isn't in filter_sort goes last
		rules = [
			frappe._dict(required_filters=["brand"], brand="_Test Brand", default_warehouse="_Test Warehouse 1 - _TC"),
			frappe._dict(required_filters=["item_code"], item_code="_Test Item", default_warehouse="_Test Warehouse - _TC"),
		]
		self.assertEqual(get_default_values_dict(rules, filter_sort=["item_code"]).default_warehouse, "_Test Warehouse - _TC")

	def test_condition_reused_within_cache_block(self):
		transaction = frappe._dict(company="_Test Company")

		with count_condition_evaluations() as evaluations, item_default_values_cache():
			self.assertEqual(get_condition_warehouse(CONDITION_ITEM, transaction), CONDITION_WAREHOUSE)
			self.assertEqual(get_condition_warehouse(CONDITION_ITEM, transaction), CONDITION_WAREHOUSE)
			# the item code and the Item give the same key
			item = frappe.get_cached_doc("Item", CONDITION_ITEM)
			self.assertEqual(get_condition_warehouse(item, transaction), CONDITION_WAREHOUSE)

		self.assertEqual(evaluations(), 1)

	def test_condition_evaluated_again_when_transaction_changes(self):
		transaction = frappe._dict(company="_Test Company")

		with count_condition_evaluations() as evaluations, item_default_values_cache():
			self.assertEqual(get_condition_warehouse(CONDITION_ITEM, transaction), CONDITION_WAREHOUSE)

			# a change to the same dict is seen
			transaction.project = "_Test Project"
			self.assertNotEqual(get_condition_warehouse(CONDITION_ITEM, transaction), CONDITION_WAREHOUSE)

			transaction.project = None
			self.assertEqual(get_condition_warehouse(CONDITION_ITEM, transaction), CONDITION_WAREHOUSE)

		self.assertEqual(evaluations(), 3)

	def test_condition_not_reused_outside_cache_block(self):
		transaction = frappe._dict(company="_Test Company")

		with count_condition_evaluations() as evaluations:
			with item_default_values_cache():
				get_condition_warehouse(CONDITION_ITEM, transaction)

			get_condition_warehouse(CONDITION_ITEM, transaction)
			get_condition_warehouse(CONDITION_ITEM, transaction)

		self.assertEqual(evaluations(), 3)

	def test_nested_cache_block_keeps_outer_cache(self):
		transaction = frappe._dict(company="_Test Company")

		with count_condition_evaluations() as evaluations, item_default_values_cache():
			get_condition_warehouse(CONDITION_ITEM, transaction)
			with item_default_values_cache():
				get_condition_warehouse(CONDITION_ITEM, transaction)

			# leaving the inner block doesn't end the outer one
			get_condition_warehouse(CONDITION_ITEM, transaction)

		self.assertEqual(evaluations(), 1)

	def test_condition_sees_item_code_for_item_code_and_item(self):
		transaction = frappe._dict(company="_Test Company")
		item = frappe.get_cached_doc("Item", ITEM_CODE_CONDITION_ITEM)

		self.assertEqual(get_condition_warehouse(ITEM_CODE_CONDITION_ITEM, transaction), CONDITION_WAREHOUSE)
		self.assertEqual(get_condition_warehouse(item, transaction), CONDITION_WAREHOUSE)

	def test_only_rules_setting_the_field(self):
		transaction = frappe._dict(company="_Test Company")

		# The item's only rule sets a warehouse, with a condition: asked for a supplier, it isn't evaluated
		with count_condition_evaluations() as evaluations:
			self.assertIsNone(get_item_default_values(CONDITION_ITEM, transaction, fieldname="default_supplier")
				.get("default_supplier"))
		self.assertEqual(evaluations(), 0)

		# Asked for the warehouse, the same as without a field
		self.assertEqual(get_item_default_values(CONDITION_ITEM, transaction, fieldname="default_warehouse")
			.get("default_warehouse"), CONDITION_WAREHOUSE)


def make_condition_rule(item_code, condition):
	make_item(item_code, {"is_stock_item": 0})
	if not frappe.db.exists("Item Default Rule", item_code):
		frappe.get_doc({
			"doctype": "Item Default Rule",
			"item_default_rule_name": item_code,
			"item_code": item_code,
			"company": "_Test Company",
			"condition": condition,
			"default_warehouse": CONDITION_WAREHOUSE,
		}).insert()


def get_condition_warehouse(item, transaction):
	return get_item_default_values(item, transaction).get("default_warehouse")


@contextmanager
def count_condition_evaluations():
	"""Yields a function that counts evaluations of rules with a condition (rules without one are passed too)"""
	with patch.object(
		item_default_rule,
		"evaluate_item_default_rule_condition",
		wraps=item_default_rule.evaluate_item_default_rule_condition,
	) as evaluate:
		yield lambda: sum(1 for call in evaluate.call_args_list if call.args[0].get("condition"))
