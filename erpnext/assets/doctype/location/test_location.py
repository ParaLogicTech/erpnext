# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import json

import frappe
from frappe.tests import IntegrationTestCase

test_records = frappe.get_test_records("Location")


class TestLocation(IntegrationTestCase):
	def test_ancestor_collects_descendant_features(self):
		from erpnext.assets.doctype.location.location import compute_area

		locations = ["Basil Farm", "Division 1", "Field 1", "Block 1"]
		area = 0
		formatted_locations = []

		for location in locations:
			doc = frappe.get_doc("Location", location)
			doc.save()
			# a saved location also holds its descendants' features, only its own count here
			own_features = [d for d in json.loads(doc.location)["features"] if not d["properties"].get("child_feature")]
			area += compute_area(own_features)
			for feature in own_features:
				feature["properties"].update({"child_feature": True, "feature_of": location})
			formatted_locations.extend(own_features)

		test_location = frappe.get_doc("Location", "Test Location Area")
		test_location.save()

		test_location_features = json.loads(test_location.get("location"))["features"]
		ordered_test_location_features = sorted(test_location_features, key=lambda x: x["properties"]["feature_of"])
		ordered_formatted_locations = sorted(formatted_locations, key=lambda x: x["properties"]["feature_of"])

		self.assertEqual(ordered_formatted_locations, ordered_test_location_features)
		self.assertAlmostEqual(area, test_location.get("area"))


class TestLocationTree(IntegrationTestCase):
	def test_get_children(self):
		from erpnext.assets.doctype.location.location import get_children

		children = get_children("Location", "Field 1")
		self.assertEqual([(d.value, d.expandable) for d in children], [("Block 1", 0)])
