# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase, change_settings

from erpnext.accounts.doctype.account.test_account import get_inventory_account
from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
from erpnext.assets.doctype.asset.test_asset import create_asset_data, set_depreciation_settings_in_company
from erpnext.stock.doctype.landed_cost_voucher.landed_cost_voucher import get_landed_cost_voucher, get_party_details
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_invoice as make_invoice_from_receipt
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import (
	get_gl_entries,
	make_purchase_receipt,
	set_perpetual_inventory,
)
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import test_records as pr_test_records
from erpnext.tests.utils import get_user_without_roles, rollback_to_savepoint


class TestLandedCostVoucher(FrappeTestCase):
	def assertFailsAndRollsBack(self, method, message):
		# submit and cancel write the voucher's docstatus before the receipt is revalued
		frappe.db.savepoint("revaluation")
		try:
			self.assertRaisesRegex(frappe.ValidationError, message, method)
		finally:
			rollback_to_savepoint("revaluation")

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
		self.assertEqual(get_asset_costs(pr), [1100, 1100, 2200])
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
		self.assertEqual(get_asset_costs(pr), [1000, 1000, 2000])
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
		self.assertEqual(get_asset_costs(pr), [1000, 1000, 2400])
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


def get_asset_costs(pr):
	costs = []
	for row in pr.items:
		for asset in get_row_assets(row):
			gross_purchase_amount, purchase_receipt_amount = frappe.db.get_value("Asset", asset,
				["gross_purchase_amount", "purchase_receipt_amount"])
			assert gross_purchase_amount == purchase_receipt_amount
			costs.append(gross_purchase_amount)
	return costs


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
