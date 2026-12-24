# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.deferred_revenue_and_expense.deferred_revenue_and_expense import execute
from erpnext.tests.utils import make_restricted_user

DEFERRED_REVENUE = "_Test Deferred Revenue - _TC"
DEFERRED_EXPENSE = "_Test Deferred Expense - _TC"
YEAR = "_Test Fiscal Year 2033"
NEXT_YEAR = "_Test Fiscal Year 2034"


class TestDeferredRevenueAndExpense(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_deferred_revenue")
		self.addCleanup(frappe.db.rollback, save_point="before_test_deferred_revenue")

	def test_revenue(self):
		# A year's service, booked monthly so far for January and February
		invoice, item = make_invoice("Sales Invoice", "_Test Deferred Service", 1200, "2033-01-01", "2033-12-31")
		book(invoice, item, DEFERRED_REVENUE, "2033-01-31", debit=100)
		book(invoice, item, DEFERRED_REVENUE, "2033-02-28", debit=100)
		# A reversal in the same month nets off
		book(invoice, item, DEFERRED_REVENUE, "2033-02-28", debit=10)
		book(invoice, item, DEFERRED_REVENUE, "2033-02-28", credit=10)
		# Only postings on the deferred account count
		book(invoice, item, "Sales - _TC", "2033-01-31", credit=100)

		# Two items, one still waiting for its first booking
		other_invoice, other_item = make_invoice("Sales Invoice", "_Test Deferred Support", 300, "2032-12-01", "2033-02-28")
		make_item(other_invoice, "Sales Invoice", "_Test Deferred Training", 50, "2033-03-01", "2033-03-31")
		book(other_invoice, other_item, DEFERRED_REVENUE, "2032-12-31", debit=100)
		book(other_invoice, other_item, DEFERRED_REVENUE, "2033-01-31", debit=100)

		columns, data, _message, chart = run_report()
		self.assertEqual([c["fieldname"] for c in columns][:3], ["name", "jan_2033", "feb_2033"])
		self.assertEqual(len(columns), 13)

		rows = {d.get("name"): d for d in data}
		self.assertEqual((rows[invoice].indent, rows[invoice].jan_2033, rows[invoice].feb_2033, rows[invoice].mar_2033), (0, 100, 100, 0))
		self.assertEqual((rows["_Test Deferred Service"].indent, rows["_Test Deferred Service"].jan_2033), (1, 100))
		# December's booking is before the period
		self.assertEqual((rows[other_invoice].jan_2033, rows[other_invoice].feb_2033), (100, 0))
		self.assertEqual(rows["_Test Deferred Training"].mar_2033, 0)

		self.assertEqual(data[-2], {})
		total = data[-1]
		self.assertEqual((total.name, total.jan_2033, total.feb_2033, total.dec_2033), ("Total Deferred Income", 200, 100, 0))
		self.assertEqual(chart["data"]["datasets"], [{"name": "Actual Posting", "chartType": "bar", "values": [200, 100] + [0] * 10}])
		self.assertEqual(chart["data"]["labels"][0], columns[1]["label"])

		# Quarterly, across two years
		columns, data = run_report(periodicity="Quarterly", to_fiscal_year=NEXT_YEAR)[:2]
		self.assertEqual(len(columns), 9)
		self.assertEqual(data[-1][columns[1]["fieldname"]], 300)

	def test_expense(self):
		invoice, item = make_invoice("Purchase Invoice", "_Test Deferred Rent", 600, "2033-01-01", "2033-06-30")
		# The booking moves the amount out of the deferred expense account
		book(invoice, item, DEFERRED_EXPENSE, "2033-01-31", credit=100)
		book(invoice, item, DEFERRED_EXPENSE, "2033-02-28", credit=100)

		data = run_report(type="Expense")[1]
		rows = {d.get("name"): d for d in data}
		self.assertEqual((rows[invoice].jan_2033, rows["_Test Deferred Rent"].feb_2033), (-100, -100))
		self.assertEqual((data[-1].name, data[-1].jan_2033), ("Total Deferred Expense", -100))

		# Sales invoices aren't expenses
		self.assertNotIn(invoice, [d.get("name") for d in run_report()[1]])

	def test_invoices_shown(self):
		expected = []
		for start, end, values in [
			# Service running into the period, or starting in it
			("2032-06-01", "2033-01-31", {}),
			("2033-12-31", "2034-03-31", {}),
		]:
			expected.append(make_invoice("Sales Invoice", "_Test Deferred Shown", 100, start, end, **values)[0])

		for start, end, values in [
			("2032-01-01", "2032-12-31", {}),
			("2034-01-01", "2034-12-31", {}),
			("2033-03-01", "2033-03-31", {"docstatus": 0}),
			("2033-03-01", "2033-03-31", {"docstatus": 2}),
			("2033-03-01", "2033-03-31", {"company": "_Test Company 1"}),
			("2033-03-01", "2033-03-31", {"enable_deferred_revenue": 0}),
		]:
			make_invoice("Sales Invoice", "_Test Deferred Hidden", 100, start, end, **values)

		names = [d.get("name") for d in run_report()[1] if d.get("indent") == 0]
		self.assertCountEqual(names, expected)

	def test_user_permissions(self):
		invoice = make_invoice("Sales Invoice", "_Test Deferred Permitted", 100, "2033-03-01", "2033-03-31")[0]
		other = make_invoice("Sales Invoice", "_Test Deferred Other", 100, "2033-03-01", "2033-03-31")[0]
		frappe.db.set_value("Sales Invoice", invoice, "cost_center", "_Test Cost Center 2 - _TC")
		frappe.db.set_value("Sales Invoice", other, "cost_center", "_Test Cost Center - _TC")

		# Invoices go by the Sales Invoice's own User Permissions
		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center 2 - _TC")
		names = [d.get("name") for d in run_report()[1] if d.get("indent") == 0]
		self.assertIn(invoice, names)
		self.assertNotIn(other, names)

	def test_default_filters(self):
		frappe.defaults.set_user_default("Company", "_Test Company")
		self.addCleanup(frappe.defaults.clear_user_default, "Company")

		columns, data, _message, chart = execute()
		self.assertEqual(len(columns), 13)
		self.assertEqual(data[-1].name, "Total Deferred Income")
		self.assertEqual([d["name"] for d in chart["data"]["datasets"]], ["Actual Posting", "Expected"])


def insert(doctype, **values):
	doc = frappe.get_doc({"doctype": doctype, **values})
	doc.name = frappe.generate_hash(length=10)
	doc.db_insert()
	return doc.name


def make_invoice(doctype, item_name, amount, start, end, docstatus=1, company="_Test Company", **item_values):
	# Inserted as they are: submitting an invoice also posts its GL, and booking deferred amounts commits
	invoice = insert(doctype, company=company, docstatus=docstatus, posting_date=start)
	return invoice, make_item(invoice, doctype, item_name, amount, start, end, docstatus=docstatus, **item_values)


def make_item(invoice, doctype, item_name, amount, start, end, docstatus=1, **values):
	if doctype == "Sales Invoice":
		deferred = {"enable_deferred_revenue": 1, "deferred_revenue_account": DEFERRED_REVENUE}
	else:
		deferred = {"enable_deferred_expense": 1, "deferred_expense_account": DEFERRED_EXPENSE}

	return insert(f"{doctype} Item", parent=invoice, parenttype=doctype, parentfield="items", docstatus=docstatus,
		item_code=item_name, item_name=item_name, base_net_amount=amount, service_start_date=start, service_end_date=end,
		**{**deferred, **values})


def book(invoice, item, account, posting_date, debit=0, credit=0):
	insert("GL Entry", company="_Test Company", account=account, voucher_no=invoice, voucher_detail_no=item,
		posting_date=posting_date, debit=debit, credit=credit)


def run_report(**filters):
	return execute({
		"company": "_Test Company", "from_fiscal_year": YEAR, "to_fiscal_year": YEAR, "periodicity": "Monthly",
		"type": "Revenue", **filters,
	})
