# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase, change_settings

from erpnext.selling.report.customer_credit_balance.customer_credit_balance import execute

CUSTOMER = "_Test Credit Balance Customer"


class TestCustomerCreditBalance(IntegrationTestCase):
	def setUp(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		frappe.db.savepoint("before_test_customer_credit_balance")
		self.addCleanup(frappe.db.rollback, save_point="before_test_customer_credit_balance")

		frappe.get_doc({
			"doctype": "Customer",
			"customer_name": CUSTOMER,
			"customer_group": "_Test Customer Group",
			"territory": "_Test Territory",
			"credit_limits": [{"company": "_Test Company", "credit_limit": 5000}],
		}).insert()
		create_sales_invoice(customer=CUSTOMER, rate=1000)

	@change_settings("Selling Settings", {"cust_master_name": "Customer Name"})
	def test_credit_balance(self):
		columns, data = execute({"company": "_Test Company", "customer": CUSTOMER})
		self.assertEqual(len(data), 1)

		row = dict(zip([c.split(":")[0] for c in columns], data[0], strict=True))
		self.assertEqual(row["Customer"], CUSTOMER)
		self.assertEqual(row["Credit Limit"], 5000)
		self.assertEqual(row["General Ledger Outstanding Amt"], 1000)
		self.assertEqual(row["Credit Balance"], 4000)

	@change_settings("Selling Settings", {"cust_master_name": "Customer Name"})
	def test_customers_with_credit_limit_in_company(self):
		customers = [row[0] for row in execute({"company": "_Test Company"})[1]]
		self.assertIn(CUSTOMER, customers)

		customers = [row[0] for row in execute({"company": "_Test Company 1"})[1]]
		self.assertNotIn(CUSTOMER, customers)
