# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
	delete_accounting_dimension,
	disable_dimension,
)
from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice


class TestAccountingDimension(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")

		if not frappe.db.exists("Accounting Dimension", {"document_type": "Department"}):
			frappe.get_doc({
				"doctype": "Accounting Dimension",
				"document_type": "Department",
			}).insert()
		else:
			dimension1 = frappe.get_doc("Accounting Dimension", "Department")
			dimension1.disabled = 0
			dimension1.save()

		if not frappe.db.exists("Accounting Dimension", {"document_type": "Location"}):
			dimension1 = frappe.get_doc({
				"doctype": "Accounting Dimension",
				"document_type": "Location",
			})

			dimension1.append("dimension_defaults", {
				"company": "_Test Company",
				"reference_document": "Location",
				"default_dimension": "Block 1",
				"mandatory_for_bs": 1,
			})

			dimension1.insert()
			dimension1.save()
		else:
			dimension1 = frappe.get_doc("Accounting Dimension", "Location")
			dimension1.disabled = 0
			dimension1.save()

	def test_dimension_against_sales_invoice(self):
		si = create_sales_invoice(do_not_save=1)

		si.location = "Block 1"
		si.append("items", {
			"item_code": "_Test Item",
			"warehouse": "_Test Warehouse - _TC",
			"qty": 1,
			"rate": 100,
			"income_account": "Sales - _TC",
			"expense_account": "Cost of Goods Sold - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"department": "_Test Department - _TC",
			"location": "Block 1",
		})

		si.save()
		si.submit()

		gle = frappe.get_doc("GL Entry", {"voucher_no": si.name, "account": "Sales - _TC"})

		self.assertEqual(gle.get("department"), "_Test Department - _TC")

	def test_dimension_against_journal_entry(self):
		je = make_journal_entry("Sales - _TC", "Sales Expenses - _TC", 500, save=False)
		je.accounts[0].update({"department": "_Test Department - _TC"})
		je.accounts[1].update({"department": "_Test Department - _TC"})

		je.accounts[0].update({"location": "Block 1"})
		je.accounts[1].update({"location": "Block 1"})

		je.save()
		je.submit()

		gle = frappe.get_doc("GL Entry", {"voucher_no": je.name, "account": "Sales - _TC"})
		gle1 = frappe.get_doc("GL Entry", {"voucher_no": je.name, "account": "Sales Expenses - _TC"})
		self.assertEqual(gle.get("department"), "_Test Department - _TC")
		self.assertEqual(gle1.get("department"), "_Test Department - _TC")

	def test_mandatory(self):
		si = create_sales_invoice(do_not_save=1)
		si.append("items", {
			"item_code": "_Test Item",
			"warehouse": "_Test Warehouse - _TC",
			"qty": 1,
			"rate": 100,
			"income_account": "Sales - _TC",
			"expense_account": "Cost of Goods Sold - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"location": "",
		})

		si.save()
		self.assertRaises(frappe.ValidationError, si.submit)

	def test_fieldname(self):
		# Not a document type other tests make a dimension of, which would fail the insert for another reason
		dimension = frappe.get_doc({"doctype": "Accounting Dimension", "document_type": "Designation", "label": "R&D Designation"})
		dimension.set_fieldname_and_label()
		self.assertEqual(dimension.fieldname, "rd_designation")

		dimension.fieldname = "rd`designation"
		self.assertRaisesRegex(frappe.ValidationError, "can only have lowercase letters", dimension.insert)

	def test_disable_dimension_permission(self):
		doc = frappe.get_doc("Accounting Dimension", "Department")
		frappe.set_user("Guest")
		self.assertRaises(frappe.PermissionError, disable_dimension, doc.as_json())

	def test_apply_user_permissions(self):
		from erpnext.permissions import get_report_match_conditions
		from erpnext.tests.utils import make_restricted_user

		def ignores_user_permissions(doctype):
			return frappe.get_meta(doctype).get_field("department").ignore_user_permissions

		self.assertEqual((ignores_user_permissions("GL Entry"), ignores_user_permissions("Sales Invoice")), (1, 1))

		dimension = frappe.get_doc("Accounting Dimension", "Department")
		dimension.apply_user_permissions = 1
		dimension.save()
		self.addCleanup(set_apply_user_permissions, "Department", 0)
		self.assertEqual((ignores_user_permissions("GL Entry"), ignores_user_permissions("Sales Invoice")), (0, 0))

		# Apps' fixtures put their own value back on the field on migrate
		custom_field = frappe.db.get_value("Custom Field", {"dt": "GL Entry", "fieldname": "department"})
		frappe.db.set_value("Custom Field", custom_field, "ignore_user_permissions", 1)
		frappe.clear_cache(doctype="GL Entry")
		self.assertEqual(ignores_user_permissions("GL Entry"), 0)

		# Ledger reports now apply Department User Permissions
		make_restricted_user(self, ["Accounts User"], "Department", "_Test Department - _TC")
		self.assertIn("`tabGL Entry`.`department`", get_report_match_conditions("GL Entry"))

		frappe.set_user("Administrator")
		set_apply_user_permissions("Department", 0)
		self.assertEqual((ignores_user_permissions("GL Entry"), ignores_user_permissions("Sales Invoice")), (1, 1))

	def tearDown(self):
		frappe.set_user("Administrator")
		disable_test_dimensions()


def disable_test_dimensions():
	dimension1 = frappe.get_doc("Accounting Dimension", "Department")
	dimension1.disabled = 1
	dimension1.save()

	dimension2 = frappe.get_doc("Accounting Dimension", "Location")
	dimension2.disabled = 1
	dimension2.save()

	# Creating a dimension adds custom fields, whose ALTER TABLE commits it. Disabling must be committed too, or the
	# class's rollback leaves the dimensions enabled (Location is mandatory for balance sheet accounts) for later tests
	frappe.db.commit()  # nosemgrep


def set_apply_user_permissions(dimension, value):
	doc = frappe.get_doc("Accounting Dimension", dimension)
	doc.apply_user_permissions = value
	doc.save()
