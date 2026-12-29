# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.tax_rule.tax_rule import (
	ConflictingTaxRule,
	IncorrectCustomerGroup,
	IncorrectSupplierType,
	get_party_details,
	get_party_details_for_form,
	get_tax_template,
)
from erpnext.accounts.party import set_taxes
from erpnext.tests.utils import get_user_without_roles

test_records = frappe.get_test_records("Tax Rule")


class TestTaxRule(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# Left in place, the test records add taxes to other tests' documents
		frappe.db.delete("Tax Rule", {"company": "_Test Company"})
		frappe.db.commit()

	def setUp(self):
		frappe.db.sql("delete from `tabTax Rule`")

	def tearDown(self):
		frappe.db.sql("delete from `tabTax Rule`")

	def test_conflict(self):
		tax_rule1 = make_tax_rule(customer="_Test Customer",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1)
		tax_rule1.save()

		tax_rule2 = make_tax_rule(customer="_Test Customer",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1)

		self.assertRaises(ConflictingTaxRule, tax_rule2.save)

	def test_conflict_with_non_overlapping_dates(self):
		tax_rule1 = make_tax_rule(customer="_Test Customer",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1, from_date="2015-01-01")
		tax_rule1.save()

		tax_rule2 = make_tax_rule(customer="_Test Customer",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1, to_date="2013-01-01")

		tax_rule2.save()
		self.assertTrue(tax_rule2.name)

	def test_for_parent_customer_group(self):
		tax_rule1 = make_tax_rule(customer_group="All Customer Groups",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1, from_date="2015-01-01")
		tax_rule1.save()
		self.assertEqual(get_tax_template("2015-01-01", {"customer_group": "Commercial"}),
			"_Test Sales Taxes and Charges Template - _TC")

	def test_conflict_with_overlapping_dates(self):
		tax_rule1 = make_tax_rule(customer="_Test Customer",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1, from_date="2015-01-01", to_date="2015-01-05")
		tax_rule1.save()

		tax_rule2 = make_tax_rule(customer="_Test Customer",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1, from_date="2015-01-03", to_date="2015-01-09")

		self.assertRaises(ConflictingTaxRule, tax_rule2.save)

	def test_conflict_with_open_ended_dates(self):
		tax_rule1 = make_tax_rule(customer="_Test Customer",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1, from_date="2015-01-01", to_date="2015-01-05")
		tax_rule1.save()

		# From date only: overlaps a rule ending after it
		tax_rule2 = make_tax_rule(customer="_Test Customer",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1, from_date="2015-01-03")
		self.assertRaises(ConflictingTaxRule, tax_rule2.save)

		# To date only: overlaps a rule starting before it
		tax_rule3 = make_tax_rule(customer="_Test Customer",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1, to_date="2015-01-03")
		self.assertRaises(ConflictingTaxRule, tax_rule3.save)

	def test_tax_template(self):
		tax_rule = make_tax_rule()
		self.assertEqual(tax_rule.purchase_tax_template, None)

	def test_tax_template_rejects_unknown_keys(self):
		# set_taxes builds a key from the party type it's given, and keys go into the query as column names
		self.assertRaises(frappe.ValidationError, get_tax_template, "2015-01-01", {
			"customer": "_Test Customer", "customer) or (1=1": "_Test Customer",
		})

	def test_select_tax_rule_based_on_customer(self):
		make_tax_rule(customer="_Test Customer",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", save=1)

		make_tax_rule(customer="_Test Customer 1",
			sales_tax_template="_Test Sales Taxes and Charges Template 1 - _TC", save=1)

		make_tax_rule(customer="_Test Customer 2",
			sales_tax_template="_Test Sales Taxes and Charges Template 2 - _TC", save=1)

		self.assertEqual(get_tax_template("2015-01-01", {"customer": "_Test Customer 2"}),
			"_Test Sales Taxes and Charges Template 2 - _TC")

	def test_select_tax_rule_based_on_tax_category(self):
		make_tax_rule(customer="_Test Customer", tax_category="_Test Tax Category 1",
			sales_tax_template="_Test Sales Taxes and Charges Template 1 - _TC", save=1)

		make_tax_rule(customer="_Test Customer", tax_category="_Test Tax Category 2",
			sales_tax_template="_Test Sales Taxes and Charges Template 2 - _TC", save=1)

		# without a tax category, rules of any tax category match
		self.assertIn(get_tax_template("2015-01-01", {"customer": "_Test Customer"}),
			["_Test Sales Taxes and Charges Template 1 - _TC", "_Test Sales Taxes and Charges Template 2 - _TC"])

		self.assertEqual(get_tax_template("2015-01-01", {"customer": "_Test Customer", "tax_category": "_Test Tax Category 1"}),
			"_Test Sales Taxes and Charges Template 1 - _TC")
		self.assertEqual(get_tax_template("2015-01-01", {"customer": "_Test Customer", "tax_category": "_Test Tax Category 2"}),
			"_Test Sales Taxes and Charges Template 2 - _TC")

	def test_select_tax_rule_based_on_better_match(self):
		make_tax_rule(customer="_Test Customer", billing_city="Test City", billing_state="Test State",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", save=1)

		make_tax_rule(customer="_Test Customer", billing_city="Test City1", billing_state="Test State",
			sales_tax_template="_Test Sales Taxes and Charges Template 1 - _TC", save=1)

		self.assertEqual(get_tax_template("2015-01-01", {"customer": "_Test Customer", "billing_city": "Test City", "billing_state": "Test State"}),
			"_Test Sales Taxes and Charges Template - _TC")

	def test_select_tax_rule_based_on_state_match(self):
		make_tax_rule(customer="_Test Customer", shipping_state="Test State",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", save=1)

		make_tax_rule(customer="_Test Customer", shipping_state="Test State12",
			sales_tax_template="_Test Sales Taxes and Charges Template 1 - _TC", priority=2, save=1)

		self.assertEqual(get_tax_template("2015-01-01", {"customer": "_Test Customer", "shipping_state": "Test State"}),
			"_Test Sales Taxes and Charges Template - _TC")

	def test_select_tax_rule_based_on_better_priority(self):
		make_tax_rule(customer="_Test Customer", billing_city="Test City",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", priority=1, save=1)

		make_tax_rule(customer="_Test Customer", billing_city="Test City",
			sales_tax_template="_Test Sales Taxes and Charges Template 1 - _TC", priority=2, save=1)

		self.assertEqual(get_tax_template("2015-01-01", {"customer": "_Test Customer", "billing_city": "Test City"}),
			"_Test Sales Taxes and Charges Template 1 - _TC")

	def test_select_tax_rule_based_cross_matching_keys(self):
		make_tax_rule(customer="_Test Customer", billing_city="Test City",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", save=1)

		make_tax_rule(customer="_Test Customer 1", billing_city="Test City 1",
			sales_tax_template="_Test Sales Taxes and Charges Template 1 - _TC", save=1)

		self.assertEqual(get_tax_template("2015-01-01", {"customer": "_Test Customer", "billing_city": "Test City 1"}),
			None)

	def test_select_tax_rule_based_cross_partially_keys(self):
		make_tax_rule(customer="_Test Customer", billing_city="Test City",
			sales_tax_template="_Test Sales Taxes and Charges Template - _TC", save=1)

		make_tax_rule(billing_city="Test City 1",
			sales_tax_template="_Test Sales Taxes and Charges Template 1 - _TC", save=1)

		self.assertEqual(get_tax_template("2015-01-01", {"customer": "_Test Customer", "billing_city": "Test City 1"}),
			"_Test Sales Taxes and Charges Template 1 - _TC")

	def test_party_details(self):
		# the Tax Rule form sends the party type as the DocType name
		frappe.db.set_value("Customer", "_Test Customer", "tax_status", "Filer")
		frappe.get_doc({
			"doctype": "Address",
			"address_title": "_Test Tax Rule Supplier",
			"address_type": "Billing",
			"address_line1": "1 Test Street",
			"city": "_Test Tax Rule City",
			"country": "India",
			"is_primary_address": 1,
			"is_shipping_address": 1,
			"links": [{"link_doctype": "Supplier", "link_name": "_Test Supplier"}],
		}).insert()

		self.assertEqual(get_party_details("_Test Customer", "Customer").tax_status, "Filer")

		details = get_party_details("_Test Supplier", "Supplier")
		self.assertEqual(details.billing_city, "_Test Tax Rule City")
		self.assertEqual(details.shipping_city, "_Test Tax Rule City")

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_party_details_for_form, "_Test Supplier", "Supplier")
		frappe.set_user("Administrator")

	def test_set_taxes_for_users_who_cant_edit_tax_rules(self):
		make_tax_rule(customer="_Test Customer", sales_tax_template="_Test Sales Taxes and Charges Template - _TC",
			save=1)

		frappe.set_user(get_sales_user())
		self.assertFalse(frappe.has_permission("Tax Rule", "write"))
		self.assertEqual(set_taxes("_Test Company", "_Test Customer", "Customer", "2015-01-01"),
			"_Test Sales Taxes and Charges Template - _TC")
		frappe.set_user("Administrator")


def get_sales_user():
	email = "test_tax_rule_sales_user@example.com"
	if not frappe.db.exists("User", email):
		frappe.get_doc({
			"doctype": "User",
			"email": email,
			"first_name": "Test Tax Rule Sales User",
			"send_welcome_email": 0,
		}).insert(ignore_permissions=True)

	frappe.get_doc("User", email).add_roles("Sales User")
	return email


def make_tax_rule(**args):
	args = frappe._dict(args)

	tax_rule = frappe.new_doc("Tax Rule")

	for key, val in args.items():
		if key != "save":
			tax_rule.set(key, val)

	tax_rule.company = args.company or "_Test Company"

	if args.save:
		tax_rule.insert()

	return tax_rule
