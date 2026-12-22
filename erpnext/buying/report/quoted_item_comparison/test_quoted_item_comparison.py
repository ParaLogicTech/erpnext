# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.buying.report.quoted_item_comparison.quoted_item_comparison import execute
from erpnext.tests.utils import insert_record, make_restricted_user


class TestQuotedItemComparison(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_quoted_item_comparison")
		self.addCleanup(frappe.db.rollback, save_point="before_test_quoted_item_comparison")

	def test_user_permissions(self):
		quotation = make_quotation("_Test Company", "_Test Supplier")
		other = make_quotation("_Test Company 1", "_Test Supplier 1")
		self.assertEqual(get_quotations(), {"_Test Supplier": quotation, "_Test Supplier 1": other})

		make_restricted_user(self, ["Purchase User"], "Company", "_Test Company 1")
		self.assertEqual(get_quotations(), {"_Test Supplier 1": other})


def make_quotation(company, supplier):
	quotation = insert_record("Supplier Quotation", company=company, supplier=supplier, docstatus=1)
	insert_record(
		"Supplier Quotation Item",
		parent=quotation,
		parenttype="Supplier Quotation",
		parentfield="items",
		item_code="_Test Item",
		qty=7,
		rate=100,
		docstatus=1,
	)
	return quotation


def get_quotations():
	# Quotations for a quantity no other test uses, by supplier
	data = execute(frappe._dict({"item": "_Test Item"}))[1]
	return {d.supplier_name: d["7.0QUOTE"] for d in data if d.get("7.0QUOTE")}
