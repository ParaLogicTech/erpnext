from unittest.mock import patch

import frappe
from frappe import scrub
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.fixed_assets_statement.fixed_assets_statement import FixedAssetsStatement, execute
from erpnext.accounts.report.test_summarized_financial_statements import (
	account_row,
	clear_account_group_cache,
	group_row,
	make_group,
	post,
)

REPORT_DATE = "2036-06-30"
MACHINERY = "Test FAS Machinery - _TC"
DEPRECIATION = "Test FAS Machinery Depreciation - _TC"
VEHICLES = "Test FAS Vehicles - _TC"
BANK = "_Test Bank - _TC"


def get_values(**filters):
	columns, rows = execute({"company": "_Test Company", "report_date": REPORT_DATE, **filters})
	keys = [c["fieldname"] for c in columns[1:]]
	return keys, {d["fieldname"]: [d.get(k) for k in keys] for d in rows if d.get("fieldname")}


class TestFixedAssetsStatement(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		clear_account_group_cache()
		cls.addClassCleanup(clear_account_group_cache)

		for account_name, account_type in [
			("Test FAS Machinery", "Fixed Asset"),
			("Test FAS Machinery Depreciation", "Accumulated Depreciation"),
			("Test FAS Vehicles", "Fixed Asset"),
		]:
			if not frappe.db.exists("Account", f"{account_name} - _TC"):
				frappe.get_doc({
					"doctype": "Account", "account_name": account_name, "account_type": account_type,
					"parent_account": "Fixed Assets - _TC", "company": "_Test Company",
				}).insert()

		make_group("Test FAS Machinery", "Balance Sheet", "Asset", [account_row(MACHINERY), account_row(DEPRECIATION)],
			group_level="Fixed Asset Category")
		make_group("Test FAS Root", "Balance Sheet", "Asset", [group_row("Test FAS Machinery"), account_row(VEHICLES)],
			group_level="Fixed Asset Root")

		# last year
		post(MACHINERY, BANK, 1000, "2035-02-01")
		post("_Test Depreciations - _TC", DEPRECIATION, 100, "2035-12-31", cost_center="_Test Cost Center - _TC")
		# this year
		post(MACHINERY, BANK, 500, "2036-01-10")
		post(VEHICLES, BANK, 300, "2036-02-01")
		post("_Test Depreciations - _TC", DEPRECIATION, 50, "2036-03-31", cost_center="_Test Cost Center - _TC")

		# scrapping part of the machinery
		cls.scrap = frappe.get_doc({
			"doctype": "Journal Entry", "company": "_Test Company", "posting_date": "2036-04-15", "accounts": [
				{"account": DEPRECIATION, "debit_in_account_currency": 60},
				{"account": "_Test Gain/Loss on Asset Disposal - _TC", "debit_in_account_currency": 140,
					"cost_center": "_Test Cost Center - _TC"},
				{"account": MACHINERY, "credit_in_account_currency": 200},
			],
		}).insert()
		cls.scrap.submit()

		# selling a vehicle
		create_sales_invoice(income_account=VEHICLES, rate=100, posting_date="2036-05-01")
		# after the report date
		post(VEHICLES, BANK, 900, "2036-07-01")

	def setUp(self):
		frappe.db.savepoint("before_test_fixed_assets_statement")
		self.addCleanup(frappe.db.rollback, save_point="before_test_fixed_assets_statement")
		patcher = patch.object(FixedAssetsStatement, "get_asset_disposal_jvs", return_value={self.scrap.name})
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_statement(self):
		keys, values = get_values()
		self.assertEqual(keys, ["ag_test_fas_machinery", f"acc_{scrub(VEHICLES)}", "total"])
		self.assertEqual(values, {
			"asset_opening": [1000, 0, 1000],
			"asset_additions": [500, 300, 800],
			"asset_disposals": [-200, -100, -300],
			"asset_transfers": [0, 0, 0],
			"asset_closing": [1300, 200, 1500],
			# depreciation is shown as a positive amount
			"dep_opening": [100, 0, 100],
			"dep_charges": [50, 0, 50],
			"dep_disposals": [-60, 0, -60],
			"dep_transfers": [0, 0, 0],
			"dep_closing": [90, 0, 90],
			"nbv_closing": [1210, 200, 1410],
			"nbv_opening": [900, 0, 900],
		})

	def test_columns_and_links(self):
		columns, rows = execute({"company": "_Test Company", "report_date": REPORT_DATE})
		columns = {c["fieldname"]: c for c in columns}
		self.assertEqual(columns["ag_test_fas_machinery"]["account_group"], "Test FAS Machinery")
		self.assertEqual(columns[f"acc_{scrub(VEHICLES)}"]["account"], VEHICLES)
		self.assertEqual(columns["total"]["account_group"], "Test FAS Root")

		rows = {d["fieldname"]: d for d in rows if d.get("fieldname")}
		self.assertEqual(rows["asset_opening"]["description"], "As at 01 January 2036")
		self.assertEqual(rows["nbv_opening"]["description"], "At 31 December 2035")
		self.assertEqual((rows["asset_closing"]["from_date"], rows["asset_closing"]["to_date"]),
			(frappe.utils.getdate("2036-01-01"), frappe.utils.getdate(REPORT_DATE)))
		# the opening balances link to last year's ledger, up to its closing
		for fieldname in ("asset_opening", "dep_opening", "nbv_opening"):
			self.assertEqual((rows[fieldname]["from_date"], rows[fieldname]["to_date"]),
				(frappe.utils.getdate("2035-01-01"), frappe.utils.getdate("2035-12-31")), fieldname)

	def test_sub_group(self):
		keys, values = get_values(account_group="Test FAS Machinery")
		self.assertEqual(keys, [f"acc_{scrub(MACHINERY)}", f"acc_{scrub(DEPRECIATION)}", "total"])
		self.assertEqual(values["nbv_closing"], [1300, -90, 1210])

	def test_missing_root(self):
		frappe.db.set_value("Account Group", "Test FAS Root", "group_level", "Sub Group")
		clear_account_group_cache()
		self.addCleanup(clear_account_group_cache)
		self.assertRaisesRegex(frappe.ValidationError, "Fixed Asset Root", execute,
			{"company": "_Test Company", "report_date": REPORT_DATE})
