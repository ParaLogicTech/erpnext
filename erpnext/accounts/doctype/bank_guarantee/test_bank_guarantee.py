# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import json

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.doctype.bank_guarantee.bank_guarantee import get_vouchar_detials


class TestBankGuarantee(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_bank_guarantee")
		self.addCleanup(frappe.db.rollback, save_point="before_test_bank_guarantee")

	def test_reference_document_details(self):
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

		so = make_sales_order(qty=2, rate=100)

		details = get_vouchar_detials(json.dumps(["grand_total", "customer", "project"]), "Sales Order", so.name)
		self.assertEqual(details, {"grand_total": so.grand_total, "customer": so.customer, "project": so.project})

	def test_reference_document_type_must_be_an_order(self):
		self.assertRaises(frappe.ValidationError, get_vouchar_detials, json.dumps(["name"]), "Customer",
			"_Test Customer")
