# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase, change_settings

from erpnext.selling.doctype.quotation.test_quotation import make_quotation
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

# test@example.com has "_Test Role"; test1 and test2@example.com have no roles
APPROVER = "test@example.com"
USER = "test1@example.com"
OTHER_USER = "test2@example.com"
APPROVING_ROLE = "_Test Role"


class TestAuthorizationControl(IntegrationTestCase):
	def setUp(self):
		# The orders set their own price list rates
		self.enterContext(change_settings("Selling Settings", {"restrict_price_list_rate": 0}))
		frappe.db.savepoint("before_test_authorization_control")
		self.addCleanup(frappe.db.rollback, save_point="before_test_authorization_control")
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.db.delete("Authorization Rule")

	def test_grand_total_rule(self):
		make_rule("Grand Total", 1000, approving_role=APPROVING_ROLE)
		# Rules of another company don't apply
		make_rule("Grand Total", 100, approving_user=OTHER_USER, company="_Test Company 1")

		small_order = make_order([("_Test Item", 5, 100)])
		large_order = make_order([("_Test Item", 20, 100)])

		self.assertApproved(small_order, USER)
		self.assertBlocked(large_order, USER)
		self.assertApproved(large_order, APPROVER)

	def test_higher_rule_approvers_can_approve_lower_amounts(self):
		make_rule("Grand Total", 1000, approving_role=APPROVING_ROLE)
		make_rule("Grand Total", 5000, approving_user=OTHER_USER)

		# Above 1000: the 1000 and 5000 rules' approvers can approve
		order = make_order([("_Test Item", 20, 100)])
		self.assertApproved(order, APPROVER)
		self.assertApproved(order, OTHER_USER)

		# Above 5000: only the 5000 rule's approver
		order = make_order([("_Test Item", 60, 100)])
		self.assertBlocked(order, APPROVER)
		self.assertApproved(order, OTHER_USER)

	def test_rule_for_a_user_replaces_the_global_rule(self):
		make_rule("Grand Total", 1000, approving_user=APPROVER)
		make_rule("Grand Total", 5000, approving_user=APPROVER, system_user=USER)

		order = make_order([("_Test Item", 20, 100)])
		self.assertApproved(order, USER)
		self.assertBlocked(order, OTHER_USER)

		order = make_order([("_Test Item", 60, 100)])
		self.assertBlocked(order, USER)

	def test_average_discount_rule(self):
		make_rule("Average Discount", 10, approving_role=APPROVING_ROLE)

		self.assertApproved(make_order([("_Test Item", 1, 100, 5)]), USER)

		# 20% off one item and none off the other averages 10%, which reaches the rule
		order = make_order([("_Test Item", 1, 100, 20), ("_Test Item 2", 1, 100, 0)])
		self.assertBlocked(order, USER)
		self.assertApproved(order, APPROVER)

		# A discount on the whole order counts too
		order = make_order([("_Test Item", 1, 100, 5)], discount_amount=10)
		self.assertBlocked(order, USER)

	def test_customerwise_discount_rule(self):
		make_rule("Customerwise Discount", 10, approving_role=APPROVING_ROLE,
			customer_or_item="Customer", master_name="_Test Customer")

		order = make_order([("_Test Item", 1, 100, 20)])
		# The rule is matched on the customer, not its name (they differ when customers are named by series)
		order.customer_name = "_Test Customer Display Name"
		self.assertBlocked(order, USER)
		self.assertApproved(make_order([("_Test Item", 1, 100, 20)], customer="_Test Customer 1"), USER)

		# Quotations to a customer
		make_rule("Customerwise Discount", 10, approving_role=APPROVING_ROLE,
			customer_or_item="Customer", master_name="_Test Customer", transaction="Quotation")
		quotation = make_quotation(item_list=[{
			"item_code": "_Test Item",
			"qty": 1,
			"price_list_rate": 100,
			"discount_percentage": 20,
		}], do_not_submit=True)
		self.assertBlocked(quotation, USER)

	def test_customerwise_discount_rule_for_a_user(self):
		make_rule("Customerwise Discount", 10, approving_role=APPROVING_ROLE,
			customer_or_item="Customer", master_name="_Test Customer", system_user=USER)

		order = make_order([("_Test Item", 1, 100, 20)])
		self.assertBlocked(order, USER)
		self.assertApproved(order, OTHER_USER)

	def test_itemwise_discount_rule(self):
		make_rule("Itemwise Discount", 10, approving_role=APPROVING_ROLE,
			customer_or_item="Item", master_name="_Test Item")

		self.assertBlocked(make_order([("_Test Item", 1, 100, 20)]), USER)
		self.assertApproved(make_order([("_Test Item", 1, 100, 5), ("_Test Item 2", 1, 100, 50)]), USER)

	def test_submit_blocked_without_approval(self):
		make_rule("Grand Total", 1000, approving_user=APPROVER)

		order = make_order([("_Test Item", 20, 100)])
		# Administrator has every role, but the rule names only a user
		with self.assertRaisesRegex(frappe.ValidationError, APPROVER):
			order.submit()

	def assertApproved(self, order, user):
		frappe.set_user(user)
		try:
			validate_approving_authority(order)
		finally:
			frappe.set_user("Administrator")

	def assertBlocked(self, order, user):
		frappe.set_user(user)
		try:
			self.assertRaises(frappe.ValidationError, validate_approving_authority, order)
		finally:
			frappe.set_user("Administrator")


def validate_approving_authority(order):
	frappe.get_doc("Authorization Control").validate_approving_authority(order.doctype, order.company,
		order.base_grand_total, order)


def make_rule(based_on, value, transaction="Sales Order", **args):
	return frappe.get_doc({
		"doctype": "Authorization Rule",
		"transaction": transaction,
		"based_on": based_on,
		"value": value,
		"company": "_Test Company",
		**args,
	}).insert()


def make_order(items, customer="_Test Customer", **args):
	"""items: (item_code, qty, price_list_rate, discount_percentage)"""
	order = make_sales_order(item_list=[{
		"item_code": row[0],
		"qty": row[1],
		"price_list_rate": row[2],
		"rate": row[2],
		"discount_percentage": row[3] if len(row) > 3 else 0,
		"warehouse": "_Test Warehouse - _TC",
	} for row in items], customer=customer, do_not_save=True)
	order.update(args)
	order.insert()
	return order
