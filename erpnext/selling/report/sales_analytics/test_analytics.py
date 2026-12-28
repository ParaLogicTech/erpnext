# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
import frappe.defaults
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.selling.report.sales_analytics.sales_analytics import execute
from erpnext.tests.utils import make_restricted_user


class TestAnalytics(IntegrationTestCase):
	def test_sales_analytics(self):
		self.maxDiff = None

		frappe.db.sql("delete from `tabSales Order` where company='_Test Company 2'")

		create_sales_orders()

		self.compare_result_for_customer()
		self.compare_result_for_customer_group()
		self.compare_result_for_customer_based_on_quantity()

	def test_user_permissions(self):
		frappe.db.savepoint("before_test_analytics_user_permissions")
		self.addCleanup(frappe.db.rollback, save_point="before_test_analytics_user_permissions")

		for cost_center, rate in (("_Test Cost Center - _TC", 100), ("_Test Cost Center 2 - _TC", 300)):
			si = create_sales_invoice(posting_date="2045-06-15", rate=rate, do_not_save=1)
			si.cost_center = cost_center
			si.insert()
			si.submit()

		filters = {
			"doctype": "Sales Invoice",
			"range": "Monthly",
			"from_date": "2045-06-01",
			"to_date": "2045-06-30",
			"tree_type": "Customer",
			"company": "_Test Company",
			"value_field": "Net Amount",
		}
		self.assertEqual(get_total(filters), 400)

		# Totals count only the invoices the user may see
		make_restricted_user(self, ["Sales User"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertEqual(get_total(filters), 300)

	def compare_result_for_customer(self):
		filters = {
			"doctype": "Sales Order",
			"range": "Monthly",
			"from_date": "2017-04-01",
			"to_date": "2018-03-31",
			"tree_type": "Customer",
			"company": "_Test Company 2",
			"value_field": "Net Amount",
		}

		report = execute(filters)

		expected_data = [
			{
				"entity": "'Total'",
				"apr_2017": 0.0,
				"may_2017": 0.0,
				"jun_2017": 2000.0,
				"jul_2017": 1000.0,
				"aug_2017": 0.0,
				"sep_2017": 1500.0,
				"oct_2017": 1000.0,
				"nov_2017": 0.0,
				"dec_2017": 0.0,
				"jan_2018": 0.0,
				"feb_2018": 2000.0,
				"mar_2018": 0.0,
				"total": 7500.0,
			},
			{
				"entity": "_Test Customer 1",
				"entity_name": "_Test Customer 1",
				"apr_2017": 0.0,
				"may_2017": 0.0,
				"jun_2017": 0.0,
				"jul_2017": 0.0,
				"aug_2017": 0.0,
				"sep_2017": 0.0,
				"oct_2017": 0.0,
				"nov_2017": 0.0,
				"dec_2017": 0.0,
				"jan_2018": 0.0,
				"feb_2018": 2000.0,
				"mar_2018": 0.0,
				"total": 2000.0,
				"indent": 1,
			},
			{
				"entity": "_Test Customer 2",
				"entity_name": "_Test Customer 2",
				"apr_2017": 0.0,
				"may_2017": 0.0,
				"jun_2017": 0.0,
				"jul_2017": 0.0,
				"aug_2017": 0.0,
				"sep_2017": 1500.0,
				"oct_2017": 1000.0,
				"nov_2017": 0.0,
				"dec_2017": 0.0,
				"jan_2018": 0.0,
				"feb_2018": 0.0,
				"mar_2018": 0.0,
				"total": 2500.0,
				"indent": 1,
			},
			{
				"entity": "_Test Customer 3",
				"entity_name": "_Test Customer 3",
				"apr_2017": 0.0,
				"may_2017": 0.0,
				"jun_2017": 2000.0,
				"jul_2017": 1000.0,
				"aug_2017": 0.0,
				"sep_2017": 0.0,
				"oct_2017": 0.0,
				"nov_2017": 0.0,
				"dec_2017": 0.0,
				"jan_2018": 0.0,
				"feb_2018": 0.0,
				"mar_2018": 0.0,
				"total": 3000.0,
				"indent": 1,
			},
		]
		result = sorted(report[1], key=lambda k: k["entity"])
		self.assertEqual(expected_data, result)

	def compare_result_for_customer_group(self):
		filters = {
			"doctype": "Sales Order",
			"range": "Monthly",
			"from_date": "2017-04-01",
			"to_date": "2018-03-31",
			"tree_type": "Customer Group",
			"company": "_Test Company 2",
			"value_field": "Net Amount",
		}

		report = execute(filters)

		expected_first_row = {
			"entity": "All Customer Groups",
			"indent": 0,
			"apr_2017": 0.0,
			"may_2017": 0.0,
			"jun_2017": 2000.0,
			"jul_2017": 1000.0,
			"aug_2017": 0.0,
			"sep_2017": 1500.0,
			"oct_2017": 1000.0,
			"nov_2017": 0.0,
			"dec_2017": 0.0,
			"jan_2018": 0.0,
			"feb_2018": 2000.0,
			"mar_2018": 0.0,
			"total": 7500.0,
		}
		self.assertEqual(expected_first_row, report[1][0])

	def compare_result_for_customer_based_on_quantity(self):
		filters = {
			"doctype": "Sales Order",
			"range": "Monthly",
			"from_date": "2017-04-01",
			"to_date": "2018-03-31",
			"tree_type": "Customer",
			"company": "_Test Company 2",
			"value_field": "Stock Qty",
		}

		report = execute(filters)

		expected_data = [
			{
				"entity": "'Total'",
				"apr_2017": 0.0,
				"may_2017": 0.0,
				"jun_2017": 20.0,
				"jul_2017": 10.0,
				"aug_2017": 0.0,
				"sep_2017": 15.0,
				"oct_2017": 10.0,
				"nov_2017": 0.0,
				"dec_2017": 0.0,
				"jan_2018": 0.0,
				"feb_2018": 20.0,
				"mar_2018": 0.0,
				"total": 75.0,
			},
			{
				"entity": "_Test Customer 1",
				"entity_name": "_Test Customer 1",
				"apr_2017": 0.0,
				"may_2017": 0.0,
				"jun_2017": 0.0,
				"jul_2017": 0.0,
				"aug_2017": 0.0,
				"sep_2017": 0.0,
				"oct_2017": 0.0,
				"nov_2017": 0.0,
				"dec_2017": 0.0,
				"jan_2018": 0.0,
				"feb_2018": 20.0,
				"mar_2018": 0.0,
				"total": 20.0,
				"indent": 1,
			},
			{
				"entity": "_Test Customer 2",
				"entity_name": "_Test Customer 2",
				"apr_2017": 0.0,
				"may_2017": 0.0,
				"jun_2017": 0.0,
				"jul_2017": 0.0,
				"aug_2017": 0.0,
				"sep_2017": 15.0,
				"oct_2017": 10.0,
				"nov_2017": 0.0,
				"dec_2017": 0.0,
				"jan_2018": 0.0,
				"feb_2018": 0.0,
				"mar_2018": 0.0,
				"total": 25.0,
				"indent": 1,
			},
			{
				"entity": "_Test Customer 3",
				"entity_name": "_Test Customer 3",
				"apr_2017": 0.0,
				"may_2017": 0.0,
				"jun_2017": 20.0,
				"jul_2017": 10.0,
				"aug_2017": 0.0,
				"sep_2017": 0.0,
				"oct_2017": 0.0,
				"nov_2017": 0.0,
				"dec_2017": 0.0,
				"jan_2018": 0.0,
				"feb_2018": 0.0,
				"mar_2018": 0.0,
				"total": 30.0,
				"indent": 1,
			},
		]
		result = sorted(report[1], key=lambda k: k["entity"])
		self.assertEqual(expected_data, result)


def create_sales_orders():
	frappe.set_user("Administrator")

	make_sales_order(company="_Test Company 2", qty=10,
		customer="_Test Customer 1",
		transaction_date="2018-02-10",
		warehouse="Stores - _TC2",
		currency="EUR")

	make_sales_order(company="_Test Company 2",
		qty=10, customer="_Test Customer 1",
		transaction_date="2018-02-15",
		warehouse="Stores - _TC2",
		currency="EUR")

	make_sales_order(company="_Test Company 2",
		qty=10, customer="_Test Customer 2",
		transaction_date="2017-10-10",
		warehouse="Stores - _TC2",
		currency="EUR")

	make_sales_order(company="_Test Company 2",
		qty=15, customer="_Test Customer 2",
		transaction_date="2017-09-23",
		warehouse="Stores - _TC2",
		currency="EUR")

	make_sales_order(company="_Test Company 2",
		qty=20, customer="_Test Customer 3",
		transaction_date="2017-06-15",
		warehouse="Stores - _TC2",
		currency="EUR")

	make_sales_order(company="_Test Company 2",
		qty=10, customer="_Test Customer 3",
		transaction_date="2017-07-10",
		warehouse="Stores - _TC2",
		currency="EUR")


class TestAnalyticsPeriods(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.customer = "_Test Analytics Customer"
		if not frappe.db.exists("Customer", cls.customer):
			frappe.get_doc({
				"doctype": "Customer",
				"customer_name": cls.customer,
				"customer_group": "_Test Customer Group",
				"territory": "_Test Territory",
			}).insert()

	def setUp(self):
		frappe.db.savepoint("analytics_periods")
		self.addCleanup(frappe.db.rollback, save_point="analytics_periods")

	def get_report(self, **filters):
		filters = frappe._dict({
			"doctype": "Sales Order",
			"range": "Monthly",
			"tree_type": "Customer",
			"company": "_Test Company",
			"customer": self.customer,
			"value_field": "Net Amount",
			**filters,
		})
		columns, data, _message, _chart = execute(filters)
		return columns, {d["entity"]: d for d in data}

	def make_order(self, transaction_date, rate=100, **kwargs):
		kwargs.setdefault("qty", 1)
		return make_sales_order(customer=self.customer, transaction_date=transaction_date, rate=rate, **kwargs)

	def test_quarterly_from_mid_quarter(self):
		self.make_order("2019-02-20", rate=100)
		self.make_order("2019-04-10", rate=200)
		self.make_order("2019-06-05", rate=400)

		columns, data = self.get_report(range="Quarterly", from_date="2019-02-15", to_date="2019-06-30")

		period_columns = [c["fieldname"] for c in columns if c.get("period_column")]
		self.assertEqual(period_columns, ["quarter_1_2019", "quarter_2_2019"])

		row = data[self.customer]
		self.assertEqual(row["quarter_1_2019"], 100)
		self.assertEqual(row["quarter_2_2019"], 600)
		self.assertEqual(row["total"], 700)

	def test_weekly_periods(self):
		# 2018-12-31 is the Monday of ISO week 1 of 2019
		self.make_order("2019-01-02", rate=100)
		self.make_order("2019-01-06", rate=50)
		self.make_order("2019-01-07", rate=200)

		columns, data = self.get_report(range="Weekly", from_date="2019-01-02", to_date="2019-01-13")

		period_columns = [c["fieldname"] for c in columns if c.get("period_column")]
		self.assertEqual(period_columns, ["week_1_2019", "week_2_2019"])
		self.assertEqual(data[self.customer]["week_1_2019"], 150)
		self.assertEqual(data[self.customer]["week_2_2019"], 200)

	def test_yearly_periods(self):
		self.make_order("2019-03-01", rate=100)
		self.make_order("2020-03-01", rate=200)

		columns, data = self.get_report(range="Yearly", from_date="2019-02-01", to_date="2020-12-31")

		period_columns = [c["fieldname"] for c in columns if c.get("period_column")]
		self.assertEqual(period_columns, ["_test_fiscal_year_2019", "_test_fiscal_year_2020"])
		self.assertEqual(data[self.customer]["_test_fiscal_year_2019"], 100)
		self.assertEqual(data[self.customer]["_test_fiscal_year_2020"], 200)

	def test_sales_person_split_and_rollup(self):
		so = self.make_order("2019-05-10", rate=1000, do_not_save=1)
		so.append("sales_team", {"sales_person": "_Test Sales Person 1", "allocated_percentage": 60})
		so.append("sales_team", {"sales_person": "_Test Sales Person 2", "allocated_percentage": 40})
		so.insert()
		so.submit()

		_columns, data = self.get_report(tree_type="Sales Person", from_date="2019-05-01", to_date="2019-05-31")

		self.assertEqual(data["_Test Sales Person 1"]["total"], 600)
		self.assertEqual(data["_Test Sales Person 2"]["total"], 400)
		self.assertEqual(data["Sales Team"]["total"], 1000)
		self.assertEqual(data["Sales Team"]["indent"], data["_Test Sales Person 1"]["indent"] - 1)

		# filtering on a sales person counts only their share
		_columns, data = self.get_report(sales_person="_Test Sales Person 2", from_date="2019-05-01", to_date="2019-05-31")
		self.assertEqual(data[self.customer]["total"], 400)

	def test_item_group_rollup_and_filter(self):
		self.make_order("2019-05-10", rate=100)
		self.make_order("2019-05-11", rate=300, item_code="_Test Item Inherit Group Item Tax Template 2")

		_columns, data = self.get_report(tree_type="Item Group", from_date="2019-05-01", to_date="2019-05-31")
		self.assertEqual(data["_Test Item Group"]["total"], 100)
		self.assertEqual(data["_Test Item Group Tax Child Override"]["total"], 300)
		self.assertEqual(data["_Test Item Group Tax Parent"]["total"], 300)
		self.assertEqual(data["All Item Groups"]["total"], 400)

		# a group filter includes its subgroups
		_columns, data = self.get_report(item_group="_Test Item Group Tax Parent", from_date="2019-05-01", to_date="2019-05-31")
		self.assertEqual(data[self.customer]["total"], 300)

	def test_item_tree_and_quantity(self):
		self.make_order("2019-05-10", qty=1)
		self.make_order("2019-05-12", qty=3)

		columns, data = self.get_report(
			tree_type="Item", value_field="Stock Qty", from_date="2019-05-01", to_date="2019-05-31",
		)
		self.assertIn("entity_name", [c["fieldname"] for c in columns])
		self.assertEqual(data["_Test Item"]["total"], 4)
		self.assertEqual(data["_Test Item"]["entity_name"], frappe.db.get_value("Item", "_Test Item", "item_name"))

	def test_unsubmitted_orders_are_ignored(self):
		self.make_order("2019-05-10", rate=100)
		self.make_order("2019-05-11", rate=500, do_not_submit=1)

		_columns, data = self.get_report(from_date="2019-05-01", to_date="2019-05-31")
		self.assertEqual(data[self.customer]["total"], 100)

	def test_invalid_document_type(self):
		self.assertRaises(frappe.ValidationError, self.get_report, doctype="Journal Entry", from_date="2019-05-01", to_date="2019-05-31")


def get_total(filters):
	data = execute(filters)[1]
	return next(row["total"] for row in data if row["entity"] == "'Total'")
