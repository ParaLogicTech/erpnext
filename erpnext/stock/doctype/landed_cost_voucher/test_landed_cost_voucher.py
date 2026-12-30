# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, nowdate

from erpnext.accounts.doctype.account.test_account import get_inventory_account
from erpnext.accounts.doctype.accounting_period.test_accounting_period import create_accounting_period
from erpnext.accounts.doctype.gl_entry.gl_entry import ClosedAccountingPeriod
from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
from erpnext.assets.doctype.asset.test_asset import create_asset_data, set_depreciation_settings_in_company
from erpnext.controllers.stock_controller import repost_revalued_receipts
from erpnext.projects.doctype.project.test_project import make_project
from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.landed_cost_voucher.landed_cost_voucher import get_landed_cost_voucher, get_party_details
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_invoice as make_invoice_from_receipt
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import (
	get_gl_entries,
	make_purchase_receipt,
	set_perpetual_inventory,
)
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import test_records as pr_test_records
from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from erpnext.tests.utils import get_user_without_roles, rollback_to_savepoint


class TestLandedCostVoucher(FrappeTestCase):
	def assertFailsAndRollsBack(self, method, message):
		# submit and cancel write the voucher's docstatus before the receipt is revalued
		frappe.db.savepoint("revaluation")
		try:
			self.assertRaisesRegex(frappe.ValidationError, message, method)
		finally:
			rollback_to_savepoint("revaluation")

	def assertAssetCosts(self, pr, costs):
		# gross and purchase receipt amounts of the receipt's assets, row by row
		amounts = [
			frappe.db.get_value("Asset", asset, ["gross_purchase_amount", "purchase_receipt_amount"])
			for row in pr.items for asset in get_row_assets(row)
		]
		self.assertEqual(amounts, [(cost, cost) for cost in costs])

	@change_settings("Buying Settings", {"allow_multiple_items": 1})
	def test_landed_cost_voucher(self):
		pr = make_purchase_receipt(company="_Test Company with perpetual inventory", warehouse="Stores - TCP1", supplier_warehouse="Work in Progress - TCP1", get_multiple_items=True, get_taxes_and_charges=True)

		last_sle = frappe.db.get_value("Stock Ledger Entry", {
				"voucher_type": pr.doctype,
				"voucher_no": pr.name,
				"item_code": "_Test Item",
				"warehouse": "Stores - TCP1",
			},
			fieldname=["qty_after_transaction", "stock_value"], as_dict=1)

		submit_landed_cost_voucher("Purchase Receipt", pr.name)

		pr_lc_value = frappe.db.get_value("Purchase Receipt Item", {"parent": pr.name}, "landed_cost_voucher_amount")
		self.assertEqual(pr_lc_value, 25.0)

		last_sle_after_landed_cost = frappe.db.get_value("Stock Ledger Entry", {
				"voucher_type": pr.doctype,
				"voucher_no": pr.name,
				"item_code": "_Test Item",
				"warehouse": "Stores - TCP1",
			},
			fieldname=["qty_after_transaction", "stock_value"], as_dict=1)

		self.assertEqual(last_sle.qty_after_transaction, last_sle_after_landed_cost.qty_after_transaction)

		self.assertEqual(last_sle_after_landed_cost.stock_value - last_sle.stock_value, 25.0)

		gl_entries = get_gl_entries("Purchase Receipt", pr.name)

		self.assertTrue(gl_entries)

		stock_in_hand_account = get_inventory_account(pr.company, pr.get("items")[0].warehouse)
		fixed_asset_account = get_inventory_account(pr.company, pr.get("items")[1].warehouse)

		if stock_in_hand_account == fixed_asset_account:
			expected_values = {
				stock_in_hand_account: [800.0, 0.0],
				"Stock Received But Not Billed - TCP1": [0.0, 750.0],
				"Expenses Included In Valuation - TCP1": [0.0, 50.0],
			}
		else:
			expected_values = {
				stock_in_hand_account: [400.0, 0.0],
				fixed_asset_account: [400.0, 0.0],
				"Stock Received But Not Billed - TCP1": [0.0, 750.0],
				"Expenses Included In Valuation - TCP1": [0.0, 50.0],
			}

		for gle in gl_entries:
			self.assertEqual(expected_values[gle.account][0], gle.debit)
			self.assertEqual(expected_values[gle.account][1], gle.credit)

	def test_landed_cost_voucher_against_purchase_invoice(self):

		pi = make_purchase_invoice(update_stock=1, posting_date=frappe.utils.nowdate(),
			posting_time=frappe.utils.nowtime(), cash_bank_account="Cash - TCP1",
			company="_Test Company with perpetual inventory", supplier_warehouse="Work In Progress - TCP1",
			warehouse="Stores - TCP1", cost_center="Main - TCP1",
			expense_account="_Test Account Cost for Goods Sold - TCP1")

		last_sle = frappe.db.get_value("Stock Ledger Entry", {
				"voucher_type": pi.doctype,
				"voucher_no": pi.name,
				"item_code": "_Test Item",
				"warehouse": "Stores - TCP1",
			},
			fieldname=["qty_after_transaction", "stock_value"], as_dict=1)

		submit_landed_cost_voucher("Purchase Invoice", pi.name)

		pi_lc_value = frappe.db.get_value("Purchase Invoice Item", {"parent": pi.name},
			"landed_cost_voucher_amount")

		self.assertEqual(pi_lc_value, 50.0)

		last_sle_after_landed_cost = frappe.db.get_value("Stock Ledger Entry", {
				"voucher_type": pi.doctype,
				"voucher_no": pi.name,
				"item_code": "_Test Item",
				"warehouse": "Stores - TCP1",
			},
			fieldname=["qty_after_transaction", "stock_value"], as_dict=1)

		self.assertEqual(last_sle.qty_after_transaction, last_sle_after_landed_cost.qty_after_transaction)

		self.assertEqual(last_sle_after_landed_cost.stock_value - last_sle.stock_value, 50.0)

		gl_entries = get_gl_entries("Purchase Invoice", pi.name)

		self.assertTrue(gl_entries)
		stock_in_hand_account = get_inventory_account(pi.company, pi.get("items")[0].warehouse)

		expected_values = {
			stock_in_hand_account: [300.0, 0.0],
			"Creditors - TCP1": [0.0, 250.0],
			"Expenses Included In Valuation - TCP1": [0.0, 50.0],
		}

		for gle in gl_entries:
			self.assertEqual(expected_values[gle.account][0], gle.debit)
			self.assertEqual(expected_values[gle.account][1], gle.credit)

	def test_landed_cost_voucher_for_serialized_item(self):
		serial_nos = [frappe.generate_hash(length=10).upper() for _i in range(5)]
		pr = make_purchase_receipt(company="_Test Company with perpetual inventory", warehouse="Stores - TCP1",
		supplier_warehouse="Work in Progress - TCP1", get_multiple_items=True,
		get_taxes_and_charges=True, do_not_submit=True)

		pr.items[0].item_code = "_Test Serialized Item"
		pr.items[0].serial_no = "\n".join(serial_nos)
		pr.submit()

		serial_no_rate = frappe.db.get_value("Serial No", serial_nos[0], "purchase_rate")

		submit_landed_cost_voucher("Purchase Receipt", pr.name)

		serial_no = frappe.db.get_value("Serial No", serial_nos[0],
			["warehouse", "purchase_rate"], as_dict=1)

		self.assertEqual(serial_no.purchase_rate - serial_no_rate, 5.0)
		self.assertEqual(serial_no.warehouse, "Stores - TCP1")

	def test_landed_cost_voucher_for_odd_numbers(self):

		pr = make_purchase_receipt(company="_Test Company with perpetual inventory", warehouse="Stores - TCP1", supplier_warehouse="Work in Progress - TCP1", do_not_save=True)
		pr.items[0].cost_center = "Main - TCP1"
		for _x in range(2):
			pr.append("items", {
				"item_code": "_Test Item",
				"warehouse": "Stores - TCP1",
				"cost_center": "Main - TCP1",
				"qty": 5,
				"rate": 50,
			})
		pr.submit()

		lcv = submit_landed_cost_voucher("Purchase Receipt", pr.name, 123.22)

		self.assertEqual(lcv.items[0].applicable_charges, 41.07)
		self.assertEqual(lcv.items[2].applicable_charges, 41.08)

	def test_multiple_landed_cost_voucher_against_pr(self):
		pr = make_purchase_receipt(company="_Test Company with perpetual inventory", warehouse="Stores - TCP1",
			supplier_warehouse="Stores - TCP1", do_not_save=True)

		pr.append("items", {
			"item_code": "_Test Item",
			"warehouse": "Stores - TCP1",
			"cost_center": "Main - TCP1",
			"qty": 5,
			"rate": 100,
		})

		pr.submit()

		lcv1 = make_landed_cost_voucher(receipt_document_type="Purchase Receipt",
			receipt_document=pr.name, charges=100, do_not_save=True)

		lcv1.set("items", [
			lcv1.get("items")[0],
		])
		lcv1.insert()
		lcv1.submit()

		lcv2 = make_landed_cost_voucher(receipt_document_type="Purchase Receipt",
			receipt_document=pr.name, charges=100, do_not_save=True)

		lcv2.set("items", [
			lcv2.get("items")[1],
		])
		lcv2.insert()
		lcv2.submit()

		pr.load_from_db()

		self.assertEqual(pr.items[0].landed_cost_voucher_amount, 100)
		self.assertEqual(pr.items[1].landed_cost_voucher_amount, 100)

	def test_party_details_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_party_details, "Supplier", "_Test Supplier", "_Test Company")

	@change_settings("Buying Settings", {"allow_multiple_items": 1})
	def test_landed_cost_on_asset_rows(self):
		pr = make_asset_receipt()
		lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name, charges=400,
			account_head="Expenses Included In Valuation - _TC")

		# shared by amount: 200 to each row, so 100 to each asset of the first row
		self.assertAssetCosts(pr, [1100, 1100, 2200])
		self.assertEqual(get_gl_balances(pr.name), {
			"Asset Received But Not Billed - _TC": -4000,
			"CWIP Account - _TC": 4400,
			"Expenses Included In Valuation - _TC": -400,
		})
		# the receipt clears what the voucher debited
		self.assertEqual(get_gl_balances(lcv.name)["Expenses Included In Valuation - _TC"], 400)

		# an asset submitted later takes the landed cost to the fixed asset account
		asset = submit_asset(get_row_assets(pr.items[1])[0])
		self.assertEqual(get_gl_balances(asset.name), {"_Test Fixed Asset - _TC": 2200, "CWIP Account - _TC": -2200})

		# the voucher can't be cancelled while the asset holds its landed cost
		self.assertFailsAndRollsBack(lcv.cancel, f"Row #2 of Purchase Receipt {pr.name}: .* Assets {asset.name} are submitted")
		lcv.reload()
		asset.cancel()
		amended_asset = frappe.copy_doc(asset)
		amended_asset.docstatus = 0
		amended_asset.amended_from = asset.name
		amended_asset.insert()

		lcv.cancel()
		self.assertAssetCosts(pr, [1000, 1000, 2000])
		self.assertEqual(get_gl_balances(pr.name)["CWIP Account - _TC"], 4000)

	def test_landed_cost_on_assets_without_cwip(self):
		self.addCleanup(frappe.db.set_value, "Asset Category", "Computers", "enable_cwip_accounting", 1)
		pr = make_asset_receipt(enable_cwip_accounting=0)
		make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name, charges=400,
			account_head="Expenses Included In Valuation - _TC")
		self.assertEqual(get_gl_balances(pr.name), {
			"_Test Fixed Asset - _TC": 400,
			"Expenses Included In Valuation - _TC": -400,
		})

		# the invoice books the fixed asset account, so the asset books nothing more
		make_invoice_from_receipt(pr.name).submit()
		asset = submit_asset(get_row_assets(pr.items[0])[0])
		self.assertEqual(asset.gross_purchase_amount, 1100)
		self.assertFalse(get_gl_balances(asset.name))

	def test_landed_cost_with_submitted_asset(self):
		pr = make_asset_receipt()
		asset = submit_asset(get_row_assets(pr.items[0])[0])

		lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name, charges=400,
			account_head="Expenses Included In Valuation - _TC", do_not_submit=True)
		self.assertFailsAndRollsBack(lcv.submit, f"Row #1 of Purchase Receipt {pr.name}: .* Assets {asset.name} are submitted")

		# the voucher can still cover the other rows
		lcv.reload()
		lcv.remove(lcv.items[0])
		lcv.save()
		lcv.submit()
		self.assertAssetCosts(pr, [1000, 1000, 2400])
		self.assertEqual(frappe.db.get_value("Asset", asset.name, "gross_purchase_amount"), 1000)

	def test_landed_cost_on_assets_of_invoice(self):
		set_depreciation_settings_in_company()
		create_asset_data()
		pi = make_purchase_invoice(item_code="Macbook Pro", qty=2, rate=1000, update_stock=1, do_not_save=True)
		pi.items[0].asset_location = "Test Location"
		pi.submit()

		make_landed_cost_voucher(receipt_document_type="Purchase Invoice", receipt_document=pi.name, charges=400,
			account_head="Expenses Included In Valuation - _TC")
		self.assertEqual(get_gl_balances(pi.name), {
			"CWIP Account - _TC": 2400,
			"Creditors - _TC": -2000,
			"Expenses Included In Valuation - _TC": -400,
		})
		self.assertEqual(frappe.get_all("Asset", {"purchase_invoice": pi.name}, pluck="gross_purchase_amount"), [1200, 1200])

	def make_receipts_and_delivery(self, item_code):
		"""Receives 10 at 100 on each of two days, then delivers 5"""
		set_perpetual_inventory(1, "_Test Company")
		make_item(item_code, {"is_stock_item": 1, "valuation_method": "Moving Average"})
		receipts = [
			make_purchase_receipt(item_code=item_code, qty=10, rate=100, posting_date=add_days(nowdate(), -days))
			for days in (4, 3)
		]
		delivery = create_delivery_note(item_code=item_code, qty=5, posting_date=add_days(nowdate(), -2))
		return receipts, delivery

	def make_voucher_for_receipts(self, receipts, charges):
		lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=receipts[0].name,
			charges=charges, account_head="Expenses Included In Valuation - _TC", do_not_save=True)
		other_lcv = get_landed_cost_voucher("Purchase Receipt", receipts[1].name)
		for fieldname in ("purchase_receipts", "items"):
			row = other_lcv.get(fieldname)[0].as_dict()
			row.update({"name": None, "idx": None})
			lcv.append(fieldname, row)
		lcv.insert()
		return lcv

	def test_landed_cost_on_receipts_at_the_same_time(self):
		item_code = "_Test Landed Cost Same Time Item"
		make_item(item_code, {"is_stock_item": 1, "valuation_method": "Moving Average"})
		receipts = [
			make_purchase_receipt(item_code=item_code, qty=10, rate=100, posting_date=add_days(nowdate(), -2),
				posting_time="10:00:00")
			for _i in range(2)
		]
		delivery = create_delivery_note(item_code=item_code, qty=5, posting_date=add_days(nowdate(), -1))
		# its row can't be found, so it moves after the other receipt
		frappe.db.set_value("Stock Ledger Entry", {"voucher_no": receipts[0].name}, "voucher_detail_no", None)

		for receipt, stock_value in zip(receipts, (1575, 1650), strict=True):
			make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=receipt.name, charges=100,
				account_head="Expenses Included In Valuation - _TC")
			sle = frappe.db.get_value("Stock Ledger Entry", {"voucher_no": delivery.name},
				["qty_after_transaction", "stock_value"], as_dict=1)
			self.assertEqual((sle.qty_after_transaction, sle.stock_value), (15, stock_value))
			self.assertEqual(frappe.db.get_value("Bin", {"item_code": item_code}, "actual_qty"), 15)

	def test_landed_cost_on_receipt_delivered_at_the_same_time(self):
		posting = {"posting_date": add_days(nowdate(), -2), "posting_time": "10:00:00"}
		for item_code, properties in {
			"_Test Landed Cost Delivered Item": {"valuation_method": "Moving Average"},
			"_Test Landed Cost Delivered FIFO Item": {"valuation_method": "FIFO"},
			"_Test Landed Cost Delivered Serial Item": {"has_serial_no": 1, "serial_no_series": "_TLCD.#####"},
		}.items():
			with self.subTest(item_code=item_code):
				make_item(item_code, {"is_stock_item": 1, **properties})
				receipt = make_purchase_receipt(item_code=item_code, qty=10, rate=100, **posting)
				serial_nos = get_serial_nos(receipt.items[0].serial_no)[:4]
				delivery = create_delivery_note(item_code=item_code, qty=4, serial_no="\n".join(serial_nos), **posting)

				lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=receipt.name,
					charges=100, account_head="Expenses Included In Valuation - _TC")
				self.assertEqual(get_gl_balances(delivery.name)["Cost of Goods Sold - _TC"], 440)
				self.assertNotIn("Stock Adjustment - _TC", get_gl_balances(receipt.name))
				self.assertEqual(frappe.db.get_value("Bin", {"item_code": item_code}, ["actual_qty", "stock_value"]), (6, 660))

				lcv.cancel()
				self.assertEqual(get_gl_balances(delivery.name)["Cost of Goods Sold - _TC"], 400)

	@change_settings("Buying Settings", {"maintain_same_rate": 0})
	def test_receipt_changed_by_another_user(self):
		receipt = make_purchase_receipt()
		lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=receipt.name, charges=100,
			account_head="Expenses Included In Valuation - _TC", do_not_submit=True)
		pinv = make_invoice_from_receipt(receipt.name)
		pinv.items[0].rate += 10
		pinv.insert()

		get_values = frappe.db.get_values

		def get_values_with_other_change(doctype, *args, **kwargs):
			rows = get_values(doctype, *args, **kwargs)
			if doctype == "Purchase Receipt Item" and kwargs.get("for_update"):
				rows[0].landed_cost_voucher_amount += 50
			return rows

		for doc in (lcv, pinv):
			for method in (doc.submit, doc.cancel):
				with self.subTest(doctype=doc.doctype, method=method.__name__):
					frappe.db.savepoint("other_change")
					with patch.object(frappe.db, "get_values", get_values_with_other_change):
						self.assertRaises(frappe.TimestampMismatchError, method)
					rollback_to_savepoint("other_change")
					doc.reload()
					method()

	def test_landed_cost_on_several_receipts(self):
		receipts, delivery = self.make_receipts_and_delivery("_Test Landed Cost Item")
		vouchers = [*receipts, delivery]
		balances = [get_gl_balances(d.name) for d in vouchers]
		stock_account = get_inventory_account(delivery.company, delivery.items[0].warehouse)
		self.assertEqual([d[stock_account] for d in balances], [1000, 1000, -500])

		# 100 to each receipt, and 5 of the 20 are delivered
		lcv = self.make_voucher_for_receipts(receipts, 200)
		lcv.submit()
		for receipt in receipts:
			self.assertEqual(get_gl_balances(receipt.name), {
				stock_account: 1100,
				"Stock Received But Not Billed - _TC": -1000,
				"Expenses Included In Valuation - _TC": -100,
			})
		self.assertEqual(get_gl_balances(delivery.name), {stock_account: -550, "Cost of Goods Sold - _TC": 550})

		lcv.cancel()
		self.assertEqual([get_gl_balances(d.name) for d in vouchers], balances)

	def test_landed_cost_in_closed_period(self):
		receipts, delivery = self.make_receipts_and_delivery("_Test Landed Cost Item in Closed Period")
		lcv = self.make_voucher_for_receipts(receipts, 200)

		self.close_period(receipts[0].posting_date, "Purchase Receipt", "Delivery Note")
		balances = [get_gl_balances(d.name) for d in receipts]
		frappe.db.savepoint("closed_period")
		with self.assertRaises(ClosedAccountingPeriod) as error:
			lcv.submit()
		rollback_to_savepoint("closed_period")

		# the receipts are listed with the vouchers after them
		for doc in [*receipts, delivery]:
			self.assertIn(doc.name, str(error.exception))
		self.assertEqual([get_gl_balances(d.name) for d in receipts], balances)

	def test_unchanged_receipt_with_round_off_in_closed_period(self):
		set_perpetual_inventory(1, "_Test Company")
		pr = make_purchase_receipt(qty=10, rate=100, posting_date=add_days(nowdate(), -2), do_not_save=True)
		row = pr.items[0].as_dict()
		row.update({"name": None, "idx": None})
		pr.append("items", row)
		pr.append("items", row)
		for i, item in enumerate(pr.items):
			item.project = make_project({
				"project_name": f"_Test Landed Cost Round Off {i}",
				"service_template_name": "Test Service Template",
				"start_date": "2020-01-01",
			}).name
		pr.submit()

		# 33.33 for each project
		lcv = make_landed_cost_voucher(receipt_document_type=pr.doctype, receipt_document=pr.name, charges=100,
			account_head="Expenses Included In Valuation - _TC")
		balances = get_gl_balances(pr.name)
		self.assertIn(frappe.get_cached_value("Company", pr.company, "round_off_account"), balances)

		self.close_period(pr.posting_date, "Purchase Receipt")
		for transaction in (None, lcv):
			repost_revalued_receipts([frappe.get_doc(pr.doctype, pr.name)], transaction)
			self.assertEqual(get_gl_balances(pr.name), balances)

	def close_period(self, start_date, *document_types):
		period = create_accounting_period(period_name="_Test Landed Cost Period", start_date=start_date, end_date=nowdate())
		period.closed_documents = []
		for document_type in document_types:
			period.append("closed_documents", {"document_type": document_type, "closed": 1})
		period.insert()
		self.addCleanup(frappe.local.cache.pop, "get_closed_accounting_period", None)
		self.addCleanup(period.delete)
		frappe.local.cache.pop("get_closed_accounting_period", None)

	def test_landed_cost_without_perpetual_inventory(self):
		self.addCleanup(set_perpetual_inventory, 1, "_Test Company")
		set_perpetual_inventory(0, "_Test Company")

		# a receipt only posts its assets, and an invoice its expense
		pr = make_asset_receipt()
		pi = make_purchase_invoice(qty=5, rate=100, update_stock=1)
		make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name, charges=400,
			account_head="Expenses Included In Valuation - _TC")
		self.assertEqual(get_gl_balances(pr.name), {
			"Asset Received But Not Billed - _TC": -4000,
			"CWIP Account - _TC": 4400,
			"Expenses Included In Valuation - _TC": -400,
		})

		make_landed_cost_voucher(receipt_document_type="Purchase Invoice", receipt_document=pi.name, charges=50,
			account_head="Expenses Included In Valuation - _TC")
		self.assertEqual(get_gl_balances(pi.name), {
			"_Test Account Cost for Goods Sold - _TC": 550,
			"Creditors - _TC": -500,
			"Expenses Included In Valuation - _TC": -50,
		})
		self.assertEqual(frappe.db.get_value("Stock Ledger Entry", {"voucher_no": pi.name}, "stock_value_difference"), 550)

	def test_landed_cost_of_a_frozen_receipt_without_perpetual_inventory(self):
		self.addCleanup(set_perpetual_inventory, 1, "_Test Company")
		self.addCleanup(frappe.db.set_value, "Company", "_Test Company", "accounts_frozen_till_date", None)
		set_perpetual_inventory(0, "_Test Company")
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", None)

		frozen_date = add_days(nowdate(), -5)
		pr = make_purchase_receipt(posting_date=frozen_date)
		lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name, charges=50,
			account_head="Expenses Included In Valuation - _TC", do_not_submit=True)

		frappe.db.set_value("Company", "_Test Company", "accounts_frozen_till_date", frozen_date)
		self.assertFailsAndRollsBack(lcv.submit, "are frozen up to")

		frappe.db.set_value("Company", "_Test Company", "accounts_frozen_till_date", add_days(frozen_date, -1))
		frappe.get_doc("Landed Cost Voucher", lcv.name).submit()

	def make_receipt(self, **args):
		return make_purchase_receipt(company="_Test Company with perpetual inventory", warehouse="Stores - TCP1",
			supplier_warehouse="Work in Progress - TCP1", **args)

	def test_receipt_document_checks(self):
		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_return

		pr = self.make_receipt()
		draft = self.make_receipt(do_not_submit=True)
		other_company = make_purchase_receipt()
		returned = make_purchase_return(pr.name)
		returned.items[0].qty = returned.items[0].received_qty = -1
		returned.submit()
		billing_only = make_invoice_from_receipt(pr.name)
		billing_only.submit()

		for doctype, name, message in (
			("Purchase Receipt", pr.name, "Duplicate Receipt Document"),
			("Purchase Receipt", draft.name, "must be submitted"),
			("Purchase Receipt", returned.name, "must not be a return"),
			("Purchase Invoice", billing_only.name, "does not update stock"),
			("Purchase Receipt", other_company.name, "does not belong to Company"),
		):
			lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name,
				charges=50, do_not_save=True)
			lcv.append("purchase_receipts", {"receipt_document_type": doctype, "receipt_document": name})
			self.assertRaisesRegex(frappe.ValidationError, message, lcv.insert)

		# items come from the receipts in the table, through Get Items
		lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name,
			charges=50, do_not_save=True)
		lcv.items[0].purchase_receipt = draft.name
		self.assertRaisesRegex(frappe.ValidationError, "does not exist in above", lcv.insert)
		lcv.items[0].purchase_receipt_item = None
		self.assertRaisesRegex(frappe.ValidationError, "Get Items from Purchase Receipts", lcv.insert)

	@change_settings("Buying Settings", {"allow_multiple_items": 1})
	def test_get_items_by_item_group_and_brand(self):
		pr = self.make_receipt(get_multiple_items=True)
		frappe.db.set_value("Item", "_Test Item", "brand", "_Test Brand")
		lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name,
			charges=50, do_not_save=True)

		def get_items(**filters):
			lcv.update({"item_group": None, "brand": None, **filters})
			lcv.get_items_from_purchase_receipts()
			return sorted(d.item_code for d in lcv.items)

		self.assertEqual(get_items(), sorted(d.item_code for d in pr.items))
		# a group includes its descendants
		self.assertEqual(get_items(item_group="All Item Groups"), sorted(d.item_code for d in pr.items))
		self.assertEqual(get_items(item_group="_Test Item Group Desktops"), ["_Test Item Home Desktop 100"])
		self.assertEqual(get_items(brand="_Test Brand"), ["_Test Item"])

	def test_receipts_of_a_letter_of_credit(self):
		letter_of_credit = frappe.get_doc({
			"doctype": "Letter of Credit",
			"letter_of_credit_number": "_Test LCV Letter of Credit",
		}).insert().name
		pr = self.make_receipt(do_not_save=True)
		pr.letter_of_credit = letter_of_credit
		pr.submit()
		self.make_receipt(do_not_save=True).update({"letter_of_credit": letter_of_credit}).insert()  # draft
		self.make_receipt()  # another letter of credit's

		lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name,
			charges=50, do_not_save=True)
		self.assertRaisesRegex(frappe.ValidationError, "select Letter of Credit first",
			lcv.get_purchase_receipts_from_letter_of_credit)

		lcv.update({"party_type": "Letter of Credit", "party": letter_of_credit, "is_payable": 0})
		lcv.get_purchase_receipts_from_letter_of_credit()
		self.assertEqual([(d.receipt_document, d.supplier, d.grand_total) for d in lcv.purchase_receipts],
			[(pr.name, pr.supplier, pr.grand_total)])

		lcv.get_items_from_purchase_receipts()
		lcv.submit()
		self.assertEqual(frappe.db.get_value("Purchase Receipt Item", pr.items[0].name, "landed_cost_voucher_amount"), 50)

	def test_payable_checks(self):
		pr = self.make_receipt()

		def check(message, **values):
			lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name,
				charges=50, do_not_save=True)
			lcv.update(values)
			self.assertRaisesRegex(frappe.ValidationError, message, lcv.insert)

		check("Party Type must be either", party_type="Customer", party="_Test Customer")
		check("Party is mandatory", party=None)
		check("must be a Payable account", credit_to="Debtors - TCP1")
		check("must be a Balance Sheet account", credit_to="Expenses Included In Valuation - TCP1")
		check("does not belong to Company", credit_to="_Test Payable - _TC")

	def test_manual_distribution(self):
		pr = self.make_receipt()
		lcv = make_landed_cost_voucher(receipt_document_type="Purchase Receipt", receipt_document=pr.name,
			charges=50, do_not_save=True)
		lcv.taxes[0].distribution_criteria = "Manual"
		lcv.items[0].manual_distribution = json.dumps({lcv.taxes[0].account_head: 30})
		lcv.insert()
		self.assertRaisesRegex(frappe.ValidationError, "does not match the total in the manual distribution",
			lcv.submit)

		lcv.reload()
		lcv.items[0].manual_distribution = json.dumps({lcv.taxes[0].account_head: 50})
		lcv.submit()
		self.assertEqual(frappe.db.get_value("Purchase Receipt Item", pr.items[0].name, "landed_cost_voucher_amount"), 50)


