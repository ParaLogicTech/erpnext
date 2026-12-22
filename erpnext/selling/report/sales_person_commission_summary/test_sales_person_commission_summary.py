# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate

from erpnext.selling.report.sales_person_commission_summary.sales_person_commission_summary import execute
from erpnext.tests.utils import make_restricted_user

CUSTOMER = "_Test Commission Customer"
CATEGORY = "_Test Commission Category"
PERSON_CATEGORY = "_Test Commission Person Category"
FROM_DATE = "2026-11-01"
TO_DATE = "2026-11-20"


class TestSalesPersonCommissionSummary(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc({
				"doctype": "Customer", "customer_name": CUSTOMER, "customer_group": "_Test Customer Group",
				"territory": "_Test Territory",
			}).insert()
		for name, rate in [(CATEGORY, 10), (PERSON_CATEGORY, 5)]:
			if not frappe.db.exists("Sales Commission Category", name):
				frappe.get_doc({"doctype": "Sales Commission Category", "commission_category_name": name, "commission_rate": rate}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_commission_summary")
		self.addCleanup(frappe.db.rollback, save_point="before_test_commission_summary")
		for name in (CATEGORY, PERSON_CATEGORY):
			self.addCleanup(frappe.clear_document_cache, "Sales Commission Category", name)

	def test_commission(self):
		# The item's category first, else the sales person's
		si = make_invoice([(600, CATEGORY, 10), (400, None, 0)], "2026-11-02", {"_Test Sales Person": 60, "_Test Sales Person 1": 40})
		make_payment(si, 1000, "2026-11-05")

		columns, data = run_report()
		self.assertCountEqual([get_values(d) for d in data], [
			("_Test Sales Person", CATEGORY, 600, 60, 360, 10, 36),
			("_Test Sales Person", PERSON_CATEGORY, 400, 40, 240, 5, 12),
			("_Test Sales Person 1", CATEGORY, 600, 60, 240, 10, 24),
			("_Test Sales Person 1", PERSON_CATEGORY, 400, 40, 160, 5, 8),
		])
		row = data[0]
		self.assertEqual((row.name, row.customer, row.territory, row.paid_amount, row.outstanding_amount), (si.name, CUSTOMER, si.territory, 1000, 0))
		self.assertEqual((row.clearing_date, row.age, row.late_payment_deduction_percent, row.group), (getdate("2026-11-05"), 3, 0, f"'{row.sales_person} | {row.sales_commission_category}'"))
		self.assertNotIn("group", [c["fieldname"] for c in columns])

		# Items of the same category are added up
		si = make_invoice([(100, CATEGORY, 10), (200, CATEGORY, 10)], "2026-11-03")
		self.assertEqual([(d.base_net_amount, d.invoice_portion) for d in run_report(name=si.name)[1]], [(300, 100)])

	def test_outstanding_and_late_payment(self):
		category = frappe.get_doc("Sales Commission Category", CATEGORY)
		category.not_payable_if_outstanding = 1
		category.set("late_payment_deduction", [{"days": 10, "deduction_percent": 25}, {"days": 30, "deduction_percent": 50}])
		category.save()

		unpaid = make_invoice([(1000, CATEGORY, 10)], "2026-11-02")
		self.assertEqual([(d.commission_rate, d.commission_amount, d.age) for d in run_report(name=unpaid.name)[1]], [(0, 0, None)])
		self.assertEqual(run_report(name=unpaid.name, exclude_zero_commission=1)[1], [])
		self.assertEqual(run_report(name=unpaid.name, exclude_unpaid_invoices=1)[1], [])
		# Without a category there is no commission
		no_category = make_invoice([(100, None, 0)], "2026-11-02", person_category=None)
		self.assertEqual([(d.sales_commission_category, d.commission_amount) for d in run_report(name=no_category.name)[1]], [("", 0)])

		# Paid after 20 days: a quarter off
		make_payment(unpaid, 1000, "2026-11-22")
		row = run_report(name=unpaid.name, to_date="2026-11-30")[1][0]
		self.assertEqual((row.commission_rate, row.age, row.late_payment_deduction_percent, row.commission_amount), (10, 20, 25, 75))

		# The row with the most days the payment is over, whatever their order
		category.reload()
		category.set("late_payment_deduction", [{"days": 15, "deduction_percent": 40}, {"days": 10, "deduction_percent": 25}])
		category.save()
		frappe.clear_document_cache("Sales Commission Category", CATEGORY)
		self.assertEqual(run_report(name=unpaid.name, to_date="2026-11-30")[1][0].late_payment_deduction_percent, 40)

	def test_figures_on_range_end(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		frappe.db.set_value("Sales Commission Category", CATEGORY, "not_payable_if_outstanding", 1)
		si = make_invoice([(1000, CATEGORY, 10)], "2026-11-02")
		make_payment(si, 1000, "2026-11-25")

		def report_values(**filters):
			return [(d.outstanding_amount, d.paid_amount, d.clearing_date and str(d.clearing_date), d.commission_amount)
				for d in run_report(name=si.name, **filters)[1]]

		# Paid after the range: unpaid in it, and a past range doesn't change when it's run again
		self.assertEqual(report_values(), [(1000, 0, None, 0)])
		self.assertEqual(report_values(exclude_unpaid_invoices=1), [])
		self.assertEqual(report_values(date_type="Clearing Date"), [])
		self.assertEqual(report_values(to_date="2026-11-30"), [(0, 1000, "2026-11-25", 100)])
		self.assertEqual(report_values(date_type="Clearing Date", from_date="2026-11-21", to_date="2026-11-30"),
			[(0, 1000, "2026-11-25", 100)])

		# A credit note after it was paid doesn't move the clearing date
		create_sales_invoice(customer=CUSTOMER, qty=-1, rate=100, posting_date="2026-12-05", is_return=1, return_against=si.name)
		self.assertEqual(report_values(date_type="Clearing Date", from_date="2026-11-21", to_date="2026-11-30"),
			[(0, 1000, "2026-11-25", 100)])
		self.assertEqual(report_values(date_type="Clearing Date", from_date="2026-12-01", to_date="2026-12-31"), [])

	def test_cleared_reopened_and_cleared_again(self):
		si = make_invoice([(1000, CATEGORY, 10)], "2026-11-02")
		make_payment(si, 1000, "2026-11-05")
		# The payment bounces
		jv = frappe.get_doc({
			"doctype": "Journal Entry", "company": "_Test Company", "posting_date": "2026-11-10",
			"accounts": [
				{"account": si.debit_to, "party_type": "Customer", "party": CUSTOMER, "debit_in_account_currency": 1000,
					"reference_type": "Sales Invoice", "reference_name": si.name},
				{"account": "_Test Bank - _TC", "credit_in_account_currency": 1000},
			],
		}).insert()
		jv.submit()
		make_payment(si, 1000, "2026-11-25")

		def clearing_dates(**filters):
			return [str(d.clearing_date) for d in run_report(name=si.name, date_type="Clearing Date", **filters)[1]]

		# Cleared once it's paid again, not when it was first paid
		self.assertEqual(clearing_dates(to_date="2026-11-07"), ["2026-11-05"])
		self.assertEqual(clearing_dates(), [])
		self.assertEqual(clearing_dates(from_date="2026-11-21", to_date="2026-11-30"), ["2026-11-25"])
		self.assertEqual([d.age for d in run_report(name=si.name, to_date="2026-11-30")[1]], [23])

	def test_advance_before_invoice(self):
		si = make_invoice([(1000, CATEGORY, 10)], "2026-11-05")
		# An advance received before the invoice and allocated to it
		jv = frappe.get_doc({
			"doctype": "Journal Entry", "company": "_Test Company", "posting_date": "2026-11-01",
			"accounts": [
				{"account": si.debit_to, "party_type": "Customer", "party": CUSTOMER, "credit_in_account_currency": 1000,
					"reference_type": "Sales Invoice", "reference_name": si.name},
				{"account": "_Test Bank - _TC", "debit_in_account_currency": 1000},
			],
		}).insert()
		jv.submit()

		# Cleared when the invoice is made, not before it exists
		self.assertEqual(run_report(name=si.name, date_type="Clearing Date", to_date="2026-11-04")[1], [])
		row = run_report(name=si.name, date_type="Clearing Date", from_date="2026-11-05")[1][0]
		self.assertEqual((str(row.clearing_date), row.age, row.commission_amount), ("2026-11-05", 0, 100))

	def test_credit_note_follows_invoice(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		category = frappe.get_doc("Sales Commission Category", CATEGORY)
		category.not_payable_if_outstanding = 1
		category.set("late_payment_deduction", [{"days": 10, "deduction_percent": 25}])
		category.save()

		si = make_invoice([(1000, CATEGORY, 10)], "2026-11-02")
		credit_note = make_sales_return(si.name)
		credit_note.update({"posting_date": "2026-11-03", "set_posting_time": 1})
		credit_note.items[0].rate = 100
		credit_note.insert()
		credit_note.submit()
		credit_note.items[0].db_set({"sales_commission_category": CATEGORY, "commission_rate": 10})

		def credit_note_commission():
			return [d.commission_amount for d in run_report(name=credit_note.name, to_date="2026-12-31")[1]]

		# No commission to take back while the invoice is unpaid
		self.assertEqual(credit_note_commission(), [0])

		# Paid after 20 days: the invoice pays a quarter less, and the credit note takes back a quarter less
		make_payment(si, 900, "2026-11-22")
		self.assertEqual(credit_note_commission(), [-7.5])
		self.assertEqual([d.commission_amount for d in run_report(name=si.name, to_date="2026-12-31")[1]], [75])

	def test_fully_returned_unpaid_invoice(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		frappe.db.set_value("Sales Commission Category", CATEGORY, "not_payable_if_outstanding", 1)
		si = make_invoice([(1000, CATEGORY, 10)], "2026-11-02")
		credit_note = make_sales_return(si.name)
		credit_note.update({"posting_date": "2026-12-05", "set_posting_time": 1})
		credit_note.insert()
		credit_note.submit()
		credit_note.items[0].db_set({"sales_commission_category": CATEGORY, "commission_rate": 10})

		def commission(name, **filters):
			return [d.commission_amount for d in run_report(name=name, **filters)[1]]

		# Never paid, so no commission and none to take back, in its own range or together
		self.assertEqual(commission(si.name), [0])
		self.assertEqual(commission(credit_note.name, from_date="2026-12-01", to_date="2026-12-31"), [0])
		self.assertEqual(commission(si.name, to_date="2026-12-31"), [0])
		self.assertEqual(commission(credit_note.name, to_date="2026-12-31"), [0])

	def test_billed_to_another_party(self):
		frappe.db.set_value("Sales Commission Category", CATEGORY, "not_payable_if_outstanding", 1)
		si = make_invoice([(1000, CATEGORY, 10)], "2026-11-02", customer="_Test Customer", bill_to=CUSTOMER)
		# The receivable is the Bill To party's
		self.assertEqual(frappe.get_all("GL Entry", {"voucher_no": si.name, "account": si.debit_to}, pluck="party"), [CUSTOMER])
		make_payment(si, 1000, "2026-11-25")

		def report_values(**filters):
			return [(d.customer, d.outstanding_amount, d.clearing_date and str(d.clearing_date), d.commission_amount)
				for d in run_report(name=si.name, **filters)[1]]

		self.assertEqual(report_values(), [(CUSTOMER, 1000, None, 0)])
		self.assertEqual(report_values(to_date="2026-11-30"), [(CUSTOMER, 0, "2026-11-25", 100)])
		self.assertEqual(report_values(date_type="Clearing Date", from_date="2026-11-21", to_date="2026-11-30"),
			[(CUSTOMER, 0, "2026-11-25", 100)])

	def test_pos_invoice_is_paid(self):
		from erpnext.accounts.doctype.pos_profile.test_pos_profile import make_pos_profile

		make_pos_profile()
		# The POS profile sets its own price list: a price there would replace the invoice's rate
		frappe.db.delete("Item Price", {"item_code": "_Test Item", "price_list": "_Test Price List"})
		frappe.db.set_value("Sales Commission Category", CATEGORY, "not_payable_if_outstanding", 1)
		# Paid in the invoice itself: its payments are its own GL Entries
		si = make_invoice([(1000, CATEGORY, 10)], "2026-11-02", is_pos=1, payments=[
			{"mode_of_payment": "Cash", "account": "Cash - _TC", "amount": 1000},
		])
		self.assertEqual(si.outstanding_amount, 0)
		self.assertEqual([(d.commission_amount, str(d.clearing_date)) for d in run_report(name=si.name)[1]], [(100, "2026-11-02")])

	def test_deductions_and_credit_notes(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		frappe.db.set_value("Sales Commission Category", CATEGORY, "consider_deductions", 1)
		si = make_invoice([(1000, CATEGORY, 10)], "2026-11-02")
		credit_note = create_sales_invoice(customer=CUSTOMER, qty=-1, rate=100, posting_date="2026-11-03", is_return=1, return_against=si.name)
		credit_note.items[0].db_set({"sales_commission_category": CATEGORY, "commission_rate": 10})
		make_payment(si, 850, "2026-11-05", deduction=50)

		# By clearing date the invoice takes the return
		columns, data = run_report(show_deduction_details=1, date_type="Clearing Date")[:2]
		self.assertEqual(len(data), 1)
		row = data[0]
		self.assertEqual((row.paid_amount, row.total_deductions, row.return_amount), (850, 50, 100))
		self.assertEqual((row.deduction_on_contribution_amount, row.net_contribution_amount, row.commission_amount), (150, 850, 85))
		fieldname = "adj_" + frappe.scrub("_Test Write Off - _TC")
		self.assertEqual(row[fieldname], 50)
		self.assertIn(fieldname, [c["fieldname"] for c in columns])

		# By posting date the credit note has a row of its own, with the invoice's sales person, and the same total
		rows = {d.name: d for d in run_report()[1]}
		self.assertEqual((rows[si.name].deduction_on_contribution_amount, rows[si.name].commission_amount), (50, 95))
		self.assertEqual((rows[credit_note.name].sales_person, rows[credit_note.name].commission_amount), ("_Test Sales Person", -10))

		# Payment deductions only lower the commission of categories that consider them, returns always do
		frappe.db.set_value("Sales Commission Category", CATEGORY, "consider_deductions", 0)
		frappe.clear_document_cache("Sales Commission Category", CATEGORY)
		row = run_report(date_type="Clearing Date")[1][0]
		self.assertEqual((row.deduction_on_contribution_amount, row.commission_amount), (100, 90))
		self.assertNotIn(fieldname, [c["fieldname"] for c in run_report()[0]])

	def test_deductions_by_invoice(self):
		from erpnext.accounts.report.customer_payment_ageing import test_customer_payment_ageing as ageing_tests

		WRITE_OFF, VAT = ageing_tests.WRITE_OFF, ageing_tests.VAT

		# One payment's deduction split by the amounts it allocates
		si = make_invoice([(600, CATEGORY, 10)], "2026-11-02")
		si_2 = make_invoice([(400, CATEGORY, 10)], "2026-11-02")
		ageing_tests.make_payment(si, 950, "2026-11-05", deductions=[(WRITE_OFF, 50)], references=[(si, 600), (si_2, 400)])
		# A journal entry's income, expense and tax lines
		si_3 = make_invoice([(1000, CATEGORY, 10)], "2026-11-02")
		ageing_tests.make_journal_entry("2026-11-06", [
			ageing_tests.party_row(si_3, credit=1000), {"account": "_Test Bank - _TC", "debit": 880},
			{"account": WRITE_OFF, "debit": 100}, {"account": VAT, "debit": 20},
		])
		# None without them
		si_4 = make_invoice([(500, CATEGORY, 10)], "2026-11-02")
		ageing_tests.make_journal_entry("2026-11-06", [ageing_tests.party_row(si_4, credit=500), {"account": "_Test Bank - _TC", "debit": 500}])
		# Paid after the period
		si_5 = make_invoice([(200, CATEGORY, 10)], "2026-11-02")
		make_payment(si_5, 190, "2026-11-25", deduction=10)

		def deductions(**filters):
			return {d.name: (d.paid_amount, d.total_deductions, {account: d.get("adj_" + frappe.scrub(account))
				for account in (WRITE_OFF, VAT) if d.get("adj_" + frappe.scrub(account))})
				for d in run_report(show_deduction_details=1, **filters)[1]}

		self.assertEqual(deductions(), {
			si.name: (570, 30, {WRITE_OFF: 30}),
			si_2.name: (380, 20, {WRITE_OFF: 20}),
			si_3.name: (880, 120, {WRITE_OFF: 100, VAT: 20}),
			si_4.name: (500, 0, {}),
			si_5.name: (0, 0, {}),
		})
		self.assertEqual(deductions(to_date="2026-11-30")[si_5.name], (190, 10, {WRITE_OFF: 10}))

		# Moving a balance onto an invoice with a discount: only the discount lowers the commission
		si_6 = make_invoice([(1000, CATEGORY, 10)], "2026-11-02")
		ageing_tests.make_journal_entry("2026-11-07", [
			ageing_tests.party_row(si_6, credit=1000),
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "debit": 900},
			{"account": ageing_tests.DISCOUNT, "debit": 100},
		])
		self.assertEqual(deductions()[si_6.name][:2], (900, 100))

	def test_credit_note_with_sales_team(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		frappe.db.set_value("Sales Commission Category", CATEGORY, "consider_deductions", 1)
		si = make_invoice([(1000, CATEGORY, 10)], "2026-11-02", {"_Test Sales Person": 60, "_Test Sales Person 1": 40})
		credit_note = make_sales_return(si.name)
		credit_note.update({"posting_date": "2026-11-03", "set_posting_time": 1})
		credit_note.items[0].rate = 100
		credit_note.set("sales_team", [{"sales_person": "_Test Sales Person", "allocated_percentage": 100}])
		credit_note.insert()
		credit_note.submit()
		credit_note.items[0].db_set({"sales_commission_category": CATEGORY, "commission_rate": 10})
		make_payment(si, 900, "2026-11-05")

		rows = {(d.name, d.sales_person): d for d in run_report()[1]}
		self.assertEqual(rows[credit_note.name, "_Test Sales Person"].commission_amount, -10)
		# A sales person of the invoice not on the credit note gets a credit note row with their share of the invoice
		row = rows[credit_note.name, "_Test Sales Person 1"]
		self.assertEqual((row.allocated_percentage, row.contribution_amount, row.commission_amount), (40, -40, -4))
		# The credit note's rows lower the commission, so the invoice's rows don't take the return again
		for sales_person, commission in [("_Test Sales Person", 60), ("_Test Sales Person 1", 40)]:
			row = rows[si.name, sales_person]
			self.assertEqual((row.return_amount, row.deduction_on_contribution_amount, row.commission_amount), (100, 0, commission))

		# By clearing date a credit note never shows, having no payments of its own, so the invoice takes the return
		data = sorted(run_report(date_type="Clearing Date")[1], key=lambda d: d.sales_person)
		self.assertEqual([(d.name, d.deduction_on_contribution_amount, d.commission_amount) for d in data], [(si.name, 60, 54), (si.name, 40, 36)])

		# Split at the credit note, the two ranges add up to the whole one
		def commission_by_sales_person(**filters):
			out = {}
			for d in run_report(**filters)[1]:
				out[d.sales_person] = out.get(d.sales_person, 0) + d.commission_amount
			return out

		with self.subTest("Posting Date"):
			self.assertEqual(commission_by_sales_person(), {"_Test Sales Person": 50, "_Test Sales Person 1": 36})
			before = commission_by_sales_person(to_date="2026-11-02")
			after = commission_by_sales_person(from_date="2026-11-03")
			self.assertEqual((before, after), (
				{"_Test Sales Person": 60, "_Test Sales Person 1": 40}, {"_Test Sales Person": -10, "_Test Sales Person 1": -4},
			))

		# By clearing date the invoice shows only in the range it was cleared in
		with self.subTest("Clearing Date"):
			self.assertEqual(commission_by_sales_person(date_type="Clearing Date", to_date="2026-11-04"), {})
			self.assertEqual(commission_by_sales_person(date_type="Clearing Date", from_date="2026-11-05"),
				{"_Test Sales Person": 54, "_Test Sales Person 1": 36})

	def test_filters(self):
		si = make_invoice([(600, CATEGORY, 10), (400, None, 0)], "2026-11-02")
		# Invoiced before the period, cleared in it
		older = make_invoice([(500, CATEGORY, 10)], "2026-10-20")
		make_payment(older, 500, "2026-11-05")

		for filters, expected in [
			({}, [si.name, si.name]),
			({"sales_person": "Sales Team"}, [si.name, si.name]),
			({"sales_person": "_Test Sales Person 1"}, []),
			({"territory": si.territory}, [si.name, si.name]),
			({"territory": "_Test Territory Rest Of The World"}, []),
			({"name": older.name}, []),
			({"sales_commission_category": PERSON_CATEGORY}, [si.name]),
			({"transaction_type": "_Test Commission Transaction Type"}, []),
			({"cost_center": "_Test Cost Center - _TC"}, [si.name, si.name]),
			({"cost_center": "_Test Cost Center 2 - _TC"}, []),
			({"company": "_Test Company 1"}, []),
			({"date_type": "Clearing Date"}, [older.name]),
			({"date_type": "Clearing Date", "to_date": "2026-11-04"}, []),
		]:
			self.assertEqual([d.name for d in run_report(**filters)[1]], expected, filters)

		# Without dates, today
		self.assertEqual(execute({"company": "_Test Company", "customer": CUSTOMER})[1], [])

	def test_user_permissions(self):
		make_invoice([(100, CATEGORY, 10)], "2026-11-02", cost_center="_Test Cost Center - _TC")
		other = make_invoice([(200, CATEGORY, 10)], "2026-11-02", cost_center="_Test Cost Center 2 - _TC")
		self.assertEqual(len(run_report()[1]), 2)

		# Rows go by the Sales Invoice's User Permissions
		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertEqual([d.name for d in run_report()[1]], [other.name])

	def test_grouping(self):
		si = make_invoice([(600, CATEGORY, 10), (400, None, 0)], "2026-11-02", {"_Test Sales Person": 60, "_Test Sales Person 1": 40})

		columns, data = run_report(group_by_1="Group by Sales Person", group_by_2="Group by Sales Commission Category")[:2]
		self.assertEqual(columns[0]["fieldname"], "group")
		total = data[0].totals
		self.assertEqual((total.group, total.contribution_amount, total.commission_amount), ("'Total'", 1000, 80))

		people = {d.group_value: d for d in data[0].rows}
		person = people["_Test Sales Person"]
		self.assertEqual((person.totals.group, person.totals.doc_type, person.totals.contribution_amount, person.totals.commission_amount), (
			"_Test Sales Person", "Sales Person", 600, 48,
		))
		categories = {d.group_value: d.totals for d in person.rows}
		self.assertEqual((categories[CATEGORY].doc_type, categories[CATEGORY].sales_person, categories[CATEGORY].commission_amount), (
			"Sales Commission Category", "_Test Sales Person", 36,
		))

		data = run_report(group_by_1="Group by Invoice", totals_only=1)[1]
		# Totals only, one level: the rows are the totals
		invoice = data[0].rows[0]
		self.assertEqual((invoice.group, invoice.doc_type, invoice.posting_date, invoice.customer, invoice.net_contribution_amount), (
			si.name, "Sales Invoice", getdate("2026-11-02"), CUSTOMER, 1000,
		))

		data = run_report(group_by_1="Group by Customer")[1]
		self.assertEqual((data[0].rows[0].totals.group, data[0].rows[0].totals.doc_type, data[0].rows[0].totals.customer_name), (
			CUSTOMER, "Customer", CUSTOMER,
		))


def make_invoice(items, posting_date, sales_team=None, person_category=PERSON_CATEGORY, **values):
	from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

	si = create_sales_invoice(customer=CUSTOMER, rate=items[0][0], qty=1, posting_date=posting_date, do_not_save=1)
	for rate, *_category in items[1:]:
		si.append("items", {**si.items[0].as_dict(no_default_fields=True), "rate": rate})
	for sales_person, percentage in (sales_team or {"_Test Sales Person": 100}).items():
		si.append("sales_team", {"sales_person": sales_person, "allocated_percentage": percentage})
	si.update(values)
	si.insert()
	si.submit()

	# Set as they are: saving takes them from the item's defaults and the sales person
	for item, (_rate, category, commission_rate) in zip(si.items, items, strict=True):
		item.db_set({"sales_commission_category": category, "commission_rate": commission_rate})
	for d in si.sales_team:
		d.db_set({"sales_commission_category": person_category, "commission_rate": 5 if person_category else 0})
	return si


def make_payment(si, amount, posting_date, deduction=0):
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank - _TC")
	pe.posting_date = posting_date
	pe.reference_no = f"_TEST-SPC-{si.name}"
	pe.reference_date = posting_date
	pe.paid_amount = pe.received_amount = amount
	if deduction:
		pe.append("deductions", {"account": "_Test Write Off - _TC", "cost_center": "_Test Cost Center - _TC", "amount": deduction})
	pe.insert()
	pe.submit()
	return pe


def run_report(**filters):
	return execute({"company": "_Test Company", "customer": CUSTOMER, "from_date": FROM_DATE, "to_date": TO_DATE, **filters})


def get_values(row):
	return (row.sales_person, row.sales_commission_category, row.base_net_amount, row.invoice_portion, row.contribution_amount, row.commission_rate, row.commission_amount)
