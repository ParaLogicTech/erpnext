# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_time, getdate, nowdate

from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import make_deposit_voucher, make_head_cashier_voucher
from erpnext.accounts.doctype.pos_profile.test_pos_profile import make_pos_profile
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.stock.doctype.item.test_item import make_item

POS_PROFILE = "_Test POS Closing Profile"


class TestPOSClosingEntry(IntegrationTestCase):
	def test_pos_closing_entry(self):
		# a failed run would leave its invoices, which the next run counts
		frappe.db.savepoint("pos_closing_entry_test")
		self.addCleanup(frappe.db.rollback, save_point="pos_closing_entry_test")
		self.addCleanup(frappe.set_user, frappe.session.user)

		# POS invoices take the price list rate over the given one, so the item has no price
		item_code = make_item("_Test POS Closing Item", {"is_stock_item": 0}).name

		old_user = frappe.session.user
		user = "test@example.com"
		test_user = frappe.get_doc("User", user)

		roles = ("Accounts Manager", "Accounts User", "Sales Manager")
		test_user.add_roles(*roles)
		frappe.set_user(user)

		pos_profile = make_pos_profile()
		pos_profile.append("applicable_for_users", {
			"default": 1,
			"user": user,
		})

		pos_profile.save()

		si1 = create_sales_invoice(is_pos=1, item_code=item_code, rate=3500, do_not_save=1)
		si1.append("payments", {
			"mode_of_payment": "Cash", "account": "Cash - _TC", "amount": 3500,
		})
		si1.insert()
		si1.submit()

		si2 = create_sales_invoice(is_pos=1, item_code=item_code, rate=3200, do_not_save=1)
		si2.append("payments", {
			"mode_of_payment": "Cash", "account": "Cash - _TC", "amount": 3200,
		})
		si2.insert()
		si2.submit()

		pcv_doc = create_pos_closing_entry(user=user,
			pos_profile=pos_profile.name, collected_amount=6700)

		pcv_doc.set_closing_voucher_details()

		self.assertEqual(pcv_doc.total_invoices, 2)
		self.assertEqual(pcv_doc.net_total, 6700)

		payment = pcv_doc.payment_reconciliation[0]
		self.assertEqual(payment.mode_of_payment, "Cash")

		si1.load_from_db()
		si1.cancel()

		si2.load_from_db()
		si2.cancel()

		test_user.load_from_db()
		test_user.remove_roles(*roles)

		frappe.set_user(old_user)
		frappe.db.sql("delete from `tabPOS Profile`")


def create_pos_closing_entry(**args):
	args = frappe._dict(args)

	doc = frappe.get_doc({
		"doctype": "POS Closing Entry",
		"period_start_date": args.period_start_date or nowdate(),
		"period_end_date": args.period_end_date or nowdate(),
		"posting_date": args.posting_date or nowdate(),
		"company": args.company or "_Test Company",
		"pos_profile": args.pos_profile,
		"user": args.user or "Administrator",
	})

	doc.set_closing_voucher_details()
	if doc.get("payment_reconciliation"):
		doc.payment_reconciliation[0].closing_amount = (args.collected_amount or
			doc.payment_reconciliation[0].expected_amount)

	doc.save()
	return doc


