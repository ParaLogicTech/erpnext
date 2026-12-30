# Copyright (c) 2022, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, cstr
from frappe.utils.caching import request_cache
from frappe.utils.response import json_handler


@request_cache
def get_transaction_filter_fields():
	fields = ["company", "transaction_type"]
	fields += frappe.get_hooks("item_default_rule_transaction_filter_fields")

	hooks = frappe.get_hooks("update_item_default_rule_transaction_filter_fields")
	for method in hooks:
		frappe.get_attr(method)(fields)

	# cached for the request: a tuple, so callers can't change it
	return tuple(fields)


@request_cache
def get_item_filter_fields():
	fields = ["item_code", "item_source", "brand", "item_group"]
	fields += frappe.get_hooks("item_default_rule_item_filter_fields")

	hooks = frappe.get_hooks("update_item_default_rule_item_filter_fields")
	for method in hooks:
		frappe.get_attr(method)(fields)

	# cached for the request: a tuple, so callers can't change it
	return tuple(fields)


def get_filter_fields():
	return get_transaction_filter_fields() + get_item_filter_fields()


class ItemDefaultRule(Document):
	def __setup__(self):
		# otherwise filled from the global defaults of the same name (item_default_rule_list.js does this in the Desk)
		self.dont_update_if_missing = ["default_warehouse", "default_rejected_warehouse", "item_group"]

	def validate(self):
		self.validate_condition()
		self.validate_duplicate()
		self.validate_item_tax()

	def validate_condition(self):
		if not cstr(self.condition).strip():
			return

		try:
			compile(self.condition.strip(), "<condition>", "eval")
		except SyntaxError as e:
			frappe.throw(_("Invalid Condition: {0}").format(str(e)))

	def on_change(self):
		clear_item_default_rule_cache()

	def after_rename(self, old_name, new_name, merge):
		clear_item_default_rule_cache()

	def on_trash(self):
		clear_item_default_rule_cache()

	def validate_duplicate(self):
		filters = {}

		if not self.is_new():
			filters["name"] = ["!=", self.name]

		for f in get_filter_fields():
			if self.get(f):
				filters[f] = self.get(f)
			else:
				filters[f] = ["is", "not set"]

		existing = frappe.get_all("Item Default Rule", filters=filters, fields=["name", "condition"])
		existing = [d for d in existing if cstr(d.condition).strip() == cstr(self.condition).strip()]
		if existing:
			frappe.throw(_("{0} already exists with the same filters")
				.format(frappe.get_desk_link("Item Default Rule", existing[0].name)))

	def validate_item_tax(self):
		"""Check whether Tax Rate is not entered twice for same Tax Type"""
		check_list = []
		for d in self.get("taxes"):
			if d.item_tax_template:
				key = (d.item_tax_template, cstr(d.tax_category))
				if key in check_list:
					frappe.throw(_("{0} entered twice in Item Tax").format(d.item_tax_template))
				else:
					check_list.append(key)

	def get_applicable_rule_dict(self, filters):
		required_filters = self.get_required_filters()

		if required_filters:
			# check if required filters matches
			required_filters_matched = True
			for field, required_value in required_filters.items():
				if field == "item_code":
					if not self.match_item(required_value, filters.get(field)):
						required_filters_matched = False
						break
				elif field == "item_group":
					if not self.match_tree("Item Group", required_value, filters.get(field)):
						required_filters_matched = False
						break
				elif filters.get(field) != required_value:
					required_filters_matched = False
					break
		else:
			# global rule, applicable to all
			required_filters_matched = True

		if required_filters_matched:
			return self.get_rule_match_dict(required_filters)
		else:
			return None

	def match_item(self, required, actual):
		actual_variant_and_template = []
		if actual:
			item_doc = frappe.get_cached_doc("Item", actual)
			actual_variant_and_template.append(actual)
			if item_doc.variant_of:
				actual_variant_and_template.append(item_doc.variant_of)

		return required in actual_variant_and_template

	def match_tree(self, doctype, required, actual):
		meta = frappe.get_meta(doctype)
		parent_field = meta.nsm_parent_field

		actual_ancestors = []
		if actual:
			current_name = actual
			while current_name:
				current_doc = frappe.get_cached_doc(doctype, current_name)
				actual_ancestors.append(current_doc.name)
				current_name = current_doc.get(parent_field)

		return required in actual_ancestors

	def get_required_filters(self):
		required_filters = frappe._dict()
		for f in get_filter_fields():
			if self.get(f):
				required_filters[f] = self.get(f)

		return required_filters

	def get_rule_match_dict(self, required_filters):
		rule_dict = self.as_dict()
		rule_dict.required_filters = required_filters

		if rule_dict.get("item_code"):
			variant_of = frappe.get_cached_value("Item", rule_dict.get("item_code"), "variant_of")
			if variant_of:
				rule_dict["variant_of"] = variant_of

		if rule_dict.get("item_group"):
			rule_dict["item_group_lft"] = frappe.get_cached_value("Item Group", rule_dict.get("item_group"), "lft")

		return rule_dict


