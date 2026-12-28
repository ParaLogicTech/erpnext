# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


from itertools import groupby
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, cstr, flt, get_last_day, getdate, nowdate

from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
from erpnext.assets.doctype.asset.asset import make_asset_movement, make_journal_entry, make_sales_invoice
from erpnext.assets.doctype.asset.depreciation import (
	depreciate_asset_on_disposal,
	get_depreciation_accounts,
	make_depreciation_entry,
	post_depreciation_entries,
	restore_asset,
	reverse_depreciation_on_disposal,
	scrap_asset,
)
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_invoice as make_invoice
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt
from erpnext.tests.utils import get_user_without_roles


class TestAsset(IntegrationTestCase):
	def setUp(self):
		set_depreciation_settings_in_company()
		create_asset_data()
		frappe.db.sql("delete from `tabTax Rule`")

	def test_purchase_asset(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1

		month_end_date = get_last_day(nowdate())
		purchase_date = nowdate() if nowdate() != month_end_date else add_days(nowdate(), -15)

		asset.available_for_use_date = purchase_date
		asset.purchase_date = purchase_date
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": month_end_date,
		})
		asset.submit()

		pi = make_invoice(pr.name)
		pi.supplier = "_Test Supplier"
		pi.insert()
		pi.submit()
		asset.load_from_db()
		self.assertEqual(asset.supplier, "_Test Supplier")
		self.assertEqual(asset.purchase_date, getdate(purchase_date))
		# Asset won't have reference to PI when purchased through PR
		self.assertEqual(asset.purchase_receipt, pr.name)

		expected_gle = (
			("Asset Received But Not Billed - _TC", 100000.0, 0.0),
			("Creditors - _TC", 0.0, 100000.0),
		)

		gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where voucher_type='Purchase Invoice' and voucher_no = %s
			order by account""", pi.name)
		self.assertEqual(gle, expected_gle)

		pi.cancel()
		asset.cancel()
		asset.load_from_db()
		pr.load_from_db()
		pr.cancel()
		self.assertEqual(asset.docstatus, 2)

		self.assertFalse(frappe.db.get_value("GL Entry",
			{"voucher_type": "Purchase Invoice", "voucher_no": pi.name}))

	def test_is_fixed_asset_set(self):
		asset = create_asset(is_existing_asset=1)
		doc = frappe.new_doc("Purchase Invoice")
		doc.company = asset.company
		doc.supplier = "_Test Supplier"
		doc.append("items", {
			"item_code": "Macbook Pro",
			"qty": 1,
			"asset": asset.name,
		})

		doc.set_missing_values()
		self.assertEqual(doc.items[0].is_fixed_asset, 1)

	def test_schedule_for_straight_line_method(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.available_for_use_date = "2030-01-01"
		asset.purchase_date = "2030-01-01"

		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 12,
			"depreciation_start_date": "2030-12-31",
		})
		asset.save()

		self.assertEqual(asset.status, "Draft")
		expected_schedules = [
			["2030-12-31", 30000.00, 30000.00],
			["2031-12-31", 30000.00, 60000.00],
			["2032-12-31", 30000.00, 90000.00],
		]

		schedules = [[cstr(d.schedule_date), d.depreciation_amount, d.accumulated_depreciation_amount]
			for d in asset.get("schedules")]

		self.assertEqual(schedules, expected_schedules)

	def test_schedule_for_straight_line_method_for_existing_asset(self):
		create_asset(is_existing_asset=1)
		asset = frappe.get_doc("Asset", {"asset_name": "Macbook Pro 1"})
		asset.calculate_depreciation = 1
		asset.number_of_depreciations_booked = 1
		asset.opening_accumulated_depreciation = 40000
		asset.available_for_use_date = "2030-06-06"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 12,
			"depreciation_start_date": "2030-12-31",
		})
		asset.insert()
		self.assertEqual(asset.status, "Draft")
		asset.save()
		expected_schedules = [
			["2030-12-31", 14246.58, 54246.58],
			["2031-12-31", 25000.00, 79246.58],
			["2032-06-06", 10753.42, 90000.00],
		]
		schedules = [[cstr(d.schedule_date), flt(d.depreciation_amount, 2), d.accumulated_depreciation_amount]
			for d in asset.get("schedules")]

		self.assertEqual(schedules, expected_schedules)

	def test_schedule_for_double_declining_method(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.available_for_use_date = "2030-01-01"
		asset.purchase_date = "2030-01-01"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Double Declining Balance",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 12,
			"depreciation_start_date": "2030-12-31",
		})
		asset.insert()
		self.assertEqual(asset.status, "Draft")
		asset.save()

		expected_schedules = [
			["2030-12-31", 66667.00, 66667.00],
			["2031-12-31", 22222.11, 88889.11],
			["2032-12-31", 1110.89, 90000.0],
		]

		schedules = [[cstr(d.schedule_date), d.depreciation_amount, d.accumulated_depreciation_amount]
			for d in asset.get("schedules")]

		self.assertEqual(schedules, expected_schedules)

	def test_schedule_for_double_declining_method_for_existing_asset(self):
		create_asset(is_existing_asset=1)
		asset = frappe.get_doc("Asset", {"asset_name": "Macbook Pro 1"})
		asset.calculate_depreciation = 1
		asset.is_existing_asset = 1
		asset.number_of_depreciations_booked = 1
		asset.opening_accumulated_depreciation = 50000
		asset.available_for_use_date = "2030-01-01"
		asset.purchase_date = "2029-11-30"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Double Declining Balance",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 12,
			"depreciation_start_date": "2030-12-31",
		})
		asset.insert()
		self.assertEqual(asset.status, "Draft")

		expected_schedules = [
			["2030-12-31", 33333.50, 83333.50],
			["2031-12-31", 6666.50, 90000.0],
		]

		schedules = [[cstr(d.schedule_date), d.depreciation_amount, d.accumulated_depreciation_amount]
			for d in asset.get("schedules")]

		self.assertEqual(schedules, expected_schedules)

	def test_schedule_for_prorated_straight_line_method(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.purchase_date = "2030-01-30"
		asset.is_existing_asset = 0
		asset.available_for_use_date = "2030-01-30"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 12,
			"depreciation_start_date": "2030-12-31",
		})

		asset.insert()
		asset.save()

		expected_schedules = [
			["2030-12-31", 27534.25, 27534.25],
			["2031-12-31", 30000.0, 57534.25],
			["2032-12-31", 30000.0, 87534.25],
			["2033-01-30", 2465.75, 90000.0],
		]

		schedules = [[cstr(d.schedule_date), flt(d.depreciation_amount, 2), flt(d.accumulated_depreciation_amount, 2)]
			for d in asset.get("schedules")]

		self.assertEqual(schedules, expected_schedules)

	def test_depreciation(self):
		pr = make_purchase_receipt(item_code="Macbook Pro", posting_date="2020-01-30",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.purchase_date = "2020-01-30"
		asset.available_for_use_date = "2020-01-30"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": "2020-12-31",
		})
		asset.insert()
		asset.submit()
		asset.load_from_db()
		self.assertEqual(asset.status, "Submitted")

		frappe.db.set_value("Company", "_Test Company", "series_for_depreciation_entry", "DEPR-")
		post_depreciation_entries(date="2021-01-01")
		asset.load_from_db()

		# check depreciation entry series
		self.assertEqual(asset.get("schedules")[0].journal_entry[:4], "DEPR")

		expected_gle = (
			("_Test Accumulated Depreciations - _TC", 0.0, 30000.0),
			("_Test Depreciations - _TC", 30000.0, 0.0),
		)

		gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where against_voucher_type='Asset' and against_voucher = %s
			order by account""", asset.name)

		self.assertEqual(gle, expected_gle)
		self.assertEqual(asset.get("value_after_depreciation"), 0)

	def test_depreciation_entry_for_wdv_without_pro_rata(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=8000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.available_for_use_date = "2030-01-01"
		asset.purchase_date = "2030-01-01"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 1000,
			"depreciation_method": "Written Down Value",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 12,
			"depreciation_start_date": "2030-12-31",
		})
		asset.save(ignore_permissions=True)

		self.assertEqual(asset.finance_books[0].rate_of_depreciation, 50.0)

		expected_schedules = [
			["2030-12-31", 4000.00, 4000.00],
			["2031-12-31", 2000.00, 6000.00],
			["2032-12-31", 1000.00, 7000.0],
		]

		schedules = [[cstr(d.schedule_date), flt(d.depreciation_amount, 2), flt(d.accumulated_depreciation_amount, 2)]
			for d in asset.get("schedules")]

		self.assertEqual(schedules, expected_schedules)

	def test_pro_rata_depreciation_entry_for_wdv(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=8000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.available_for_use_date = "2030-06-06"
		asset.purchase_date = "2030-01-01"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 1000,
			"depreciation_method": "Written Down Value",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 12,
			"depreciation_start_date": "2030-12-31",
		})
		asset.save(ignore_permissions=True)

		self.assertEqual(asset.finance_books[0].rate_of_depreciation, 50.0)

		expected_schedules = [
			["2030-12-31", 2279.45, 2279.45],
			["2031-12-31", 2860.28, 5139.73],
			["2032-12-31", 1430.14, 6569.87],
			["2033-06-06", 430.13, 7000.0],
		]

		schedules = [[cstr(d.schedule_date), flt(d.depreciation_amount, 2), flt(d.accumulated_depreciation_amount, 2)]
			for d in asset.get("schedules")]

		self.assertEqual(schedules, expected_schedules)

	def test_depreciation_entry_cancellation(self):
		pr = make_purchase_receipt(item_code="Macbook Pro", posting_date="2020-06-06",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.available_for_use_date = "2020-06-06"
		asset.purchase_date = "2020-06-06"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": "2020-12-31",
		})
		asset.insert()
		asset.submit()
		post_depreciation_entries(date="2021-01-01")

		asset.load_from_db()

		# cancel depreciation entry
		depr_entry = asset.get("schedules")[0].journal_entry
		self.assertTrue(depr_entry)
		frappe.get_doc("Journal Entry", depr_entry).cancel()

		asset.load_from_db()
		depr_entry = asset.get("schedules")[0].journal_entry
		self.assertFalse(depr_entry)

	def test_scrap_asset(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.available_for_use_date = nowdate()
		asset.purchase_date = nowdate()
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": nowdate(),
		})
		asset.insert()
		asset.submit()

		post_depreciation_entries(date=add_months(nowdate(), 10))

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, scrap_asset, asset.name)
		frappe.set_user("Administrator")

		# scrapped on the date depreciation is booked up to
		with patch("erpnext.assets.doctype.asset.depreciation.today", return_value=add_months(nowdate(), 10)):
			scrap_asset(asset.name)

		asset.load_from_db()
		self.assertEqual(asset.status, "Scrapped")
		self.assertTrue(asset.journal_entry_for_scrap)

		expected_gle = (
			("_Test Accumulated Depreciations - _TC", 30000.0, 0.0),
			("_Test Fixed Asset - _TC", 0.0, 100000.0),
			("_Test Gain/Loss on Asset Disposal - _TC", 70000.0, 0.0),
		)

		gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where voucher_type='Journal Entry' and voucher_no = %s
			order by account""", asset.journal_entry_for_scrap)
		self.assertEqual(gle, expected_gle)

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, restore_asset, asset.name)
		frappe.set_user("Administrator")

		restore_asset(asset.name)

		asset.load_from_db()
		self.assertFalse(asset.journal_entry_for_scrap)
		self.assertEqual(asset.status, "Partially Depreciated")

	def test_asset_sale(self):
		pr = make_purchase_receipt(item_code="Macbook Pro", posting_date="2020-06-06",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.available_for_use_date = "2020-06-06"
		asset.purchase_date = "2020-06-06"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": "2020-12-31",
		})
		asset.insert()
		asset.submit()
		post_depreciation_entries(date="2021-01-01")

		si = make_sales_invoice(asset=asset.name, item_code="Macbook Pro", company="_Test Company")
		si.customer = "_Test Customer"
		# sold on the date depreciation is booked up to
		si.set_posting_time = 1
		si.posting_date = "2020-12-31"
		si.due_date = nowdate()
		si.get("items")[0].rate = 25000
		si.insert()
		si.submit()

		self.assertEqual(frappe.db.get_value("Asset", asset.name, "status"), "Sold")

		expected_gle = (
			("_Test Accumulated Depreciations - _TC", 20392.16, 0.0),
			("_Test Fixed Asset - _TC", 0.0, 100000.0),
			("_Test Gain/Loss on Asset Disposal - _TC", 54607.84, 0.0),
			("Debtors - _TC", 25000.0, 0.0),
		)

		gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where voucher_type='Sales Invoice' and voucher_no = %s
			order by account""", si.name)

		self.assertEqual(gle, expected_gle)

		si.cancel()
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "status"), "Partially Depreciated")

	def test_asset_expected_value_after_useful_life(self):
		pr = make_purchase_receipt(item_code="Macbook Pro", posting_date="2020-06-06",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset = frappe.get_doc("Asset", asset_name)
		asset.calculate_depreciation = 1
		asset.available_for_use_date = "2020-06-06"
		asset.purchase_date = "2020-06-06"
		asset.append("finance_books", {
			"expected_value_after_useful_life": 10000,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": "2020-06-06",
		})
		asset.insert()
		accumulated_depreciation_after_full_schedule = \
			max([d.accumulated_depreciation_amount for d in asset.get("schedules")])

		asset_value_after_full_schedule = (flt(asset.gross_purchase_amount) -
			flt(accumulated_depreciation_after_full_schedule))

		self.assertTrue(asset.finance_books[0].expected_value_after_useful_life >= asset_value_after_full_schedule)

	def test_cwip_accounting(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=5000, do_not_submit=True, location="Test Location")

		pr.set("taxes", [{
			"category": "Total",
			"add_deduct_tax": "Add",
			"charge_type": "On Net Total",
			"account_head": "_Test Account Service Tax - _TC",
			"description": "_Test Account Service Tax",
			"cost_center": "Main - _TC",
			"rate": 5.0,
		}, {
			"category": "Valuation and Total",
			"add_deduct_tax": "Add",
			"charge_type": "On Net Total",
			"account_head": "_Test Account Shipping Charges - _TC",
			"description": "_Test Account Shipping Charges",
			"cost_center": "Main - _TC",
			"rate": 5.0,
		}])

		pr.submit()

		expected_gle = (
			("Asset Received But Not Billed - _TC", 0.0, 5250.0),
			("CWIP Account - _TC", 5250.0, 0.0),
		)

		pr_gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where voucher_type='Purchase Receipt' and voucher_no = %s
			order by account""", pr.name)

		self.assertEqual(pr_gle, expected_gle)

		pi = make_invoice(pr.name)
		pi.submit()

		expected_gle = (
			("_Test Account Service Tax - _TC", 250.0, 0.0),
			("_Test Account Shipping Charges - _TC", 250.0, 0.0),
			("Asset Received But Not Billed - _TC", 5250.0, 0.0),
			("Creditors - _TC", 0.0, 5500.0),
			("Expenses Included In Asset Valuation - _TC", 0.0, 250.0),
		)

		pi_gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where voucher_type='Purchase Invoice' and voucher_no = %s
			order by account""", pi.name)

		self.assertEqual(pi_gle, expected_gle)

		asset = frappe.db.get_value("Asset",
			{"purchase_receipt": pr.name, "docstatus": 0}, "name")

		asset_doc = frappe.get_doc("Asset", asset)

		month_end_date = get_last_day(nowdate())
		asset_doc.available_for_use_date = nowdate() if nowdate() != month_end_date else add_days(nowdate(), -15)
		self.assertEqual(asset_doc.gross_purchase_amount, 5250.0)

		asset_doc.append("finance_books", {
			"expected_value_after_useful_life": 200,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": month_end_date,
		})
		asset_doc.submit()

		expected_gle = (
			("_Test Fixed Asset - _TC", 5250.0, 0.0),
			("CWIP Account - _TC", 0.0, 5250.0),
		)

		gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where voucher_type='Asset' and voucher_no = %s
			order by account""", asset_doc.name)

		self.assertEqual(gle, expected_gle)

	def test_gle_with_cwip_toggling(self):
		# TEST: purchase an asset with cwip enabled and then disable cwip and try submitting the asset
		frappe.db.set_value("Asset Category", "Computers", "enable_cwip_accounting", 1)

		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=1, rate=5000, do_not_submit=True, location="Test Location")
		pr.set("taxes", [{
			"category": "Total",
			"add_deduct_tax": "Add",
			"charge_type": "On Net Total",
			"account_head": "_Test Account Service Tax - _TC",
			"description": "_Test Account Service Tax",
			"cost_center": "Main - _TC",
			"rate": 5.0,
		}, {
			"category": "Valuation and Total",
			"add_deduct_tax": "Add",
			"charge_type": "On Net Total",
			"account_head": "_Test Account Shipping Charges - _TC",
			"description": "_Test Account Shipping Charges",
			"cost_center": "Main - _TC",
			"rate": 5.0,
		}])
		pr.submit()
		expected_gle = (
			("Asset Received But Not Billed - _TC", 0.0, 5250.0),
			("CWIP Account - _TC", 5250.0, 0.0),
		)
		pr_gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where voucher_type='Purchase Receipt' and voucher_no = %s
			order by account""", pr.name)
		self.assertEqual(pr_gle, expected_gle)

		pi = make_invoice(pr.name)
		pi.submit()
		expected_gle = (
			("_Test Account Service Tax - _TC", 250.0, 0.0),
			("_Test Account Shipping Charges - _TC", 250.0, 0.0),
			("Asset Received But Not Billed - _TC", 5250.0, 0.0),
			("Creditors - _TC", 0.0, 5500.0),
			("Expenses Included In Asset Valuation - _TC", 0.0, 250.0),
		)
		pi_gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where voucher_type='Purchase Invoice' and voucher_no = %s
			order by account""", pi.name)
		self.assertEqual(pi_gle, expected_gle)

		asset = frappe.db.get_value("Asset", {"purchase_receipt": pr.name, "docstatus": 0}, "name")
		asset_doc = frappe.get_doc("Asset", asset)
		month_end_date = get_last_day(nowdate())
		asset_doc.available_for_use_date = nowdate() if nowdate() != month_end_date else add_days(nowdate(), -15)
		self.assertEqual(asset_doc.gross_purchase_amount, 5250.0)
		asset_doc.append("finance_books", {
			"expected_value_after_useful_life": 200,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": month_end_date,
		})

		# disable cwip and try submitting
		frappe.db.set_value("Asset Category", "Computers", "enable_cwip_accounting", 0)
		asset_doc.submit()
		# asset should have gl entries even if cwip is disabled
		expected_gle = (
			("_Test Fixed Asset - _TC", 5250.0, 0.0),
			("CWIP Account - _TC", 0.0, 5250.0),
		)
		gle = frappe.db.sql("""select account, debit, credit from `tabGL Entry`
			where voucher_type='Asset' and voucher_no = %s
			order by account""", asset_doc.name)
		self.assertEqual(gle, expected_gle)

		frappe.db.set_value("Asset Category", "Computers", "enable_cwip_accounting", 1)

	def test_gle_without_cwip(self):
		# the invoice books the fixed asset account, so the asset books nothing
		frappe.db.set_value("Asset Category", "Computers", "enable_cwip_accounting", 0)
		self.addCleanup(frappe.db.set_value, "Asset Category", "Computers", "enable_cwip_accounting", 1)
		pr = make_purchase_receipt(item_code="Macbook Pro", qty=1, rate=5000, location="Test Location")
		make_invoice(pr.name).submit()

		asset = frappe.get_doc("Asset", {"purchase_receipt": pr.name})
		asset.available_for_use_date = pr.posting_date
		asset.calculate_depreciation = 0
		asset.submit()
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_type": "Asset", "voucher_no": asset.name}))

	def test_expense_head(self):
		pr = make_purchase_receipt(item_code="Macbook Pro",
			qty=2, rate=200000.0, location="Test Location")

		doc = make_invoice(pr.name)

		self.assertEqual("Asset Received But Not Billed - _TC", doc.items[0].expense_account)


class TestAssetDepreciationAndDisposal(IntegrationTestCase):
	def setUp(self):
		set_depreciation_settings_in_company()
		create_asset_data()
		frappe.db.savepoint("before_test_asset_behaviour")
		self.addCleanup(frappe.db.rollback, save_point="before_test_asset_behaviour")

	def assertSaveFails(self, doc, message):
		# a failed save leaves a new modified timestamp on the document
		modified = doc.modified
		self.assertRaisesRegex(frappe.ValidationError, message, doc.save)
		doc.modified = modified

	def make_depreciating_asset(self, submit=False, **finance_book):
		asset = frappe.get_doc({
			"doctype": "Asset",
			"asset_name": "_Test Depreciating Asset",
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
		})
		asset.append("finance_books", {
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 12,
			"frequency_of_depreciation": 1,
			"depreciation_start_date": "2030-01-31",
			"expected_value_after_useful_life": 0,
			**finance_book,
		})
		asset.insert()
		if submit:
			asset.submit()
		return asset

	def test_purchase_amount_per_asset(self):
		pr = make_purchase_receipt(item_code="Macbook Pro", qty=2, rate=5500, do_not_submit=True, location="Test Location")
		# 1000 off the whole receipt leaves 5000 a unit
		pr.apply_discount_on = "Net Total"
		pr.discount_amount = 1000
		pr.append("taxes", {
			"category": "Valuation and Total",
			"add_deduct_tax": "Add",
			"charge_type": "On Net Total",
			"account_head": "_Test Account Shipping Charges - _TC",
			"description": "_Test Account Shipping Charges",
			"cost_center": "Main - _TC",
			"rate": 5.0,
		})
		pr.submit()
		self.assertEqual(pr.items[0].item_tax_amount, 500)

		assets = frappe.get_all("Asset", {"purchase_receipt": pr.name}, pluck="name")
		self.assertEqual(len(assets), 2)
		for name in assets:
			asset = frappe.get_doc("Asset", name)
			asset.calculate_depreciation = 0
			# each asset carries its share of the discount and of the row's valuation tax
			self.assertEqual(asset.gross_purchase_amount, 5250)
			asset.save()
			self.assertEqual(asset.gross_purchase_amount, 5250)
			self.assertEqual(asset.purchase_receipt_amount, 5250)

	def test_purchase_receipt_with_the_item_twice(self):
		pr = make_purchase_receipt(item_code="Macbook Pro", qty=1, rate=5000, do_not_submit=True, location="Test Location")
		pr.append("items", {**pr.items[0].as_dict(), "name": None, "idx": None, "rate": 7000})
		pr.submit()

		asset = frappe.get_doc({
			"doctype": "Asset",
			"asset_name": "_Test Asset From Receipt",
			"item_code": "Macbook Pro",
			"purchase_receipt": pr.name,
			"available_for_use_date": pr.posting_date,
			"location": "Test Location",
			"asset_owner": "Company",
		})
		self.assertRaisesRegex(frappe.ValidationError, "Multiple rows with the same item code", asset.insert)

		# with the row picked, the asset takes its values from it
		asset.item_detail = pr.items[1].name
		asset.insert()
		self.assertEqual(asset.gross_purchase_amount, 7000)
		self.assertEqual(asset.purchase_vendor, "_Test Supplier")
		self.assertEqual(asset.company, "_Test Company")

	def test_monthly_pro_rata_schedule(self):
		asset = self.make_depreciating_asset()
		asset.allow_monthly_depreciation = 1
		asset.available_for_use_date = "2030-01-15"
		asset.purchase_date = "2030-01-15"
		asset.save()

		schedules = [(str(d.schedule_date), d.depreciation_amount) for d in asset.schedules]
		self.assertEqual(len(schedules), 13)
		# 17 of January's 31 days, then full months, then the rest on the last day of the useful life
		self.assertEqual(schedules[0], ("2030-01-31", 5161.29))
		self.assertEqual(schedules[1], ("2030-02-28", 10000))
		self.assertEqual(schedules[-1], ("2031-01-15", 4838.71))
		self.assertEqual([d[0] for d in schedules], sorted(d[0] for d in schedules))
		self.assertEqual(asset.schedules[-1].accumulated_depreciation_amount, 120000)

	def test_monthly_schedule_starting_on_the_use_date(self):
		asset = self.make_depreciating_asset(depreciation_start_date="2030-11-15")
		asset.allow_monthly_depreciation = 1
		asset.available_for_use_date = "2030-11-15"
		asset.purchase_date = "2030-11-15"
		asset.save()

		# one row a month up to the end of the useful life, not two rows on its last day
		schedule_dates = [str(d.schedule_date) for d in asset.schedules]
		self.assertEqual(len(schedule_dates), 12)
		self.assertEqual(schedule_dates[-2:], ["2031-10-15", "2031-11-15"])
		self.assertEqual(asset.schedules[-1].depreciation_amount, 10000)
		self.assertEqual(asset.schedules[-1].accumulated_depreciation_amount, 120000)

	def test_monthly_schedule_of_yearly_depreciation(self):
		asset = self.make_depreciating_asset(
			total_number_of_depreciations=2,
			frequency_of_depreciation=12,
			depreciation_start_date="2030-12-31",
		)
		asset.allow_monthly_depreciation = 1
		asset.available_for_use_date = "2030-03-15"
		asset.purchase_date = "2030-03-15"
		asset.save()

		schedule_dates = [str(d.schedule_date) for d in asset.schedules]
		# March to December, all of 2031, then January to the 15th of March 2032
		self.assertEqual(len(schedule_dates), 25)
		self.assertEqual(schedule_dates[0], "2030-03-31")
		self.assertEqual(schedule_dates[-3:], ["2032-01-31", "2032-02-29", "2032-03-15"])
		self.assertEqual(asset.schedules[-1].accumulated_depreciation_amount, 120000)

	def test_non_yearly_written_down_value(self):
		# the rate is yearly: each year's amount is spread evenly over its quarters
		asset = self.make_depreciating_asset(
			depreciation_method="Written Down Value",
			total_number_of_depreciations=12,
			frequency_of_depreciation=3,
			depreciation_start_date="2030-03-31",
			expected_value_after_useful_life=12000,
		)
		self.assertEqual(asset.finance_books[0].rate_of_depreciation, 53.6)
		self.assertEqual(
			[d.depreciation_amount for d in asset.schedules],
			[16080] * 4 + [7461.12] * 4 + [3461.96] * 3 + [3449.64],
		)

		# monthly with a partial first month: 16 of January's 31 days, then the year from what is left
		asset.available_for_use_date = asset.purchase_date = "2030-01-15"
		asset.finance_books[0].update({
			"total_number_of_depreciations": 12,
			"frequency_of_depreciation": 1,
			"depreciation_start_date": "2030-01-31",
			"rate_of_depreciation": 0,
		})
		asset.save()
		self.assertEqual(asset.finance_books[0].rate_of_depreciation, 90)
		self.assertEqual(
			[(str(d.schedule_date), d.depreciation_amount) for d in asset.schedules],
			[("2030-01-31", 4645.16)] + [(str(getdate(add_months("2030-01-31", n))), 8651.61) for n in range(1, 12)]
			+ [("2031-01-15", 8187.13)],
		)

		# an existing asset with two quarters booked finishes its first year in two more
		asset.available_for_use_date = asset.purchase_date = "2030-01-01"
		asset.opening_accumulated_depreciation = 32160
		asset.number_of_depreciations_booked = 2
		asset.finance_books[0].update({
			"frequency_of_depreciation": 3,
			"depreciation_start_date": "2030-09-30",
			"rate_of_depreciation": 0,
		})
		asset.save()
		amounts = [d.depreciation_amount for d in asset.schedules]
		self.assertEqual([len(list(group)) for _, group in groupby(amounts)], [2, 4, 3, 1])

	def test_manual_schedule_is_kept(self):
		asset = self.make_depreciating_asset(depreciation_method="Manual", expected_value_after_useful_life=20000)
		asset.set("schedules", [])
		asset.append("schedules", {"schedule_date": "2030-01-31", "depreciation_amount": 70000, "finance_book_id": 1})
		asset.append("schedules", {"schedule_date": "2030-06-30", "depreciation_amount": 30000, "finance_book_id": 1})
		asset.save()

		self.assertEqual(
			[(str(d.schedule_date), d.depreciation_amount, d.accumulated_depreciation_amount) for d in asset.schedules],
			[("2030-01-31", 70000, 70000), ("2030-06-30", 30000, 100000)],
		)

		# a straight line schedule is rebuilt on save
		asset.finance_books[0].depreciation_method = "Straight Line"
		asset.save()
		self.assertEqual(len(asset.schedules), 12)
		self.assertEqual(asset.schedules[0].depreciation_amount, 8333.33)

	def test_manual_schedule_depreciation(self):
		asset = self.make_depreciating_asset(depreciation_method="Manual", expected_value_after_useful_life=20000)
		asset.set("schedules", [])
		asset.append("schedules", {"schedule_date": "2030-01-31", "depreciation_amount": 70000, "finance_book_id": 1})
		asset.append("schedules", {"schedule_date": "2030-06-30", "depreciation_amount": 30000, "finance_book_id": 1})
		# a value copied from an amended or imported asset is replaced
		asset.finance_books[0].value_after_depreciation = 5000
		asset.save()
		asset.submit()

		make_depreciation_entry(asset.name, "2030-01-31")
		asset.load_from_db()
		self.assertEqual(asset.finance_books[0].value_after_depreciation, 50000)
		self.assertEqual(asset.status, "Partially Depreciated")

	def test_existing_asset_opening_depreciation(self):
		asset = self.make_depreciating_asset()
		asset.opening_accumulated_depreciation = 130000
		self.assertSaveFails(asset, "Opening Accumulated Depreciation must be less than equal to 120000")

		asset.opening_accumulated_depreciation = 30000
		asset.number_of_depreciations_booked = 0
		self.assertSaveFails(asset, "Please set Number of Depreciations Booked")

		asset.number_of_depreciations_booked = 13
		self.assertSaveFails(asset, "cannot be greater than Total Number of Depreciations")

		asset.number_of_depreciations_booked = 3
		asset.save()
		# the remaining 90000 is spread over the 9 depreciations left
		self.assertEqual(len(asset.schedules), 9)
		self.assertEqual(asset.schedules[0].depreciation_amount, 10000)
		self.assertEqual(asset.schedules[-1].accumulated_depreciation_amount, 120000)

		# a new asset has no opening depreciation
		frappe.db.set_value("Asset Category", "Computers", "enable_cwip_accounting", 0)
		asset.is_existing_asset = 0
		asset.save()
		self.assertEqual(asset.opening_accumulated_depreciation, 0)
		self.assertEqual(asset.number_of_depreciations_booked, 0)
		self.assertEqual(len(asset.schedules), 12)

	def test_depreciation_start_date(self):
		asset = self.make_depreciating_asset()
		asset.finance_books[0].depreciation_start_date = "2029-12-31"
		self.assertSaveFails(asset, "cannot be before Purchase Date")

		asset.purchase_date = "2029-12-01"
		self.assertSaveFails(asset, "cannot be before Available-for-use Date")

		asset.available_for_use_date = "2029-11-30"
		self.assertSaveFails(asset, "Available-for-use Date should be after purchase date")

	def test_finance_books(self):
		for name in ("_Test Asset Finance Book", "_Test Asset Tax Book"):
			if not frappe.db.exists("Finance Book", name):
				frappe.get_doc({"doctype": "Finance Book", "finance_book_name": name}).insert()

		asset = self.make_depreciating_asset(finance_book="_Test Asset Finance Book")
		row = asset.finance_books[0].as_dict()
		row.pop("name")
		asset.append("finance_books", {**row, "idx": None})
		self.assertSaveFails(asset, "Please use a different Finance Book")

		asset.finance_books[1].finance_book = None
		self.assertSaveFails(asset, "Finance Book should not be empty")

		asset.finance_books[1].finance_book = "_Test Asset Tax Book"
		asset.finance_books[1].total_number_of_depreciations = 6
		asset.save()
		self.assertEqual(len([d for d in asset.schedules if d.finance_book == "_Test Asset Finance Book"]), 12)
		self.assertEqual(len([d for d in asset.schedules if d.finance_book == "_Test Asset Tax Book"]), 6)
		# useful life comes from the first book
		self.assertEqual(asset.useful_life, 1)

	def test_item_must_be_a_fixed_asset(self):
		asset = self.make_depreciating_asset()
		asset.item_code = "_Test Non Stock Item"
		self.assertSaveFails(asset, "must be a Fixed Asset Item")

		item = frappe.get_doc("Item", "Macbook Pro")
		item.disabled = 1
		item.save()
		asset.item_code = "Macbook Pro"
		self.assertSaveFails(asset, "has been disabled")

	def test_post_depreciation_entries(self):
		first = self.make_depreciating_asset(submit=True)
		second = self.make_depreciating_asset(submit=True)
		second.db_set("asset_name", "_Test Depreciating Asset 2")
		frappe.db.set_value("Depreciation Schedule", first.schedules[1].name, "skip_depreciation_entry", 1)

		def booked(asset):
			return [d.idx for d in frappe.get_doc("Asset", asset.name).schedules if d.journal_entry]

		with patch.object(frappe.db, "commit"), patch.object(frappe.db, "rollback"):
			frappe.db.set_single_value("Accounts Settings", "book_asset_depreciation_entry_automatically", 0)
			post_depreciation_entries(date="2030-03-31")
			self.assertEqual(booked(first), [])

			frappe.db.set_single_value("Accounts Settings", "book_asset_depreciation_entry_automatically", 1)
			post_depreciation_entries(date="2030-03-31")

		# rows due by the date are booked, a row marked to skip is left
		self.assertEqual(booked(first), [1, 3])
		self.assertEqual(booked(second), [1, 2, 3])
		first.load_from_db()
		self.assertEqual(first.status, "Partially Depreciated")
		self.assertEqual(first.finance_books[0].value_after_depreciation, 100000)

	def test_failed_depreciation_entry_is_logged(self):
		failing = self.make_depreciating_asset(submit=True)
		other = self.make_depreciating_asset(submit=True)

		def make_entry(asset_name, date):
			if asset_name == failing.name:
				raise frappe.ValidationError("Depreciation failed")
			return make_depreciation_entry(asset_name, date)

		with (
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
			patch("erpnext.assets.doctype.asset.depreciation.make_depreciation_entry", side_effect=make_entry),
		):
			post_depreciation_entries(date="2030-01-31")

		self.assertTrue(frappe.db.exists("Error Log", {"reference_doctype": "Asset", "reference_name": failing.name}))
		self.assertTrue(frappe.get_doc("Asset", other.name).schedules[0].journal_entry)

	def test_fully_depreciated_asset(self):
		asset = self.make_depreciating_asset(submit=True)
		make_depreciation_entry(asset.name, "2030-12-31")
		asset.load_from_db()
		self.assertEqual(asset.status, "Fully Depreciated")
		self.assertEqual(asset.finance_books[0].value_after_depreciation, 0)

		# cancelling the asset cancels its depreciation entries
		entries = [d.journal_entry for d in asset.schedules]
		asset.cancel()
		self.assertEqual({frappe.db.get_value("Journal Entry", d, "docstatus") for d in entries}, {2})
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "value_after_depreciation"), 120000)

	def test_scrap_asset_validations(self):
		asset = self.make_depreciating_asset()
		self.assertRaisesRegex(frappe.ValidationError, "must be submitted", scrap_asset, asset.name)

		asset.submit()
		self.assertRaisesRegex(frappe.ValidationError, "is not scrapped", restore_asset, asset.name)

		scrap_asset(asset.name)
		self.assertRaisesRegex(frappe.ValidationError, "cannot be scrapped, as it is already Scrapped", scrap_asset, asset.name)

		# the scrap entry is undone by restoring the asset, not by cancelling it
		scrap_entry = frappe.get_doc("Journal Entry", frappe.db.get_value("Asset", asset.name, "journal_entry_for_scrap"))
		frappe.db.savepoint("before_cancel_scrap_entry")
		self.assertRaisesRegex(frappe.ValidationError, "Please restore the Asset", scrap_entry.cancel)
		frappe.db.rollback(save_point="before_cancel_scrap_entry")

		asset.load_from_db()
		self.assertRaisesRegex(frappe.ValidationError, "cannot be cancelled, as it is already Scrapped", asset.cancel)

	def sell(self, asset, submit=True, qty=1, posting_date="2030-03-31"):
		si = make_sales_invoice(asset=asset.name, item_code="Macbook Pro", company="_Test Company")
		si.customer = "_Test Customer"
		si.set_posting_time = 1
		si.posting_date = si.due_date = posting_date
		si.items[0].rate = 50000
		si.items[0].qty = qty
		si.insert()
		if submit:
			si.submit()
		return si

	def test_sale_validations(self):
		asset = self.make_depreciating_asset()
		si = self.sell(asset, submit=False)
		self.assertRaisesRegex(frappe.ValidationError, "must be submitted", si.submit)

		asset.submit()
		# a row sells one asset
		self.assertRaisesRegex(frappe.ValidationError, "Qty must be 1", self.sell, asset, qty=2)

		si.reload()
		si.items[0].asset = None
		self.assertRaisesRegex(frappe.ValidationError, "You must select an Asset", si.save)

	def test_cancelled_sale(self):
		asset = self.make_depreciating_asset(submit=True)
		make_depreciation_entry(asset.name, "2030-03-31")
		si = self.sell(asset)
		self.assertEqual(
			frappe.db.get_value("Asset", asset.name, ["status", "disposal_date"]),
			("Sold", getdate("2030-03-31")),
		)

		si.cancel()
		self.assertEqual(frappe.db.get_value("Asset", asset.name, ["status", "disposal_date"]), ("Partially Depreciated", None))

	def test_sale_delivers_the_order_row(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
		from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice as make_invoice_from_order
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice as make_invoice_from_delivery

		def sell_from(source, make_invoice, posting_date):
			si = make_invoice(source.name)
			si.set_posting_time = 1
			si.posting_date = si.due_date = posting_date
			si.items[0].asset = asset.name
			si.submit()
			return si

		def get_delivery():
			so.load_from_db()
			return so.items[0].delivered_qty, so.delivery_status

		asset = self.make_depreciating_asset(submit=True)
		so = make_sales_order(item_code="Macbook Pro", qty=1, rate=50000, transaction_date="2030-03-01")
		self.assertEqual(get_delivery(), (0, "To Deliver"))

		si = sell_from(so, make_invoice_from_order, "2030-03-31")
		self.assertEqual(get_delivery(), (1, "Delivered"))
		self.assertEqual(frappe.db.get_value("Sales Invoice Item", si.items[0].name, "delivered_qty"), 1)

		si.cancel()
		self.assertEqual(get_delivery(), (0, "To Deliver"))

		# a credit note that reopens the order takes the delivery back
		si = sell_from(so, make_invoice_from_order, "2030-03-31")
		credit_note = make_sales_return(si.name)
		credit_note.set_posting_time = 1
		credit_note.posting_date = credit_note.due_date = "2030-04-30"
		credit_note.reopen_order = 1
		credit_note.submit()
		self.assertEqual(get_delivery(), (0, "To Deliver"))

		# delivered first, then sold from the Delivery Note: counted once
		dn = make_delivery_note(so.name)
		dn.set_posting_time = 1
		dn.posting_date = "2030-05-31"
		dn.submit()
		sell_from(dn, make_invoice_from_delivery, "2030-05-31")
		self.assertEqual(get_delivery(), (1, "Delivered"))

	def get_schedules(self, asset, finance_book_id=1):
		asset.load_from_db()
		self.assertEqual([d.idx for d in asset.schedules], list(range(1, len(asset.schedules) + 1)))
		return [
			(cstr(d.schedule_date), d.depreciation_amount, bool(d.journal_entry), d.is_disposal_depreciation)
			for d in asset.schedules if int(d.finance_book_id) == finance_book_id
		]

	def get_asset_gl(self, voucher_no):
		return dict(frappe.db.sql("""select account, sum(debit - credit) from `tabGL Entry`
			where voucher_no = %s and account in ('_Test Fixed Asset - _TC',
				'_Test Accumulated Depreciations - _TC', '_Test Gain/Loss on Asset Disposal - _TC')
			group by account""", voucher_no))

	def test_sale_depreciates_up_to_the_sale_date(self):
		asset = self.make_depreciating_asset(submit=True)
		si = self.sell(asset, posting_date="2030-03-15")

		# rows due by the sale are booked, and March is split at the sale date: 15 of its 31 days
		self.assertEqual(self.get_schedules(asset)[:4], [
			("2030-01-31", 10000, True, 0),
			("2030-02-28", 10000, True, 0),
			("2030-03-15", 4838.71, True, 1),
			("2030-03-31", 5161.29, False, 0),
		])
		self.assertEqual(asset.schedules[2].accumulated_depreciation_amount, 24838.71)
		self.assertEqual(asset.finance_books[0].value_after_depreciation, 95161.29)
		self.assertEqual(self.get_asset_gl(si.name), {
			"_Test Accumulated Depreciations - _TC": 24838.71,
			"_Test Fixed Asset - _TC": -120000,
			"_Test Gain/Loss on Asset Disposal - _TC": 45161.29,
		})

		# cancelling the sale undoes the split, not the rows that were due
		split_entry = asset.schedules[2].journal_entry
		si.cancel()
		schedules = self.get_schedules(asset)
		self.assertEqual(len(schedules), 12)
		self.assertEqual(schedules[:3], [
			("2030-01-31", 10000, True, 0),
			("2030-02-28", 10000, True, 0),
			("2030-03-31", 10000, False, 0),
		])
		self.assertEqual(frappe.db.get_value("Journal Entry", split_entry, "docstatus"), 2)
		self.assertEqual(asset.finance_books[0].value_after_depreciation, 100000)
		self.assertEqual(asset.status, "Partially Depreciated")

		# a sale can't be dated before depreciation that is booked
		self.assertRaisesRegex(frappe.ValidationError, "cannot be sold before its last depreciation entry dated",
			self.sell, asset, posting_date="2030-02-15")

	def return_sale(self, si, posting_date, rate=None):
		credit_note = make_sales_return(si.name)
		credit_note.set_posting_time = 1
		credit_note.posting_date = credit_note.due_date = posting_date
		if rate:
			credit_note.items[0].rate = rate
		credit_note.insert()
		credit_note.submit()
		return credit_note

	def test_sale_return(self):
		asset = self.make_depreciating_asset(submit=True)
		si = self.sell(asset, posting_date="2030-04-15")
		credit_note = self.return_sale(si, "2030-06-15")

		# the asset comes back at its value when sold, reversing the sale's entries
		self.assertEqual(credit_note.items[0].asset, asset.name)
		self.assertEqual(self.get_asset_gl(credit_note.name), {
			account: -amount for account, amount in self.get_asset_gl(si.name).items()
		})

		# rows due while it was sold are booked in one entry on its return
		schedules = self.get_schedules(asset)
		self.assertEqual(schedules[3:7], [
			("2030-04-15", 5000, True, 1),
			("2030-04-30", 5000, True, 0),
			("2030-05-31", 10000, True, 0),
			("2030-06-30", 10000, False, 0),
		])
		catch_up_entry = asset.schedules[4].journal_entry
		self.assertEqual(asset.schedules[5].journal_entry, catch_up_entry)
		self.assertEqual(
			frappe.db.get_value("Journal Entry", catch_up_entry, ["posting_date", "total_debit"]),
			(getdate("2030-06-15"), 15000),
		)
		self.assertEqual(asset.finance_books[0].value_after_depreciation, 70000)
		self.assertEqual(asset.status, "Partially Depreciated")
		self.assertFalse(asset.disposal_date)

		# cancelling the return waits for later depreciation and value adjustments to be cancelled
		make_depreciation_entry(asset.name, "2030-06-30")
		credit_note.reload()
		self.assertRaisesRegex(frappe.ValidationError, "has depreciation booked after this return", credit_note.cancel)
		credit_note.reload()
		frappe.get_doc("Journal Entry", self.get_schedule_entry(asset, "2030-06-30")).cancel()

		value_adjustment = frappe.get_doc({
			"doctype": "Asset Value Adjustment",
			"company": "_Test Company",
			"asset": asset.name,
			"date": "2030-06-20",
			"new_asset_value": 60000,
			"cost_center": "Main - _TC",
		}).insert()
		value_adjustment.submit()
		self.assertRaisesRegex(frappe.ValidationError, "has Asset Value Adjustment", credit_note.cancel)
		credit_note.reload()
		frappe.get_doc("Journal Entry", value_adjustment.journal_entry).cancel()
		value_adjustment.reload()
		value_adjustment.cancel()

		credit_note.cancel()
		self.assertEqual(frappe.db.get_value("Journal Entry", catch_up_entry, "docstatus"), 2)
		self.assertEqual(self.get_schedules(asset)[3:6], [
			("2030-04-15", 5000, True, 1),
			("2030-04-30", 5000, False, 0),
			("2030-05-31", 10000, False, 0),
		])
		self.assertEqual(asset.finance_books[0].value_after_depreciation, 85000)
		self.assertEqual(asset.status, "Sold")
		self.assertEqual(getdate(asset.disposal_date), getdate("2030-04-15"))

	def test_sale_return_after_another_sale(self):
		asset = self.make_depreciating_asset(submit=True)
		first_sale = self.sell(asset, posting_date="2030-04-15")
		first_return = self.return_sale(first_sale, "2030-06-15")
		second_sale = self.sell(asset, posting_date="2030-07-15")

		# a credit note for another asset's invoice
		other_sale = self.sell(self.make_depreciating_asset(submit=True), posting_date="2030-07-15")
		credit_note = make_sales_return(other_sale.name)
		credit_note.set_posting_time = 1
		credit_note.posting_date = credit_note.due_date = "2030-07-20"
		credit_note.items[0].asset = asset.name
		credit_note.insert()
		self.assertRaisesRegex(frappe.ValidationError, "was not sold by Sales Invoice", credit_note.submit)
		credit_note.reload()
		credit_note.update_stock = 1
		self.assertRaisesRegex(frappe.ValidationError, "'Update Stock' cannot be checked", credit_note.submit)
		credit_note.reload()
		credit_note.return_against = None
		self.assertRaisesRegex(frappe.ValidationError, "Return Against is required", credit_note.submit)

		first_return.reload()
		self.assertRaisesRegex(frappe.ValidationError, "is Sold since this return", first_return.cancel)

		# a partial refund leaves the rest as a gain: the asset is worth 55161.29 when it comes back for 30000
		second_return = self.return_sale(second_sale, "2030-07-20", rate=30000)
		self.assertEqual(self.get_asset_gl(second_return.name), {
			"_Test Accumulated Depreciations - _TC": -64838.71,
			"_Test Fixed Asset - _TC": 120000,
			"_Test Gain/Loss on Asset Disposal - _TC": -25161.29,
		})

		# cancelling the second sale undoes its split only
		second_return.cancel()
		second_sale.reload()
		second_sale.cancel()
		schedules = self.get_schedules(asset)
		self.assertEqual(schedules[3], ("2030-04-15", 5000, True, 1))
		self.assertEqual(schedules[7], ("2030-07-31", 10000, False, 0))
		self.assertEqual(asset.finance_books[0].value_after_depreciation, 60000)

		credit_note.reload()
		self.assertRaisesRegex(frappe.ValidationError, "cannot be returned, it is Partially Depreciated",
			credit_note.submit)

	def test_sale_return_with_two_finance_books(self):
		for name in ("_Test Asset Finance Book", "_Test Asset Tax Book"):
			if not frappe.db.exists("Finance Book", name):
				frappe.get_doc({"doctype": "Finance Book", "finance_book_name": name}).insert()

		asset = self.make_depreciating_asset(finance_book="_Test Asset Finance Book")
		asset.append("finance_books", {
			"finance_book": "_Test Asset Tax Book",
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 4,
			"frequency_of_depreciation": 3,
			"depreciation_start_date": "2030-03-31",
			"expected_value_after_useful_life": 0,
		})
		asset.save()
		asset.submit()

		si = self.sell(asset, submit=False, posting_date="2030-04-15")
		si.items[0].finance_book = "_Test Asset Finance Book"
		si.save()
		si.submit()
		frappe.db.set_value("Depreciation Schedule", {
			"parent": asset.name,
			"finance_book_id": 1,
			"schedule_date": "2030-05-31",
		}, "skip_depreciation_entry", 1)
		self.return_sale(si, "2030-07-15")
		asset.reload()

		# each book's due rows are booked in an entry of its own
		catch_up_entries = {
			d.finance_book: d.journal_entry for d in asset.schedules
			if d.schedule_date == getdate("2030-06-30")
		}
		self.assertEqual(len(set(catch_up_entries.values())), 2)
		for finance_book, journal_entry in catch_up_entries.items():
			self.assertEqual(
				frappe.db.get_value("Journal Entry", journal_entry, ["finance_book", "posting_date"]),
				(finance_book, getdate("2030-07-15")),
			)

		self.assertFalse(self.get_schedule_entry(asset, "2030-05-31"))
		self.assertEqual([d.value_after_depreciation for d in asset.finance_books], [70000, 60000])

	def get_schedule_entry(self, asset, schedule_date):
		return frappe.db.get_value("Depreciation Schedule", {"parent": asset.name, "schedule_date": schedule_date}, "journal_entry")

	def test_scrap_depreciates_up_to_the_scrap_date(self):
		for name in ("_Test Asset Finance Book", "_Test Asset Tax Book"):
			if not frappe.db.exists("Finance Book", name):
				frappe.get_doc({"doctype": "Finance Book", "finance_book_name": name}).insert()

		asset = self.make_depreciating_asset(finance_book="_Test Asset Finance Book")
		asset.append("finance_books", {
			"finance_book": "_Test Asset Tax Book",
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 4,
			"frequency_of_depreciation": 3,
			"depreciation_start_date": "2030-03-31",
			"expected_value_after_useful_life": 0,
		})
		asset.save()
		asset.submit()

		# the first period of each book is split from the use date
		with patch("erpnext.assets.doctype.asset.depreciation.today", return_value="2030-01-15"):
			scrap_asset(asset.name)

		self.assertEqual(self.get_schedules(asset)[:2], [
			("2030-01-15", 4666.67, True, 1),
			("2030-01-31", 5333.33, False, 0),
		])
		self.assertEqual(self.get_schedules(asset, finance_book_id=2)[:2], [
			("2030-01-15", 4719.1, True, 1),
			("2030-03-31", 25280.9, False, 0),
		])
		self.assertEqual(self.get_asset_gl(asset.journal_entry_for_scrap), {
			"_Test Accumulated Depreciations - _TC": 4666.67,
			"_Test Fixed Asset - _TC": -120000,
			"_Test Gain/Loss on Asset Disposal - _TC": 115333.33,
		})

		restore_asset(asset.name)
		self.assertEqual(self.get_schedules(asset)[0], ("2030-01-31", 10000, False, 0))
		self.assertEqual(self.get_schedules(asset, finance_book_id=2)[0], ("2030-03-31", 30000, False, 0))
		self.assertEqual(len(asset.schedules), 16)
		self.assertEqual([d.value_after_depreciation for d in asset.finance_books], [120000, 120000])
		self.assertEqual(asset.status, "Submitted")

		# the merged row is booked as usual
		make_depreciation_entry(asset.name, "2030-01-31")
		self.assertEqual(self.get_schedules(asset)[0], ("2030-01-31", 10000, True, 0))

		# a scrap can't be dated before depreciation that is booked
		with patch("erpnext.assets.doctype.asset.depreciation.today", return_value="2030-01-30"):
			self.assertRaisesRegex(frappe.ValidationError, "cannot be scrapped before its last depreciation entry dated",
				scrap_asset, asset.name)

	def test_scrap_needs_journal_entry_permission(self):
		from erpnext.tests.utils import get_user_with_roles

		asset = self.make_depreciating_asset(submit=True)
		# can edit assets, but not journal entries
		user = get_user_with_roles("test_asset_quality_manager@example.com", "Quality Manager")

		frappe.set_user(user)
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertRaisesRegex(frappe.PermissionError, "which you are not permitted to create", scrap_asset, asset.name)

		frappe.set_user("Administrator")
		scrap_asset(asset.name)
		frappe.set_user(user)
		self.assertRaisesRegex(frappe.PermissionError, "which you are not permitted to cancel", restore_asset, asset.name)

	def test_disposal_depreciation_without_journal_entry_permission(self):
		asset = self.make_depreciating_asset(submit=True)

		frappe.set_user(get_user_without_roles())
		self.addCleanup(frappe.set_user, "Administrator")
		depreciate_asset_on_disposal(asset, "2030-03-15")
		self.assertEqual(len([d for d in self.get_schedules(asset) if d[2]]), 3)

		reverse_depreciation_on_disposal(asset.name, "2030-03-15")
		self.assertEqual(len([d for d in self.get_schedules(asset) if d[2]]), 2)

	def test_no_depreciation_after_disposal(self):
		draft = self.make_depreciating_asset()
		self.assertRaisesRegex(frappe.ValidationError, "Depreciation cannot be booked", make_depreciation_entry, draft.name, "2030-03-31")

		sold = self.make_depreciating_asset(submit=True)
		self.sell(sold)
		self.assertRaisesRegex(frappe.ValidationError, "Depreciation cannot be booked", make_depreciation_entry, sold.name, "2030-06-30")

		scrapped = self.make_depreciating_asset(submit=True)
		scrap_asset(scrapped.name)
		self.assertRaisesRegex(frappe.ValidationError, "Depreciation cannot be booked", make_depreciation_entry, scrapped.name, "2030-06-30")

	def test_sold_asset_stays_sold(self):
		asset = self.make_depreciating_asset(submit=True)
		make_depreciation_entry(asset.name, "2030-03-31")
		asset.load_from_db()
		self.sell(asset)

		# cancelling an earlier depreciation entry refreshes the status
		frappe.get_doc("Journal Entry", asset.schedules[1].journal_entry).cancel()
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "status"), "Sold")

	def test_cancel_with_several_movements(self):
		from erpnext.assets.doctype.asset_movement.test_asset_movement import create_asset_movement, make_location

		make_location()
		asset = self.make_depreciating_asset(submit=True)
		create_asset_movement(
			purpose="Transfer",
			company=asset.company,
			assets=[{"asset": asset.name, "source_location": "Test Location", "target_location": "Pune"}],
		)
		asset.load_from_db()
		self.assertRaisesRegex(frappe.ValidationError, "multiple Asset Movement Entries", asset.cancel)

	def test_depreciation_accounts(self):
		asset = self.make_depreciating_asset()
		category = frappe.get_doc("Asset Category", "Computers")
		category.accounts[0].accumulated_depreciation_account = None
		category.accounts[0].depreciation_expense_account = None
		category.save()

		# the company's accounts fill in what the category leaves empty
		self.assertEqual(get_depreciation_accounts(asset), (
			"_Test Fixed Asset - _TC",
			"_Test Accumulated Depreciations - _TC",
			"_Test Depreciations - _TC",
		))

		asset.company = "_Test Company 1"
		self.assertRaisesRegex(frappe.ValidationError, "Please set Depreciation related Accounts", get_depreciation_accounts, asset)

	def test_make_journal_entry(self):
		asset = self.make_depreciating_asset(submit=True)
		je = make_journal_entry(asset.name)
		self.assertEqual(je.voucher_type, "Depreciation Entry")
		self.assertEqual(je.cost_center, "_Test Cost Center - _TC")
		self.assertEqual([(d.account, d.reference_name) for d in je.accounts], [
			("_Test Depreciations - _TC", asset.name),
			("_Test Accumulated Depreciations - _TC", asset.name),
		])

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, make_journal_entry, asset.name)

	def test_make_asset_movement(self):
		self.assertRaisesRegex(frappe.ValidationError, "Atleast one asset", make_asset_movement, [])

		asset = self.make_depreciating_asset(submit=True)
		movement = make_asset_movement([{"name": asset.name}], purpose="Transfer")
		self.assertEqual(movement["purpose"], "Transfer")
		self.assertEqual(movement["company"], "_Test Company")
		self.assertEqual([(d["asset"], d["source_location"]) for d in movement["assets"]], [(asset.name, "Test Location")])

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, make_asset_movement, [{"name": asset.name}])

	def test_depreciation_rate(self):
		asset = self.make_depreciating_asset()
		self.assertEqual(asset.get_depreciation_rate({
			"depreciation_method": "Double Declining Balance",
			"total_number_of_depreciations": 4,
		}), 50)
		# the rate that leaves 10% after 3 years
		self.assertEqual(asset.get_depreciation_rate({
			"depreciation_method": "Written Down Value",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 12,
			"expected_value_after_useful_life": 12000,
		}), 53.6)
		self.assertEqual(asset.get_depreciation_rate({
			"depreciation_method": "Written Down Value",
			"rate_of_depreciation": 40,
		}, on_validate=True), 40)

	def tearDown(self):
		frappe.set_user("Administrator")


def create_asset_data():
	if not frappe.db.exists("Asset Category", "Computers"):
		create_asset_category()

	if not frappe.db.exists("Item", "Macbook Pro"):
		create_fixed_asset_item()

	if not frappe.db.exists("Location", "Test Location"):
		frappe.get_doc({
			"doctype": "Location",
			"location_name": "Test Location",
		}).insert()


def create_asset(**args):
	args = frappe._dict(args)

	create_asset_data()

	asset = frappe.get_doc({
		"doctype": "Asset",
		"asset_name": args.asset_name or "Macbook Pro 1",
		"asset_category": "Computers",
		"item_code": args.item_code or "Macbook Pro",
		"company": args.company or "_Test Company",
		"purchase_date": "2015-01-01",
		"calculate_depreciation": 0,
		"gross_purchase_amount": 100000,
		"purchase_receipt_amount": 100000,
		"expected_value_after_useful_life": 10000,
		"warehouse": args.warehouse or "_Test Warehouse - _TC",
		"available_for_use_date": "2020-06-06",
		"location": "Test Location",
		"asset_owner": "Company",
		"is_existing_asset": args.is_existing_asset or 0,
	})

	try:
		asset.save()
	except frappe.DuplicateEntryError:
		pass

	if args.submit:
		asset.submit()

	return asset


def create_asset_category():
	asset_category = frappe.new_doc("Asset Category")
	asset_category.asset_category_name = "Computers"
	asset_category.total_number_of_depreciations = 3
	asset_category.frequency_of_depreciation = 3
	asset_category.enable_cwip_accounting = 1
	asset_category.append("accounts", {
		"company_name": "_Test Company",
		"fixed_asset_account": "_Test Fixed Asset - _TC",
		"accumulated_depreciation_account": "_Test Accumulated Depreciations - _TC",
		"depreciation_expense_account": "_Test Depreciations - _TC",
		"capital_work_in_progress_account": "CWIP Account - _TC",
	})
	asset_category.insert()


def create_fixed_asset_item():
	meta = frappe.get_meta("Asset")
	naming_series = meta.get_field("naming_series").options.splitlines()[0] or "ACC-ASS-.YYYY.-"
	try:
		frappe.get_doc({
			"doctype": "Item",
			"item_code": "Macbook Pro",
			"item_name": "Macbook Pro",
			"description": "Macbook Pro Retina Display",
			"asset_category": "Computers",
			"item_group": "All Item Groups",
			"stock_uom": "Nos",
			"is_stock_item": 0,
			"is_fixed_asset": 1,
			"auto_create_assets": 1,
			"asset_naming_series": naming_series,
		}).insert()
	except frappe.DuplicateEntryError:
		pass


def set_depreciation_settings_in_company():
	company = frappe.get_doc("Company", "_Test Company")
	company.accumulated_depreciation_account = "_Test Accumulated Depreciations - _TC"
	company.depreciation_expense_account = "_Test Depreciations - _TC"
	company.disposal_account = "_Test Gain/Loss on Asset Disposal - _TC"
	company.depreciation_cost_center = "_Test Cost Center - _TC"
	company.save()

	# Enable booking asset depreciation entry automatically
	frappe.db.set_single_value("Accounts Settings", "book_asset_depreciation_entry_automatically", 1)
