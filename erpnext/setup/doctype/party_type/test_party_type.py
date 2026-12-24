# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

from erpnext.setup.doctype.party_type.party_type import get_party_type

# test_records = frappe.get_test_records('Party Type')


class TestPartyType(IntegrationTestCase):
	def test_party_types_of_account_type(self):
		account = frappe.db.get_value("Account", {"company": "_Test Company", "account_type": "Receivable", "is_group": 0})

		party_types = [d[0] for d in get_party_type("Party Type", "", "name", 0, 20, {"account": account})]
		self.assertIn("Customer", party_types)
		self.assertNotIn("Supplier", party_types)

		party_types = [d[0] for d in get_party_type("Party Type", "Supp", "name", 0, 20, None)]
		self.assertEqual(party_types, ["Supplier"])
