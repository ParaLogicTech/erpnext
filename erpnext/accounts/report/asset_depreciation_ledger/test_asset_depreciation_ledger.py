import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.report.asset_depreciation_ledger.asset_depreciation_ledger import execute
from erpnext.accounts.report.test_financial_statements import COMPANY, COST_CENTER, OTHER_COST_CENTER
from erpnext.tests.utils import make_restricted_user

DEPRECIATION_ACCOUNT = "Depreciation - _TC"
ACCUMULATED_DEPRECIATION_ACCOUNT = "_Test Accumulated Depreciations - _TC"


def make_depreciation_entry(asset, amount, posting_date, cost_center):
	je = frappe.get_doc({
		"doctype": "Journal Entry",
		"voucher_type": "Depreciation Entry",
		"company": COMPANY,
		"posting_date": posting_date,
		"accounts": [{
			"account": DEPRECIATION_ACCOUNT,
			"debit_in_account_currency": amount,
			"reference_type": "Asset",
			"reference_name": asset,
			"cost_center": cost_center,
		}, {
			"account": ACCUMULATED_DEPRECIATION_ACCOUNT,
			"credit_in_account_currency": amount,
			"reference_type": "Asset",
			"reference_name": asset,
			"cost_center": cost_center,
		}],
	})
	je.insert()
	je.submit()
	return je


class TestAssetDepreciationLedger(IntegrationTestCase):
	def setUp(self):
		from erpnext.assets.doctype.asset.test_asset import create_asset

		frappe.db.savepoint("before_test_asset_depreciation_ledger")
		self.addCleanup(frappe.db.rollback, save_point="before_test_asset_depreciation_ledger")

		self.asset = create_asset(asset_name="_Test Depreciation Ledger Asset", is_existing_asset=1, submit=1).name
		self.first_entry = make_depreciation_entry(self.asset, 30000, "2045-03-31", COST_CENTER)
		self.second_entry = make_depreciation_entry(self.asset, 20000, "2045-06-30", OTHER_COST_CENTER)

	def get_rows(self, **filters):
		filters = frappe._dict({"company": COMPANY, "from_date": "2045-01-01", "to_date": "2045-12-31", **filters})
		return [row for row in execute(filters)[1] if row.asset == self.asset]

	def test_depreciation_rows(self):
		rows = self.get_rows()
		self.assertEqual([(
			row.depreciation_entry,
			str(row.depreciation_date),
			row.depreciation_amount,
			row.accumulated_depreciation_amount,
			row.amount_after_depreciation,
		) for row in rows], [
			(self.first_entry.name, "2045-03-31", 30000, 30000, 70000),
			(self.second_entry.name, "2045-06-30", 20000, 50000, 50000),
		])
		self.assertEqual(rows[0].gross_purchase_amount, 100000)
		self.assertEqual(rows[0].asset_category, "Computers")

	def test_filters(self):
		self.assertEqual([row.depreciation_entry for row in self.get_rows(to_date="2045-04-30")], [self.first_entry.name])
		self.assertEqual(len(self.get_rows(asset=self.asset)), 2)
		self.assertEqual(len(self.get_rows(asset_category="Computers")), 2)

	def test_user_permissions(self):
		make_restricted_user(self, ["Accounts Manager"], "Cost Center", COST_CENTER)
		self.assertEqual([row.depreciation_entry for row in self.get_rows()], [self.first_entry.name])

	def test_requires_gl_entry_read(self):
		make_restricted_user(self, ["Purchase User"])
		self.assertRaises(frappe.PermissionError, self.get_rows)
