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
from erpnext.stock.get_item_details import get_item_details

CONDITION_ITEM = "_Test Item Default Rule Condition"
DOC_CONDITION_ITEM = "_Test Item Default Rule Document Condition"
CONDITION_WAREHOUSE = "_Test Warehouse 1 - _TC"
ITEM_CODE_CONDITION_ITEM = "_Test Item Default Rule Item Code Condition"
GLOBAL_DEFAULTS = {
	"default_warehouse": "_Test Warehouse - _TC",
	"default_rejected_warehouse": "_Test Warehouse 1 - _TC",
	"item_group": "_Test Item Group",
}


class TestItemDefaultRule(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()

		make_condition_rule(CONDITION_ITEM, "not args.get('project')")
		make_condition_rule(
			ITEM_CODE_CONDITION_ITEM,
			f"item_code == '{ITEM_CODE_CONDITION_ITEM}' and item.name == '{ITEM_CODE_CONDITION_ITEM}'",
		)
		# is_new() is a Document method, so the condition fails if doc is a dict copy
		make_condition_rule(DOC_CONDITION_ITEM, "doc.is_new() and args.get('customer') == '_Test Customer'")

	def test_filter_sort_without_a_required_filter(self):
		# A required filter that isn't in filter_sort goes last
		rules = [
			frappe._dict(required_filters=["brand"], brand="_Test Brand", default_warehouse="_Test Warehouse 1 - _TC"),
			frappe._dict(required_filters=["item_code"], item_code="_Test Item", default_warehouse="_Test Warehouse - _TC"),
		]
		self.assertEqual(get_default_values_dict(rules, filter_sort=["item_code"]).default_warehouse, "_Test Warehouse - _TC")

	def test_global_defaults_not_filled_in(self):
		set_global_defaults(self, GLOBAL_DEFAULTS)

		rule = frappe.get_doc({
			"doctype": "Item Default Rule",
			"item_default_rule_name": "_Test Rule Without Warehouse",
			"company": "_Test Company",
			"brand": "_Test Brand",
			"default_supplier": "_Test Supplier",
		}).insert()
		rule.reload()
		for fieldname in GLOBAL_DEFAULTS:
			self.assertFalse(rule.get(fieldname), fieldname)

		# chosen ones are kept, also when they are the global defaults
		rule = frappe.get_doc({
			"doctype": "Item Default Rule",
			"item_default_rule_name": "_Test Rule With Warehouse",
			"company": "_Test Company",
			"brand": "_Test Brand",
			**GLOBAL_DEFAULTS,
		}).insert()
		rule.reload()
		for fieldname, value in GLOBAL_DEFAULTS.items():
			self.assertEqual(rule.get(fieldname), value)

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

	def test_condition_reused_with_filled_stock_availability_cache(self):
		# a document's rows share this cache, keyed by tuples
		transaction = frappe._dict(company="_Test Company", stock_availability_cache={})

		with count_condition_evaluations() as evaluations, item_default_values_cache():
			self.assertEqual(get_condition_warehouse(CONDITION_ITEM, transaction), CONDITION_WAREHOUSE)
			transaction.stock_availability_cache["_Test Item", "_Test Warehouse - _TC"] = 1
			self.assertEqual(get_condition_warehouse(CONDITION_ITEM, transaction), CONDITION_WAREHOUSE)

		self.assertEqual(evaluations(), 1)

	def test_condition_evaluated_when_transaction_cannot_be_keyed(self):
		transaction = frappe._dict(company="_Test Company", other={("a", "b"): 1})

		with count_condition_evaluations() as evaluations, item_default_values_cache():
			self.assertEqual(get_condition_warehouse(CONDITION_ITEM, transaction), CONDITION_WAREHOUSE)
			self.assertEqual(get_condition_warehouse(CONDITION_ITEM, transaction), CONDITION_WAREHOUSE)

		self.assertEqual(evaluations(), 2)

	def test_sales_order_rows_with_condition_rule(self):
		so = frappe.new_doc("Sales Order")
		so.update({
			"company": "_Test Company",
			"customer": "_Test Customer",
			"transaction_date": frappe.utils.nowdate(),
			"delivery_date": frappe.utils.nowdate(),
			"currency": "INR",
			"conversion_rate": 1,
		})
		row = so.append("items", {"item_code": CONDITION_ITEM, "qty": 1, "rate": 100})

		# as a later row sees the cache after an earlier row filled it
		parent_dict = so.get_item_details_parent_args()
		parent_dict.stock_availability_cache = {("covered", "_Test Item", "_Test Warehouse - _TC"): {}}

		so.set_missing_item_details_for_row(row, parent_dict=parent_dict)
		self.assertEqual(row.warehouse, CONDITION_WAREHOUSE)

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

	def test_get_item_details_reuses_condition_values(self):
		args = {
			"item_code": CONDITION_ITEM,
			"company": "_Test Company",
			"doctype": "Sales Order",
			"customer": "_Test Customer",
			"currency": "_Test Currency",
			"conversion_rate": 1,
		}

		with count_condition_evaluations() as cached_evaluations:
			cached = get_item_details(args.copy())
		# the same function without the cache block
		with count_condition_evaluations() as uncached_evaluations:
			uncached = get_item_details.__wrapped__(args.copy())

		self.assertEqual(cached.warehouse, CONDITION_WAREHOUSE)
		self.assertEqual(cached, uncached)
		self.assertLess(cached_evaluations(), uncached_evaluations())

	def test_condition_gets_document_transaction_as_it_is(self):
		doc = frappe.new_doc("Sales Order")
		doc.update({"company": "_Test Company", "customer": "_Test Customer"})

		with count_condition_evaluations() as evaluations, item_default_values_cache():
			self.assertEqual(get_condition_warehouse(DOC_CONDITION_ITEM, doc), CONDITION_WAREHOUSE)
			# a Document transaction isn't cached
			self.assertEqual(get_condition_warehouse(DOC_CONDITION_ITEM, doc), CONDITION_WAREHOUSE)

		self.assertEqual(evaluations(), 2)


def set_global_defaults(test, values):
	old_values = frappe.defaults.get_defaults()
	for key, value in values.items():
		frappe.db.set_default(key, value)
		test.addCleanup(frappe.db.set_default, key, old_values.get(key))

	frappe.local.new_doc_templates.clear()
	test.addCleanup(frappe.local.new_doc_templates.clear)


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
