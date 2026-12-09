# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.permissions import add_user_permission


def create_test_contact_and_address():
	frappe.db.sql("delete from tabContact")
	frappe.db.sql("delete from tabAddress")
	frappe.db.sql("delete from `tabDynamic Link`")
	# Customers keep their primary contact and address in fields of their own, which would now point to deleted records
	frappe.db.sql("update tabCustomer set customer_primary_contact = null, customer_primary_address = null")

	frappe.get_doc({
		"doctype": "Address",
		"address_title": "_Test Address for Customer",
		"address_type": "Office",
		"address_line1": "Station Road",
		"city": "_Test City",
		"state": "Test State",
		"country": "India",
		"links": [
			{
				"link_doctype": "Customer",
				"link_name": "_Test Customer",
			},
		],
	}).insert()

	contact = frappe.get_doc({
		"doctype": "Contact",
		"first_name": "_Test Contact for _Test Customer",
		"links": [
			{
				"link_doctype": "Customer",
				"link_name": "_Test Customer",
			},
		],
	})
	contact.add_email("test_contact_customer@example.com", is_primary=True)
	contact.add_phone("+91 0000000000", is_primary_phone=True)
	contact.insert()


def set_return_against_row_references(doc):
	"""Links each return row to the returned document's first row with the same item, as Make Return does"""
	reference_field = frappe.scrub(doc.doctype) + "_item"
	returned_rows = frappe.get_all(f"{doc.doctype} Item", filters={"parent": doc.return_against},
		fields=["name", "item_code"], order_by="idx")

	for d in doc.items:
		if d.get(reference_field):
			continue

		for returned_row in returned_rows:
			if returned_row.item_code == d.item_code:
				d.set(reference_field, returned_row.name)
				break


def assert_raises_and_rollback(test_case, exception, method, *args, **kwargs):
	"""assertRaises, then undo what the method wrote before raising, e.g. a submit that fails in a Stock Ledger Entry
	after the document and earlier ledger entries were saved"""
	frappe.db.savepoint("assert_raises")
	try:
		test_case.assertRaises(exception, method, *args, **kwargs)
	finally:
		rollback_to_savepoint("assert_raises")


def rollback_to_savepoint(save_point):
	"""Rolls back to a savepoint, and forgets the vouchers reposted since then. The stock ledger keeps them in
	frappe.flags until GL Entries are updated, and would otherwise look for the rolled back vouchers later."""
	frappe.db.rollback(save_point=save_point)
	frappe.flags.stock_ledger_vouchers_reposted = None
	frappe.flags.stock_ledger_vouchers_value_changed = None


def get_user_without_roles():
	email = "test_no_roles@example.com"
	if not frappe.db.exists("User", email):
		frappe.get_doc({
			"doctype": "User",
			"email": email,
			"first_name": "Test No Roles",
			"send_welcome_email": 0,
		}).insert(ignore_permissions=True)

	return email


def get_user_with_roles(email, *roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc({
			"doctype": "User",
			"email": email,
			"first_name": email,
			"send_welcome_email": 0,
		}).insert(ignore_permissions=True)

	frappe.get_doc("User", email).add_roles(*roles)
	return email


def make_restricted_user(test_case, roles, allow=None, for_value=None):
	"""Signs in as a user with only these roles until the test ends. With `allow`, the user's User Permission
	allows only `for_value` of it."""
	# Users can't change their own roles, so a second call made while signed in as this user must switch back first
	frappe.set_user("Administrator")
	email = "test_restricted@example.com"
	if not frappe.db.exists("User", email):
		frappe.get_doc({
			"doctype": "User",
			"email": email,
			"first_name": "Test Restricted",
			"send_welcome_email": 0,
		}).insert(ignore_permissions=True)

	user = frappe.get_doc("User", email)
	user.set("roles", [])
	user.add_roles(*roles)

	frappe.db.delete("User Permission", {"user": email})
	if allow:
		add_user_permission(allow, for_value, email)
	frappe.clear_cache(user=email)

	test_case.addCleanup(frappe.clear_cache, user=email)
	test_case.addCleanup(frappe.db.delete, "User Permission", {"user": email})
	test_case.addCleanup(frappe.set_user, "Administrator")
	frappe.set_user(email)
	return email


def insert_record(doctype, **values):
	"""Inserts the record as it is, without validations, for tests of reports that only read it. Returns its name."""
	doc = frappe.get_doc({"doctype": doctype, **values})
	doc.name = frappe.generate_hash(length=10)
	doc.db_insert()
	return doc.name


def make_branch_dimension(test_class, branches=()):
	"""Makes Branch an accounting dimension until the test class ends, so that GL Entries have a branch, and makes
	the branches. Call it in setUpClass, before any test data: adding the dimension's fields commits."""
	for branch in branches:
		if not frappe.db.exists("Branch", branch):
			frappe.get_doc({"doctype": "Branch", "branch": branch}).insert()

	name, disabled = frappe.db.get_value("Accounting Dimension", {"document_type": "Branch"}, ["name", "disabled"]) or (None, 0)
	if name and not disabled:
		return

	if name:
		dimension = frappe.get_doc("Accounting Dimension", name)
		dimension.disabled = 0
		dimension.save()
	else:
		dimension = frappe.get_doc({"doctype": "Accounting Dimension", "document_type": "Branch"}).insert()

	# Committed both ways, or the class's rollback would undo it while the fields stay
	frappe.db.commit()  # nosemgrep
	test_class.addClassCleanup(disable_accounting_dimension, dimension.name)


def disable_accounting_dimension(name):
	dimension = frappe.get_doc("Accounting Dimension", name)
	dimension.disabled = 1
	dimension.save()
	frappe.db.commit()  # nosemgrep


def apply_branch_user_permissions(test_case):
	"""Until the test ends, Branch User Permissions apply to GL Entries, whose dimension fields ignore them by
	default. Rolled back with the test's savepoint."""
	make_property_setter("GL Entry", "branch", "ignore_user_permissions", 0, "Check")
	test_case.addCleanup(frappe.clear_cache, doctype="GL Entry")
