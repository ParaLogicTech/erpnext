# Copyright (c) 2022, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.setup.doctype.item_default_rule.item_default_rule import get_default_values_dict


class TestItemDefaultRule(FrappeTestCase):
	def test_filter_sort_without_a_required_filter(self):
		# A required filter that isn't in filter_sort goes last
		rules = [
			frappe._dict(required_filters=["brand"], brand="_Test Brand", default_warehouse="_Test Warehouse 1 - _TC"),
			frappe._dict(required_filters=["item_code"], item_code="_Test Item", default_warehouse="_Test Warehouse - _TC"),
		]
		self.assertEqual(get_default_values_dict(rules, filter_sort=["item_code"]).default_warehouse, "_Test Warehouse - _TC")