def make_asset_receipt(enable_cwip_accounting=1):
	"""Receipt of the same asset item on two rows: 2 at 1000 and 1 at 2000, with an asset made per unit"""
	set_depreciation_settings_in_company()
	create_asset_data()
	frappe.db.set_value("Asset Category", "Computers", "enable_cwip_accounting", enable_cwip_accounting)

	pr = make_purchase_receipt(item_code="Macbook Pro", qty=2, rate=1000, location="Test Location", do_not_save=True)
	row = pr.items[0].as_dict()
	row.update({"name": None, "idx": None, "qty": 1, "rate": 2000})
	pr.append("items", row)
	pr.submit()
	return pr


def submit_asset(name):
	asset = frappe.get_doc("Asset", name)
	asset.available_for_use_date = asset.purchase_date
	asset.calculate_depreciation = 0
	asset.submit()
	return asset


def get_row_assets(row):
	return frappe.get_all("Asset", {"purchase_receipt": row.parent, "item_detail": row.name, "docstatus": ("<", 2)},
		pluck="name", order_by="name")


def get_gl_balances(voucher_no):
	return dict(frappe.db.sql("""
		select account, sum(debit - credit)
		from `tabGL Entry`
		where voucher_no = %s
		group by account
		having sum(debit - credit) != 0
	""", voucher_no))


def make_landed_cost_voucher(**args):
	"""Landed Cost Voucher payable to the receipt's supplier, with items from the receipt, as Make Landed Cost Voucher
	does. Charges are distributed by amount when the voucher is saved."""
	args = frappe._dict(args)
	ref_doc = frappe.get_doc(args.receipt_document_type, args.receipt_document)

	lcv = get_landed_cost_voucher(args.receipt_document_type, args.receipt_document)
	lcv.party_type = "Supplier"
	lcv.party = ref_doc.supplier
	lcv.append("taxes", {
		"remarks": "Shipping Charges",
		"account_head": args.account_head or "Expenses Included In Valuation - TCP1",
		"distribution_criteria": "Amount",
		"amount": args.charges,
	})

	if not args.do_not_save:
		lcv.insert()
		if not args.do_not_submit:
			lcv.submit()

	return lcv


def submit_landed_cost_voucher(receipt_document_type, receipt_document, charges=50):
	return make_landed_cost_voucher(receipt_document_type=receipt_document_type, receipt_document=receipt_document,
		charges=charges)


test_records = frappe.get_test_records("Landed Cost Voucher")