class TestPOSClosingEntryFlows(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.item_code = make_item("_Test POS Closing Item", {"is_stock_item": 0}).name

	def setUp(self):
		frappe.db.savepoint("before_test_pos_closing_flows")
		self.addCleanup(frappe.db.rollback, save_point="before_test_pos_closing_flows")
		# POS Profile caches outlive the rollback
		self.addCleanup(frappe.clear_document_cache, "POS Profile", POS_PROFILE)
		self.addCleanup(frappe.clear_document_cache, "POS Settings", "POS Settings")

	def test_totals_and_closing_amounts(self):
		profile = make_test_pos_profile()
		make_pos_invoice(profile, 3500)
		make_pos_invoice(profile, 3200, mode_of_payment="Bank Draft")
		make_pos_invoice(profile, 1000, posting_date=add_days(nowdate(), -5))

		pce = new_closing_entry(profile)
		pce.set_closing_voucher_details()
		self.assertEqual((pce.total_invoices, pce.net_total, pce.grand_total), (2, 6700, 6700))
		self.assertEqual([(d.mode_of_payment, d.paid_amount, d.type) for d in pce.payment_details], [
			("Cash", 3500, "Cash"), ("Bank Draft", 3200, "Bank"),
		])
		# In the POS Profile's order of modes of payment
		self.assertEqual([(d.mode_of_payment, d.collected_amount, d.expected_amount, d.qty, d.account) for d in pce.payment_reconciliation], [
			("Cash", 3500, 3500, 1, "Cash - _TC"), ("Bank Draft", 3200, 3200, 1, "_Test Bank - _TC"),
		])
		self.assertEqual((pce.head_cashier_account, pce.till_difference_account), ("_Test Cash - _TC", "_Test Write Off - _TC"))

		with self.assertRaises(frappe.ValidationError) as error:
			pce.save()
		self.assertIn("Please set Closing Amount", str(error.exception))

		pce = new_closing_entry(profile)
		pce.set_closing_voucher_details()
		set_closing_amounts(pce, {"Cash": 3400, "Bank Draft": 3200})

		# Closing amounts are kept when details are fetched again
		pce.set_closing_voucher_details()
		pce.insert()
		self.assertEqual([(d.closing_amount, d.difference) for d in pce.payment_reconciliation], [(3400, -100), (3200, 0)])
		self.assertEqual((pce.total_expected, pce.total_closing, pce.total_difference), (6700, 6600, -100))

		# The cash counted must match the Cash closing amount
		pce.append("cash_denominations", {"denomination": 1000, "count": 3})
		pce.append("cash_denominations", {"denomination": 100, "count": 3})
		self.assertRaises(frappe.ValidationError, pce.save)
		# A failed save changes modified
		pce.reload()
		pce.append("cash_denominations", {"denomination": 1000, "count": 3})
		pce.append("cash_denominations", {"denomination": 100, "count": 4})
		pce.save()
		self.assertEqual(pce.total_cash, 3400)

		# Submitted entries' invoices aren't closed again
		pce.submit()
		pce = new_closing_entry(profile)
		pce.set_closing_voucher_details()
		self.assertEqual((pce.total_invoices, pce.payment_details), (0, []))

	def test_cash_denominations_from_settings(self):
		settings = frappe.get_doc("POS Settings")
		settings.append("cash_denominations", {"denomination": 500})
		settings.save()

		pce = new_closing_entry(make_test_pos_profile())
		pce.set_closing_voucher_details()
		self.assertEqual([d.denomination for d in pce.cash_denominations], [500])

	def test_opening_entry(self):
		profile = make_test_pos_profile(pos_opening_entry_mandatory=1)
		pce = new_closing_entry(profile)
		with self.assertRaises(frappe.ValidationError) as error:
			pce.insert()
		self.assertIn("POS Opening Entry is mandatory", str(error.exception))

		opening = make_opening_entry(profile, 500)
		make_pos_invoice(profile, 3500)

		pce = new_closing_entry(profile)
		pce.set_closing_voucher_details()
		self.assertEqual((pce.pos_opening_entry, pce.period_start_date), (opening.name, getdate(opening.period_start_date)))
		self.assertEqual([(d.mode_of_payment, d.opening_amount, d.collected_amount, d.expected_amount) for d in pce.payment_reconciliation], [
			("Cash", 500, 3500, 4000),
		])
		self.assertEqual(pce.total_opening, 500)
		set_closing_amounts(pce, {"Cash": 4000})
		pce.insert()
		pce.submit()

		opening.reload()
		self.assertEqual((opening.status, getdate(opening.period_end_date)), ("Closed", getdate(pce.period_end_date)))

		# Cancelling doesn't reopen the opening entry; an amendment keeps it and the period
		pce.cancel()
		self.assertEqual(frappe.db.get_value("POS Opening Entry", opening.name, "status"), "Closed")
		amended = frappe.copy_doc(pce)
		amended.amended_from = pce.name
		amended.set_closing_voucher_details()
		self.assertEqual((amended.pos_opening_entry, get_time(amended.period_end_time)), (opening.name, get_time(pce.period_end_time)))
		self.assertEqual(amended.total_invoices, 1)

	def test_draft_deleted(self):
		profile = make_test_pos_profile(pos_opening_entry_mandatory=1)
		opening = make_opening_entry(profile, 0)

		pce = new_closing_entry(profile)
		pce.insert()
		pce.delete()
		self.assertEqual(frappe.db.get_value("POS Opening Entry", opening.name, "status"), "Open")

	def test_backdated_opening(self):
		profile = make_test_pos_profile(pos_opening_entry_mandatory=1)
		opening = make_opening_entry(profile, 0, is_backdated=1, period_start_date=add_days(nowdate(), -3), period_end_date=add_days(nowdate(), -2))
		make_pos_invoice(profile, 3500, posting_date=add_days(nowdate(), -2))

		pce = new_closing_entry(profile)
		pce.set_closing_voucher_details()
		self.assertEqual((pce.is_backdated, pce.period_start_date, pce.period_end_date), (1, getdate(add_days(nowdate(), -3)), getdate(add_days(nowdate(), -2))))
		self.assertEqual(pce.total_invoices, 1)
		self.assertEqual(opening.status, "Open")

	def test_payment_entries(self):
		profile = make_test_pos_profile()
		make_pos_payment(profile, 300)
		make_pos_payment(profile, 100, payment_type="Pay")
		make_pos_payment(profile, 200, posting_date=add_days(nowdate(), -5), defer_pos_closing=1)
		make_pos_payment(profile, 50, posting_date=add_days(nowdate(), -5))

		pce = new_closing_entry(profile)
		pce.set_closing_voucher_details()
		self.assertEqual(sorted((d.document_type, d.paid_amount) for d in pce.payment_details), [
			("Payment Entry", -100), ("Payment Entry", 200), ("Payment Entry", 300),
		])
		self.assertEqual([(d.mode_of_payment, d.collected_amount, d.qty) for d in pce.payment_reconciliation], [("Cash", 400, 3)])

	def test_vouchers(self):
		profile = make_test_pos_profile()
		make_pos_invoice(profile, 3500)
		make_pos_invoice(profile, 3200, mode_of_payment="Bank Draft")

		pce = new_closing_entry(profile)
		pce.set_closing_voucher_details()
		set_closing_amounts(pce, {"Cash": 3400, "Bank Draft": 3200})
		pce.insert()
		self.assertRaises(frappe.ValidationError, make_head_cashier_voucher, pce.name)
		pce.submit()

		# Collections go to the head cashier, the difference to the till difference account
		je = make_head_cashier_voucher(pce.name)
		self.assertEqual(get_je_rows(je), [
			("_Test Cash - _TC", 3500, 0),
			("_Test Cash - _TC", 3200, 0),
			("Cash - _TC", 0, 3500),
			("_Test Bank - _TC", 0, 3200),
			("_Test Write Off - _TC", 100, 0),
			("Cash - _TC", 0, 100),
		])
		self.assertEqual((je.voucher_type, je.total_debit, je.total_credit), ("Journal Entry", 6800, 6800))
		je.posting_date = nowdate()
		je.insert()

		je = make_deposit_voucher(pce.name)
		self.assertEqual(get_je_rows(je), [
			("Cash - _TC", 3500, 0),
			("_Test Bank - _TC", 3200, 0),
			("_Test Cash - _TC", 0, 6700),
		])
		self.assertEqual(je.voucher_type, "Deposit Entry")

		frappe.db.set_value("POS Closing Entry", pce.name, "head_cashier_account", None)
		self.assertRaises(frappe.ValidationError, make_head_cashier_voucher, pce.name)
		je = make_deposit_voucher(pce.name)
		self.assertEqual(get_je_rows(je)[-2:], [("_Test Write Off - _TC", 100, 0), ("Cash - _TC", 0, 100)])

	def test_refund_vouchers(self):
		profile = make_test_pos_profile()
		make_pos_payment(profile, 300)
		make_pos_payment(profile, 100, payment_type="Pay")

		pce = new_closing_entry(profile)
		pce.set_closing_voucher_details()
		set_closing_amounts(pce, {"Cash": 200})
		pce.insert()
		pce.submit()

		# A refund is credited to the head cashier, not debited a negative amount
		je = make_head_cashier_voucher(pce.name)
		self.assertTrue(all(d.debit_in_account_currency >= 0 and d.credit_in_account_currency >= 0 for d in je.accounts))
		self.assertEqual((je.total_debit, je.total_credit), (300, 300))
		je.posting_date = nowdate()
		je.insert()

	def test_taxes(self):
		profile = make_test_pos_profile()
		make_pos_invoice(profile, 1000, tax_rate=10)
		make_pos_invoice(profile, 2000, tax_rate=10)
		make_pos_invoice(profile, 500, tax_rate=5)

		pce = new_closing_entry(profile)
		pce.set_closing_voucher_details()
		self.assertEqual([(d.account_head, d.rate, d.amount) for d in pce.taxes], [
			("_Test Account VAT - _TC", 10, 300), ("_Test Account VAT - _TC", 5, 25),
		])

	def test_print(self):
		profile = make_test_pos_profile()
		make_pos_invoice(profile, 3500)
		make_pos_invoice(profile, 1500)
		make_pos_invoice(profile, 3200, mode_of_payment="Bank Draft")

		pce = new_closing_entry(profile)
		pce.set_closing_voucher_details()
		pce.run_method("before_print")
		self.assertEqual([(d.mode_of_payment, d.total_paid_amount, [r.g_idx for r in d.rows]) for d in pce.grouped_payment_details], [
			("Cash", 5000, [1, 2]), ("Bank Draft", 3200, [1]),
		])


def make_test_pos_profile(**values):
	# Not the usual test profile, whose POS invoices other tests leave on the site
	profile = make_pos_profile(name=POS_PROFILE)
	profile.update({
		"head_cashier_account": "_Test Cash - _TC",
		"till_difference_account": "_Test Write Off - _TC",
		**values,
	})
	profile.append("payments", {"mode_of_payment": "Cash", "account": "Cash - _TC", "default": 1})
	profile.append("payments", {"mode_of_payment": "Bank Draft", "account": "_Test Bank - _TC"})
	profile.append("applicable_for_users", {"user": "Administrator", "default": 1})
	profile.save()
	return profile


def make_pos_invoice(profile, amount, mode_of_payment="Cash", posting_date=None, tax_rate=0):
	si = create_sales_invoice(is_pos=1, item_code="_Test POS Closing Item", rate=amount, posting_date=posting_date, do_not_save=1)
	si.pos_profile = profile.name
	if tax_rate:
		si.append("taxes", {
			"charge_type": "On Net Total",
			"account_head": "_Test Account VAT - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"description": "VAT",
			"rate": tax_rate,
		})
	si.append("payments", {
		"mode_of_payment": mode_of_payment,
		"account": "Cash - _TC" if mode_of_payment == "Cash" else "_Test Bank - _TC",
		"amount": amount * (1 + tax_rate / 100),
	})
	si.insert()
	si.submit()
	return si


def make_pos_payment(profile, amount, payment_type="Receive", posting_date=None, defer_pos_closing=0):
	pe = frappe.get_doc({
		"doctype": "Payment Entry",
		"payment_type": payment_type,
		"company": "_Test Company",
		"posting_date": posting_date or nowdate(),
		# Paying a customer needs a negative outstanding, so payments out are to a supplier
		"party_type": "Customer" if payment_type == "Receive" else "Supplier",
		"party": "_Test Customer" if payment_type == "Receive" else "_Test Supplier",
		"is_pos": 1,
		"pos_profile": profile.name,
		"mode_of_payment": "Cash",
		"paid_amount": amount,
		"received_amount": amount,
	})
	pe.insert()
	pe.submit()

	# Set for payment gateway payments made while the POS is closed
	if defer_pos_closing:
		pe.db_set("defer_pos_closing", 1)

	return pe


def make_opening_entry(profile, cash, **values):
	opening = frappe.get_doc({
		"doctype": "POS Opening Entry",
		"pos_profile": profile.name,
		"user": "Administrator",
		"balance_details": [{"mode_of_payment": "Cash", "opening_amount": cash}],
		**values,
	})
	opening.insert()
	opening.submit()
	return opening


def new_closing_entry(profile):
	return frappe.get_doc({
		"doctype": "POS Closing Entry",
		"period_start_date": nowdate(),
		"period_end_date": nowdate(),
		"company": "_Test Company",
		"pos_profile": profile.name,
		"user": "Administrator",
	})


def set_closing_amounts(pce, amounts):
	for d in pce.payment_reconciliation:
		d.closing_amount = amounts.get(d.mode_of_payment)


def get_je_rows(je):
	return [(d.account, d.debit_in_account_currency, d.credit_in_account_currency) for d in je.accounts]
