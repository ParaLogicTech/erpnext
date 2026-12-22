import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.report.stock_analytics.stock_analytics import execute

ITEM = "_Test Stock Analytics Item"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"


def run_report(**filters):
	return execute({
		"from_date": "2026-02-01",
		"to_date": "2026-05-31",
		"value_quantity": "Quantity",
		"range": "Monthly",
		"item_code": ITEM,
		**filters,
	})


def get_periods(**filters):
	columns, data = run_report(**filters)[:2]
	return {c["label"]: data[0][c["fieldname"]] for c in columns[4:]}


class TestStockAnalytics(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
		from erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation import create_stock_reconciliation

		make_item(ITEM, {"is_stock_item": 1, "valuation_method": "Moving Average"})

		# before the period
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=10, rate=10, posting_date="2026-01-10")
		make_stock_entry(item_code=ITEM, target=OTHER_WAREHOUSE, qty=5, rate=20, posting_date="2026-02-05")
		# nothing in March
		create_stock_reconciliation(item_code=ITEM, warehouse=WAREHOUSE, qty=8, rate=10, posting_date="2026-04-10")
		make_stock_entry(item_code=ITEM, source=WAREHOUSE, qty=3, posting_date="2026-05-03")
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=1, rate=10, posting_date="2026-05-20")

	def setUp(self):
		frappe.db.savepoint("before_test_stock_analytics")
		self.addCleanup(frappe.db.rollback, save_point="before_test_stock_analytics")

	def test_balance_by_month(self):
		columns, data, _message, chart = run_report()
		self.assertEqual([c["label"] for c in columns[4:]], ["Feb 2026", "Mar 2026", "Apr 2026", "May 2026"])
		self.assertEqual((data[0]["name"], data[0]["uom"]), (ITEM, "Nos"))
		# a month without entries keeps the balance; the reconciliation counts against its warehouse only
		self.assertEqual(get_periods(), {"Feb 2026": 15, "Mar 2026": 15, "Apr 2026": 13, "May 2026": 11})
		self.assertEqual((chart["data"]["labels"], chart["fieldtype"]), ([c["label"] for c in columns[4:]], "Float"))

	def test_value(self):
		self.assertEqual(get_periods(value_quantity="Value"),
			{"Feb 2026": 200, "Mar 2026": 200, "Apr 2026": 180, "May 2026": 160})
		self.assertEqual(run_report(value_quantity="Value")[3]["fieldtype"], "Currency")

	def test_periods_from_the_start_date(self):
		# periods count from the start date, not from the calendar
		self.assertEqual(get_periods(from_date="2026-02-15", to_date="2026-05-14"),
			{"Mar 2026": 15, "Apr 2026": 13, "May 2026": 10})
		self.assertEqual(get_periods(from_date="2026-01-01", to_date="2026-06-30", range="Quarterly"),
			{"Quarter 1 2026": 15, "Quarter 2 2026": 11})
		# both halves are named by the fiscal year
		columns, data = run_report(from_date="2026-01-01", to_date="2026-12-31", range="Half-Yearly")[:2]
		self.assertEqual([data[0][c["fieldname"]] for c in columns[4:]], [11, 11])

	def test_weekly(self):
		# 2026-05-01 is a Friday: each period runs Friday to Thursday and is named by its last day's week
		self.assertEqual(get_periods(from_date="2026-05-01", to_date="2026-05-21", range="Weekly"),
			{"Week 19 2026": 10, "Week 20 2026": 10, "Week 21 2026": 11})

	def test_filters(self):
		self.assertEqual(get_periods(warehouse=OTHER_WAREHOUSE)["May 2026"], 5)
		self.assertEqual(run_report(item_code=None, brand="_Test Brand")[1], [])
