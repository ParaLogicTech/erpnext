# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, get_last_day, nowdate

from erpnext.assets.doctype.asset.test_asset import create_asset_data
from erpnext.assets.doctype.asset_value_adjustment.asset_value_adjustment import get_current_asset_value
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt


class TestAssetValueAdjustment(FrappeTestCase):
	def setUp(self):
		create_asset_data()

	def test_current_asset_value(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset_doc = frappe.get_doc("Asset", asset_name)

		month_end_date = get_last_day(nowdate())
		purchase_date = nowdate() if nowdate() != month_end_date else add_days(nowdate(), -15)

		asset_doc.available_for_use_date = purchase_date
		asset_doc.purchase_date = purchase_date
		asset_doc.calculate_depreciation = 1
		asset_doc.append("finance_books", {
			"expected_value_after_useful_life": 200,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": month_end_date,
		})
		asset_doc.submit()

		current_value = get_current_asset_value(asset_doc.name)
		self.assertEqual(current_value, 100000.0)

	def test_asset_depreciation_value_adjustment(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset_doc = frappe.get_doc("Asset", asset_name)
		asset_doc.calculate_depreciation = 1

		month_end_date = get_last_day(nowdate())
		purchase_date = nowdate() if nowdate() != month_end_date else add_days(nowdate(), -15)

		asset_doc.available_for_use_date = purchase_date
		asset_doc.purchase_date = purchase_date
		asset_doc.calculate_depreciation = 1
		asset_doc.append("finance_books", {
			"expected_value_after_useful_life": 200,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": month_end_date,
		})
		asset_doc.submit()

		current_value = get_current_asset_value(asset_doc.name)
		adj_doc = make_asset_value_adjustment(asset=asset_doc.name,
			current_asset_value=current_value, new_asset_value=50000.0)
		adj_doc.submit()

		expected_gle = (
			("_Test Accumulated Depreciations - _TC", 0.0, 50000.0),
			("_Test Depreciations - _TC", 50000.0, 0.0),
		)

		gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where voucher_type='Journal Entry' and voucher_no = %s
			order by account""", adj_doc.journal_entry)

		self.assertEqual(gle, expected_gle)


class TestAssetValueAdjustmentRescheduling(FrappeTestCase):
	def setUp(self):
		from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry
		from erpnext.assets.doctype.asset.test_asset import set_depreciation_settings_in_company

		set_depreciation_settings_in_company()
		create_asset_data()
		frappe.db.savepoint("before_test_asset_value_adjustment")
		self.addCleanup(frappe.db.rollback, save_point="before_test_asset_value_adjustment")

		self.asset = frappe.get_doc({
			"doctype": "Asset",
			"asset_name": "_Test Value Adjustment Asset",
			"asset_category": "Computers",
			"item_code": "Macbook Pro",
			"company": "_Test Company",
			"purchase_date": "2030-01-01",
			"available_for_use_date": "2030-01-01",
			"calculate_depreciation": 1,
			"is_existing_asset": 1,
			"gross_purchase_amount": 120000,
			"purchase_receipt_amount": 120000,
			"location": "Test Location",
			"asset_owner": "Company",
			"finance_books": [{
				"depreciation_method": "Straight Line",
				"total_number_of_depreciations": 12,
				"frequency_of_depreciation": 1,
				"depreciation_start_date": "2030-01-31",
			}],
		}).insert()
		self.asset.submit()
		make_depreciation_entry(self.asset.name, "2030-02-28")

	def get_unbooked_schedule(self):
		self.asset.load_from_db()
		return [d.depreciation_amount for d in self.asset.schedules if not d.journal_entry]

	def test_reschedule_after_adjustment(self):
		# the current value is filled in when left empty
		adjustment = make_asset_value_adjustment(asset=self.asset.name, date="2030-02-28", new_asset_value=50000)
		self.assertEqual(adjustment.current_asset_value, 100000)
		self.assertEqual(adjustment.difference_amount, 50000)
		adjustment.submit()

		# the new value is spread over the days left in the useful life
		schedule = self.get_unbooked_schedule()
		self.assertEqual(len(schedule), 10)
		self.assertEqual(schedule[:2], [5065.36, 4901.96])
		self.assertEqual(flt(sum(schedule), 2), 50000)
		self.assertEqual(self.asset.finance_books[0].value_after_depreciation, 50000)

		# a failed cancel is rolled back, as a request would be
		frappe.db.savepoint("before_cancel_adjustment")
		self.assertRaisesRegex(frappe.ValidationError, "Cancel the journal entry", adjustment.cancel)
		frappe.db.rollback(save_point="before_cancel_adjustment")

		# cancelling the entry and then the adjustment spreads the old value again
		frappe.get_doc("Journal Entry", adjustment.journal_entry).cancel()
		adjustment.load_from_db()
		self.assertFalse(adjustment.journal_entry)
		adjustment.cancel()
		schedule = self.get_unbooked_schedule()
		self.assertEqual(flt(sum(schedule), 2), 100000)
		self.assertEqual(self.asset.finance_books[0].value_after_depreciation, 100000)

	def test_date_before_purchase(self):
		self.assertRaisesRegex(
			frappe.ValidationError, "cannot be posted before Asset's purchase date",
			make_asset_value_adjustment, asset=self.asset.name, date="2029-12-31", new_asset_value=50000,
		)

	def test_asset_must_be_in_use(self):
		from unittest.mock import patch

		from erpnext.assets.doctype.asset.depreciation import scrap_asset

		draft = frappe.copy_doc(self.asset)
		draft.docstatus = 0
		draft.insert()
		self.assertRaisesRegex(frappe.ValidationError, "must be submitted",
			make_asset_value_adjustment, asset=draft.name, date="2030-02-28", new_asset_value=50000)

		adjustment = make_asset_value_adjustment(asset=self.asset.name, date="2030-02-28", new_asset_value=50000)
		adjustment.submit()
		with patch("erpnext.assets.doctype.asset.depreciation.today", return_value="2030-03-15"):
			scrap_asset(self.asset.name)

		# a disposed asset's value can't be adjusted, nor an adjustment of it undone
		self.assertRaisesRegex(frappe.ValidationError, "is disposed, its value cannot be adjusted",
			make_asset_value_adjustment, asset=self.asset.name, date="2030-03-15", new_asset_value=40000)

		frappe.get_doc("Journal Entry", adjustment.journal_entry).cancel()
		adjustment.reload()
		self.assertRaisesRegex(frappe.ValidationError, "is disposed, its value cannot be adjusted", adjustment.cancel)

	def test_current_value_for_form(self):
		from erpnext.assets.doctype.asset_value_adjustment.asset_value_adjustment import (
			get_current_asset_value_for_form,
		)
		from erpnext.tests.utils import make_restricted_user

		self.assertEqual(get_current_asset_value_for_form(self.asset.name), 100000)

		make_restricted_user(self, ["Stock User"])
		self.assertRaises(frappe.PermissionError, get_current_asset_value_for_form, self.asset.name)


def make_asset_value_adjustment(**args):
	args = frappe._dict(args)

	doc = frappe.get_doc({
		"doctype": "Asset Value Adjustment",
		"company": args.company or "_Test Company",
		"asset": args.asset,
		"date": args.date or nowdate(),
		"new_asset_value": args.new_asset_value,
		"current_asset_value": args.current_asset_value,
		"cost_center": args.cost_center or "Main - _TC",
	}).insert()

	return doc
