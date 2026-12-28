from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

import erpnext


@erpnext.allow_regional
def test_method():
	return "original"


def overridden_method():
	return "overridden"


class TestInit(IntegrationTestCase):
	def tearDown(self):
		frappe.flags.country = None

	@patch.dict(erpnext.regional_overrides, {
		"Pakistan": {"erpnext.tests.test_regional.test_method": "erpnext.tests.test_regional.overridden_method"},
	})
	def test_regional_overrides(self):
		frappe.flags.country = "Pakistan"
		self.assertEqual(test_method(), "overridden")

		frappe.flags.country = "Maldives"
		self.assertEqual(test_method(), "original")
