# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.unbilled_stock_balance.unbilled_stock_balance import execute

ITEM = "_Test Item"
WAREHOUSE = "_Test Warehouse - _TC"
FROM_DATE = "2026-11-01"
TO_DATE = "2026-11-20"


class TestUnbilledStockBalance(IntegrationTestCase):
	def setUp(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		frappe.db.savepoint("before_test_unbilled_stock_balance")
		self.addCleanup(frappe.db.rollback, save_point="before_test_unbilled_stock_balance")
		self.addCleanup(frappe.clear_document_cache, "Company", "_Test Company")

		self.account = frappe.db.exists("Account", {"account_name": "_Test Stock Delivered But Not Billed", "company": "_Test Company"})
		if not self.account:
			self.account = frappe.get_doc({"doctype": "Account", "account_name": "_Test Stock Delivered But Not Billed",
				"parent_account": "Current Assets - _TC", "company": "_Test Company"}).insert().name
		# Delivery Notes post to the unbilled stock account only with perpetual inventory
		frappe.db.set_value("Company", "_Test Company", {"stock_delivered_but_not_billed": self.account, "enable_perpetual_inventory": 1})
		frappe.clear_document_cache("Company", "_Test Company")
		frappe.local.enable_perpetual_inventory = {}
		self.addCleanup(setattr, frappe.local, "enable_perpetual_inventory", {})

		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=10, basic_rate=100, posting_date="2026-10-01")

	def test_delivered_billed_and_returned(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice, make_sales_return

		dn = make_delivery_note(4, "2026-11-02")
		self.assertEqual(dn.items[0].unbilled_stock_account, self.account)
		self.assertEqual(get_values(run_report()), [(dn.name, None, None, 400, 0, 0, 400)])

		# Billed in part
		si = make_sales_invoice(dn.name)
		si.update({"set_posting_time": 1, "posting_date": "2026-11-05"})
		si.items[0].qty = 1
		si.insert()
		si.submit()
		self.assertEqual(get_values(run_report()), [(dn.name, None, None, 400, 0, 100, 300)])

		# Returned in part: against the Delivery Note it was delivered by
		dn_return = make_sales_return(dn.name)
		dn_return.update({"set_posting_time": 1, "posting_date": "2026-11-06"})
		dn_return.items[0].qty = -1
		dn_return.insert()
		dn_return.submit()
		self.assertEqual(get_values(run_report()), [(dn.name, None, None, 400, 100, 100, 200)])

		# Billed in full
		si = make_sales_invoice(dn.name)
		si.update({"set_posting_time": 1, "posting_date": "2026-11-07"})
		si.insert()
		si.submit()
		self.assertEqual(get_values(run_report()), [(dn.name, None, None, 400, 100, 300, 0)])

	def test_only_deliveries_held_as_unbilled(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import (
			make_delivery_note as make_delivery_from_invoice,
		)
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		# Delivered after it was invoiced: straight to cost of goods sold
		si = create_sales_invoice(item_code=ITEM, qty=2, posting_date="2026-11-02")
		dn = make_delivery_from_invoice(si.name)
		dn.update({"set_posting_time": 1, "posting_date": "2026-11-03"})
		dn.insert()
		dn.submit()
		self.assertIsNone(dn.items[0].unbilled_stock_account)
		self.assertEqual(run_report(), [])

	def test_journal_entry(self):
		dn = make_delivery_note(2, "2026-11-02")

		# Cleared by hand: a row of its own, as a Journal Entry can't reference a Delivery Note
		jv = frappe.get_doc({
			"doctype": "Journal Entry", "company": "_Test Company", "posting_date": "2026-11-10",
			"accounts": [
				{"account": self.account, "credit_in_account_currency": 200, "cost_center": "_Test Cost Center - _TC"},
				{"account": "Cost of Goods Sold - _TC", "debit_in_account_currency": 200, "cost_center": "_Test Cost Center - _TC"},
			],
		}).insert()
		jv.submit()
		self.assertCountEqual(get_values(run_report()), [(dn.name, None, None, 200, 0, 0, 200), (None, None, jv.name, 0, 0, 200, -200)])
		self.assertEqual(sum(d.difference for d in run_report()), 0)

	def test_dates_and_company(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice

		before = make_delivery_note(1, "2026-10-20")
		dn = make_delivery_note(2, "2026-11-02")
		si = make_sales_invoice(dn.name)
		si.update({"set_posting_time": 1, "posting_date": "2026-11-25"})
		si.insert()
		si.submit()

		# Deliveries in the range, billed in it
		self.assertEqual(get_values(run_report()), [(dn.name, None, None, 200, 0, 0, 200)])
		self.assertEqual(get_values(run_report(to_date="2026-11-30")), [(dn.name, None, None, 200, 0, 200, 0)])
		self.assertEqual([d.delivery_note for d in run_report(from_date="2026-10-01")], [before.name, dn.name])
		# Delivered before the range, billed in it
		si = make_sales_invoice(before.name)
		si.update({"set_posting_time": 1, "posting_date": "2026-11-03"})
		si.insert()
		si.submit()
		rows = {d.delivery_note: d for d in run_report()}
		# A row of the invoice's, dated as it
		self.assertEqual(get_values([rows[before.name]]), [(before.name, si.name, None, 0, 0, 100, -100)])
		self.assertEqual(str(rows[before.name].posting_date), "2026-11-03")

		self.assertEqual(run_report(company="_Test Company 1"), [])
		self.assertRaises(frappe.ValidationError, run_report, from_date=TO_DATE, to_date=FROM_DATE)


def make_delivery_note(qty, posting_date):
	from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note

	return create_delivery_note(item_code=ITEM, warehouse=WAREHOUSE, qty=qty, rate=150, posting_date=posting_date)


def run_report(**filters):
	return execute({"company": "_Test Company", "from_date": FROM_DATE, "to_date": TO_DATE, **filters})[1]


def get_values(rows):
	return [(d.delivery_note, d.sales_invoice, d.journal_entry, d.delivered_value, d.returned_value, d.billed_value, d.difference)
		for d in rows]