def get_item_default_values(item, transaction=None, cache=True, fieldname=None):
	"""fieldname: only rules that set it are matched, for callers that need one value for many items (rules for
	other values, and their conditions, are skipped)"""
	filters = get_filters_dict(item, transaction)
	return get_default_values_for_filters(filters, item=item, transaction=transaction, cache=cache, fieldname=fieldname)


def get_default_values_for_filters(filters, item=None, transaction=None, cache=True, fieldname=None):
	def rules_generator():
		return get_applicable_rules_for_filters(filters, fieldname=fieldname)

	def values_generator():
		return get_default_values_dict(applicable_rules)

	cache_key = get_filters_cache_key(filters, fieldname) if cache else None

	if cache:
		applicable_rules = frappe.local_cache("get_item_default_rules_for_filters", cache_key, rules_generator)
	else:
		applicable_rules = rules_generator()

	# conditions depend on the transaction, so values cannot be cached by filters alone
	if any(cstr(rule.get("condition")).strip() for rule in applicable_rules):
		condition_cache = getattr(frappe.local, "item_default_values_condition_cache", None) if cache else None
		condition_cache_key = (
			get_condition_cache_key(cache_key, item, transaction)
			if condition_cache is not None
			else None
		)
		if condition_cache_key and condition_cache_key in condition_cache:
			return condition_cache[condition_cache_key]

		applicable_rules = [
			rule for rule in applicable_rules
			if evaluate_item_default_rule_condition(rule, item=item, transaction=transaction)
		]
		values = values_generator()

		if condition_cache_key:
			condition_cache[condition_cache_key] = values

		return values
	elif cache:
		return frappe.local_cache("get_item_default_rule_values_for_filters", cache_key, values_generator)
	else:
		return values_generator()


def get_filters_cache_key(filters, fieldname=None):
	key = frappe.as_json(filters, indent=None, separators=(",", ":"))
	return f"{fieldname}:{key}" if fieldname else key


@contextmanager
def item_default_values_cache():
	"""Reuse values from rules with a condition within this block.

	A condition can read the item, the transaction and the user, so values are reused only while all of them are
	unchanged. The block should be short (e.g. one get_item_details call), since a condition can also read data
	that changes later in the request.
	"""
	if getattr(frappe.local, "item_default_values_condition_cache", None) is not None:
		# already inside an outer block
		yield
		return

	frappe.local.item_default_values_condition_cache = {}
	try:
		yield
	finally:
		frappe.local.item_default_values_condition_cache = None


def get_condition_cache_key(filters_cache_key, item, transaction):
	# a Document transaction would have to be serialized with all its rows on every lookup
	if isinstance(transaction, Document):
		return None

	# An item code and an Item are keyed by name: conditions get the cached Item, which doesn't change within a block.
	# A dict is kept whole: it may hold only some of the Item's fields.
	if isinstance(item, Document):
		item = item.name

	# filled while a document's rows are processed, and keyed by tuples
	if isinstance(transaction, dict) and "stock_availability_cache" in transaction:
		transaction = {k: v for k, v in transaction.items() if k != "stock_availability_cache"}

	# not frappe.as_json: its TypeError fallback fails for a list
	try:
		return json.dumps(
			[filters_cache_key, item, transaction, frappe.session.user],
			sort_keys=True,
			default=json_handler,
			separators=(",", ":"),
		)
	except (TypeError, ValueError):
		return None


def evaluate_item_default_rule_condition(rule, item=None, transaction=None):
	from frappe.utils.safe_exec import get_safe_globals

	if not cstr(rule.get("condition")).strip():
		return True

	if isinstance(item, str):
		item = frappe.get_cached_doc("Item", item)

	# the item and transaction document are passed as they are, as for Pricing Rule conditions
	doc = transaction if isinstance(transaction, Document) else None
	args = transaction.as_dict() if doc else frappe._dict(transaction or {})

	eval_globals = get_safe_globals()
	context = frappe._dict({
		"item_code": item.get("name") if item else args.get("item_code"),
		"item": item or frappe._dict(),
		"args": args or frappe._dict(),
		"doc": doc or frappe._dict(),
		"rule": rule,
		"user": frappe.session.user,
	})

	try:
		return bool(frappe.safe_eval(rule.get("condition"), eval_globals, context))
	except Exception:
		return False


