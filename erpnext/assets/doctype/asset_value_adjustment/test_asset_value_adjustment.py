# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, get_last_day, nowdate

from erpnext.assets.doctype.asset.test_asset import create_asset_data
from erpnext.assets.doctype.asset_value_adjustment.asset_value_adjustment import get_current_asset_value
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt


class TestAssetValueAdjustment(IntegrationTestCase):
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
		adj_doc = make_asset_value_adjustment(asset=asset_doc.name, date=purchase_date,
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


class TestAssetValueAdjustmentRescheduling(IntegrationTestCase):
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

		# the unbooked rows are scaled to the new value, and the accumulated column carries on from the booked rows
		self.assertEqual(self.get_unbooked_schedule(), [5000] * 10)
		self.assertEqual(self.asset.finance_books[0].value_after_depreciation, 50000)
		self.assertEqual([d.accumulated_depreciation_amount for d in self.asset.schedules][1:4], [20000, 75000, 80000])
		self.assertEqual(self.asset.schedules[-1].accumulated_depreciation_amount, 120000)

		# a failed cancel is rolled back, as a request would be
		frappe.db.savepoint("before_cancel_adjustment")
		self.assertRaisesRegex(frappe.ValidationError, "Cancel the journal entry", adjustment.cancel)
		frappe.db.rollback(save_point="before_cancel_adjustment")

		# cancelling the entry and then the adjustment gives the old amounts back
		frappe.get_doc("Journal Entry", adjustment.journal_entry).cancel()
		adjustment.load_from_db()
		self.assertFalse(adjustment.journal_entry)
		adjustment.cancel()
		self.assertEqual(self.get_unbooked_schedule(), [10000] * 10)
		self.assertEqual(self.asset.finance_books[0].value_after_depreciation, 100000)
		self.assertEqual(self.asset.schedules[2].accumulated_depreciation_amount, 30000)

	def make_asset(self, books=None, **values):
		asset = frappe.copy_doc(self.asset)
		asset.update({"docstatus": 0, "finance_books": [], **values})
		for book in books or [{}]:
			asset.append("finance_books", {
				"depreciation_method": "Straight Line",
				"total_number_of_depreciations": 12,
				"frequency_of_depreciation": 1,
				"depreciation_start_date": "2030-01-31",
				**book,
			})
		asset.insert()
		asset.submit()
		return asset

	def test_value_after_useful_life_is_kept(self):
		from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry

		self.asset = self.make_asset([{"expected_value_after_useful_life": 12000}])
		make_depreciation_entry(self.asset.name, "2030-02-28")

		self.assertRaisesRegex(frappe.ValidationError, "cannot be less than the Expected Value After Useful Life",
			make_asset_value_adjustment, asset=self.asset.name, date="2030-02-28", new_asset_value=11000)
		self.assertRaisesRegex(frappe.ValidationError, "cannot be more than the Gross Purchase Amount",
			make_asset_value_adjustment, asset=self.asset.name, date="2030-02-28", new_asset_value=120001)

		# the value can go up to the cost
		make_asset_value_adjustment(asset=self.asset.name, date="2030-02-28", new_asset_value=120000).submit()
		self.assertEqual(self.get_unbooked_schedule(), [10800] * 10)

		make_asset_value_adjustment(asset=self.asset.name, date="2030-02-28", new_asset_value=60000).submit()
		self.assertEqual(self.get_unbooked_schedule(), [4800] * 10)

		# a row that won't be booked keeps its amount
		self.asset.schedules[-1].db_set("skip_depreciation_entry", 1)
		make_asset_value_adjustment(asset=self.asset.name, date="2030-02-28", new_asset_value=48000).submit()
		self.assertEqual(self.get_unbooked_schedule(), [4000] * 9 + [4800])

		# down to the value after useful life and back: the rows left at zero share the value equally
		adjustment = make_asset_value_adjustment(asset=self.asset.name, date="2030-02-28", new_asset_value=12000)
		adjustment.submit()
		self.assertEqual(self.get_unbooked_schedule(), [0] * 9 + [4800])
		frappe.get_doc("Journal Entry", adjustment.journal_entry).cancel()
		adjustment.load_from_db()
		adjustment.cancel()
		self.assertEqual(self.get_unbooked_schedule(), [4000] * 9 + [4800])

	def test_no_depreciation_left(self):
		from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry

		self.asset = self.make_asset([{"expected_value_after_useful_life": 12000}])
		make_depreciation_entry(self.asset.name, "2030-12-31")
		self.assertRaisesRegex(frappe.ValidationError, "no unbooked depreciation left",
			make_asset_value_adjustment(asset=self.asset.name, date="2030-12-31", new_asset_value=50000).submit)

	def test_depreciation_due_is_booked_first(self):
		from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry

		self.asset = self.make_asset()
		make_depreciation_entry(self.asset.name, "2030-01-31")

		# February and March are booked before the value is adjusted
		adjustment = make_asset_value_adjustment(asset=self.asset.name, date="2030-03-31", new_asset_value=50000)
		adjustment.submit()
		self.assertEqual((adjustment.current_asset_value, adjustment.difference_amount), (90000, 40000))

		# the last row takes the rounding difference
		self.assertEqual(self.get_unbooked_schedule(), [5555.56] * 8 + [5555.52])

		self.assertRaisesRegex(frappe.ValidationError, "cannot be posted before the last depreciation entry",
			make_asset_value_adjustment, asset=self.asset.name, date="2030-03-15", new_asset_value=40000)

	def test_only_the_adjusted_finance_book_changes(self):
		for name in ("_Test Asset Finance Book", "_Test Asset Tax Book"):
			if not frappe.db.exists("Finance Book", name):
				frappe.get_doc({"doctype": "Finance Book", "finance_book_name": name}).insert()

		self.asset = self.make_asset([
			{"finance_book": "_Test Asset Finance Book"},
			{"finance_book": "_Test Asset Tax Book", "total_number_of_depreciations": 4},
		])
		self.assertRaisesRegex(frappe.ValidationError, "select the one to adjust",
			make_asset_value_adjustment, asset=self.asset.name, date="2030-01-01", new_asset_value=60000)
		adjustment = make_asset_value_adjustment(asset=self.asset.name, date="2030-01-01",
			new_asset_value=60000, finance_book="_Test Asset Tax Book")
		adjustment.submit()

		self.asset.load_from_db()
		self.assertEqual([d.value_after_depreciation for d in self.asset.finance_books], [120000, 60000])
		self.assertEqual({d.depreciation_amount for d in self.asset.schedules if d.finance_book_id == "1"}, {10000})
		self.assertEqual({d.depreciation_amount for d in self.asset.schedules if d.finance_book_id == "2"}, {15000})
		self.assertEqual(frappe.db.get_value("Journal Entry", adjustment.journal_entry, "finance_book"), "_Test Asset Tax Book")

	def test_asset_without_depreciation(self):
		asset = frappe.copy_doc(self.asset)
		asset.update({"docstatus": 0, "calculate_depreciation": 0, "finance_books": [], "schedules": []})
		asset.insert()
		asset.submit()

		adjustment = make_asset_value_adjustment(asset=asset.name, date="2030-02-28", new_asset_value=70000)
		self.assertEqual(adjustment.current_asset_value, 120000)
		adjustment.submit()
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "value_after_depreciation"), 70000)

		frappe.get_doc("Journal Entry", adjustment.journal_entry).cancel()
		adjustment.load_from_db()
		adjustment.cancel()
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "value_after_depreciation"), 120000)

	def test_new_value_must_differ(self):
		self.assertRaisesRegex(frappe.ValidationError, "must differ from the Current Asset Value",
			make_asset_value_adjustment, asset=self.asset.name, date="2030-02-28", new_asset_value=100000)

		# March is booked at submit and brings the current value down to the new one
		adjustment = make_asset_value_adjustment(asset=self.asset.name, date="2030-03-31", new_asset_value=90000)
		self.assertRaisesRegex(frappe.ValidationError, "must differ from the Current Asset Value", adjustment.submit)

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
		"finance_book": args.finance_book,
	}).insert()

	return doc
