# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import json
import math
from itertools import permutations

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.setup.doctype.uom_conversion_factor.uom_conversion_factor import UOMConversionGraph


class TestUOMConversionFactor(IntegrationTestCase):
	def test_standard_conversions_are_consistent(self):
		# the setup wizard adds these without checking them
		data_file = frappe.get_app_path("erpnext", "setup", "setup_wizard", "data", "uom_conversion_data.json")
		with open(data_file) as f:
			conversions = json.load(f)

		graph = UOMConversionGraph()
		for d in conversions:
			graph.add_conversion(d["from_uom"], d["to_uom"], d["value"])

		inconsistent = []
		for from_uom, to_uom in permutations(graph.uoms, 2):
			factors = []
			for path in graph.get_all_paths(from_uom, to_uom):
				factors.append(math.prod(step for _uom, step in path))

			# the values are rounded, so they differ slightly
			if factors and max(factors) / min(factors) > 1.0001:
				inconsistent.append((from_uom, to_uom, factors))

		self.assertEqual(inconsistent, [])