def get_default_values_dict(applicable_rules, filter_sort=None):
	def sorting_function(d):
		no_of_matches = len(d.required_filters)
		if cstr(d.get("condition")).strip():
			no_of_matches += 1

		filter_precedences = []
		for k in d.required_filters:
			if k in filter_sort:
				index = filter_sort.index(k)

				if k == "item_code":
					filter_precedences.append((index, cint(not d.get("variant_of"))))
				elif k == "item_group":
					filter_precedences.append((index, -cint(d.item_group_lft)))
				else:
					filter_precedences.append((index,))
			else:
				filter_precedences.append((999999,))

		filter_precedences = sorted(filter_precedences)

		return tuple([-no_of_matches] + filter_precedences)

	# sort: more matches first, precendent filters first
	if not filter_sort:
		filter_sort = get_filter_fields()

	applicable_rules = sorted(applicable_rules, key=lambda d: sorting_function(d))

	rule_meta = frappe.get_meta("Item Default Rule")
	values = frappe._dict()
	for rule in applicable_rules:
		for fieldname, value in rule.items():
			if fieldname in ("item_default_rule_name", "condition"):
				continue
			if fieldname in get_filter_fields():
				continue

			df = rule_meta.get_field(fieldname)
			if not df:
				continue

			is_numeric = df.fieldtype in frappe.model.numeric_fieldtypes
			if is_numeric:
				value_empty = value is None
			else:
				value_empty = not value

			if not value_empty:
				if fieldname == "taxes":
					values.setdefault(fieldname, [])
					values[fieldname] += value
				elif fieldname == "min_margin":
					if rule.get("validate_min_margin") == "Yes" and values.get(fieldname) is None:
						values[fieldname] = value
				elif not values.get(fieldname):
					values[fieldname] = value

	return values


def get_applicable_rules(item, transaction=None):
	filters = get_filters_dict(item, transaction)
	applicable_rules = get_applicable_rules_for_filters(filters)
	return [
		rule for rule in applicable_rules
		if evaluate_item_default_rule_condition(rule, item=item, transaction=transaction)
	]


def get_filters_dict(item, transaction=None):
	if not item:
		item = {}
	if not transaction:
		transaction = {}

	if isinstance(item, str):
		item = frappe.get_cached_doc("Item", item)
	if isinstance(transaction, Document):
		transaction = transaction.as_dict()

	filters = frappe._dict()

	if not item:
		for f in get_filter_fields():
			if transaction.get(f):
				filters[f] = transaction.get(f)
	else:
		for f in get_item_filter_fields():
			if item.get(f):
				filters[f] = item.get(f)
		for f in get_transaction_filter_fields():
			if transaction.get(f):
				filters[f] = transaction.get(f)

	if item:
		filters["item_code"] = item.get("name")
	if "transaction_type_name" in transaction:
		filters["transaction_type"] = transaction.get("transaction_type_name")

	return filters


def get_applicable_rules_for_filters(filters, fieldname=None):
	if not filters:
		filters = frappe._dict()

	rules = get_item_default_rule_docs()
	if fieldname:
		rules = [rule for rule in rules if rule.get(fieldname)]

	applicable_rules = []
	for rule in rules:
		rule_dict = rule.get_applicable_rule_dict(filters)
		if rule_dict:
			applicable_rules.append(rule_dict)

	return applicable_rules


def get_item_default_rule_docs():
	names = get_item_default_rule_names()
	docs = [frappe.get_cached_doc("Item Default Rule", name) for name in names]
	return docs


def get_item_default_rule_names():
	def generator():
		names = [d.name for d in frappe.get_all("Item Default Rule")]
		return names

	return frappe.cache.get_value("item_default_rule_names", generator)


def clear_item_default_rule_cache():
	# Cleared again when the transaction ends: another request may cache the old names before this one commits,
	# and a rollback brings the old names back
	def clear():
		frappe.cache.delete_value("item_default_rule_names")

	clear()
	frappe.db.after_commit.add(clear)
	frappe.db.after_rollback.add(clear)
