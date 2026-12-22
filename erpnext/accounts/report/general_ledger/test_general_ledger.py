# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.report.general_ledger.general_ledger import execute
from erpnext.accounts.utils import FiscalYearError
from erpnext.tests.utils import make_restricted_user

# No other GL Entries are this far ahead
test_dependencies = ["Project"]

FROM_DATE = "2033-01-01"
TO_DATE = "2033-01-31"
BANK = "_Test GL Bank - _TC"
INCOME = "_Test GL Income - _TC"
CUSTOMER = "_Test GL Customer"
SUPPLIER = "_Test GL Supplier"
OTHER_COST_CENTER = "_Test Cost Center 2 - _TC"
RESERVES = "_Test Account Reserves and Surplus - _TC"


class TestGeneralLedger(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for account_name, parent_account, account_type in [
			("_Test GL Bank", "Bank Accounts - _TC", "Bank"), ("_Test GL Income", "Direct Income - _TC", None),
		]:
			if not frappe.db.exists("Account", f"{account_name} - _TC"):
				frappe.get_doc({
					"doctype": "Account", "account_name": account_name, "parent_account": parent_account, "company": "_Test Company",
					"account_type": account_type,
				}).insert()
		if not frappe.db.exists("Supplier", SUPPLIER):
			frappe.get_doc({"doctype": "Supplier", "supplier_name": SUPPLIER, "supplier_group": "_Test Supplier Group"}).insert()
		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc({
				"doctype": "Customer", "customer_name": CUSTOMER, "customer_group": "_Test Customer Group", "territory": "_Test Territory",
				"account_manager": "_Test Sales Person 2", "linked_supplier": SUPPLIER,
			}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_general_ledger")
		self.addCleanup(frappe.db.rollback, save_point="before_test_general_ledger")
		self.addCleanup(frappe.clear_document_cache, "Customer", CUSTOMER)

	def test_account_ledger(self):
		post(BANK, INCOME, 500, "2032-12-15")
		first = post(BANK, INCOME, 100, "2033-01-10")
		second = post(BANK, INCOME, 200, "2033-01-20", cost_center=OTHER_COST_CENTER, project="_Test Project")
		post(BANK, INCOME, 1000, "2033-02-05")

		columns, data = run_report(account=BANK)
		rows = get_rows(data)
		self.assertEqual([(r.account, r.voucher_no, r.debit, r.credit, r.balance) for r in rows], [
			("'Opening'", None, 500, 0, 500),
			(BANK, first, 100, 0, 600),
			(BANK, second, 200, 0, 800),
			# The total row shows the movement in the period
			("'Total'", None, 300, 0, 300),
			("'Closing'", None, 800, 0, 800),
		])
		row = rows[2]
		self.assertEqual((row.posting_date, row.against, row.currency), (getdate("2033-01-20"), INCOME, "INR"))
		# Balance sheet entries have no cost center or project
		row = next(r for r in get_rows(run_report(account=INCOME)[1]) if r.voucher_no == second)
		self.assertEqual((row.cost_center, row.project, row.credit), (OTHER_COST_CENTER, "_Test Project", 200))

		fieldnames = [c["fieldname"] for c in columns]
		self.assertEqual([c["label"] for c in columns if c["fieldname"] == "debit"], ["Debit (INR)"])
		self.assertNotIn("party", fieldnames)
		self.assertIn("against_bill_no", fieldnames)

		# Grouped by its one account, without a grand total
		data = run_report(account=BANK, group_by="Group by Account")[1]
		self.assertEqual([r.voucher_no for r in get_rows(data) if r.voucher_no], [first, second])
		self.assertEqual(data[0].group_value, BANK)

		# Without an account, only the period
		rows = get_rows(run_report(party_name="ignored", cost_center=OTHER_COST_CENTER)[1])
		self.assertEqual([(r.account, r.debit, r.credit) for r in rows if r.voucher_no], [(INCOME, 0, 200)])

	def test_account_filters(self):
		post(BANK, INCOME, 100, "2033-01-10")
		second = post(BANK, INCOME, 200, "2033-01-20", cost_center=OTHER_COST_CENTER, project="_Test Project")
		frappe.db.set_value("GL Entry", {"voucher_no": second}, "reference_no", "_TEST-GL-REF-42")

		for filters, expected in [
			({"account_filter": "Multiple Accounts", "accounts": frappe.as_json([BANK, INCOME])}, 4),
			({"account_filter": "Account Type", "account_type": "Bank", "voucher_no": second}, 1),
			({"account": INCOME, "cost_center": OTHER_COST_CENTER}, 1),
			({"account": INCOME, "project": "_Test Project"}, 1),
			({"account": INCOME, "has_project": 1}, 1),
			({"account": BANK, "reference_no": "GL-REF"}, 1),
			({"voucher_no": second}, 2),
			({"account": "Bank Accounts - _TC", "voucher_no": second}, 1),
			({"account": BANK, "finance_book": "_Test Finance Book"}, 0),
			({"against_voucher": second}, 0),
		]:
			self.assertEqual(len([r for r in get_rows(run_report(**filters)[1]) if r.voucher_no]), expected, filters)

		self.assertEqual(execute(None), ([], []))
		for filters in [
			{"from_date": None, "to_date": None},
			{"from_date": TO_DATE, "to_date": FROM_DATE},
			{"account": "_Test GL No Account - _TC"},
			{"party": CUSTOMER},
			{"party_type": "Customer", "party": "_Test GL No Customer"},
		]:
			with self.subTest(filters=filters):
				self.assertRaises(frappe.ValidationError, run_report, **filters)

	def test_user_permissions(self):
		post(BANK, INCOME, 500, "2032-12-15", cost_center=OTHER_COST_CENTER)
		first = post(BANK, INCOME, 100, "2033-01-10")
		post(BANK, INCOME, 200, "2033-01-20", cost_center=OTHER_COST_CENTER)

		# Rows, the opening and the totals leave out the cost center the user isn't permitted
		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center - _TC")
		rows = get_rows(run_report(account=INCOME)[1])
		self.assertEqual([(r.account, r.voucher_no, r.credit) for r in rows], [
			("'Opening'", None, 0),
			(INCOME, first, 100),
			("'Total'", None, 100),
			("'Closing'", None, 100),
		])

	def test_requires_gl_entry_read(self):
		make_restricted_user(self, ["Purchase User"])
		self.assertRaises(frappe.PermissionError, run_report, account=BANK)

	def test_account_groups(self):
		post(BANK, INCOME, 100, "2033-01-10")
		frappe.local.cache.pop("account_group_docs", None)
		self.addCleanup(frappe.local.cache.pop, "account_group_docs", None)

		group = make_account_group("_Test GL Group", [{"row_type": "Account", "account": BANK}])
		rows = get_rows(run_report(account_filter="Account Group", account_group=group)[1])
		self.assertEqual([(r.account, r.debit) for r in rows if r.voucher_no], [(BANK, 100)])

		# A group without accounts has no entries
		group = make_account_group("_Test GL Empty Group", [])
		self.assertEqual(get_rows(run_report(account_filter="Account Group", account_group=group)[1]), [])

	def test_finance_books(self):
		for voucher_no, finance_book in [
			(post(BANK, INCOME, 100, "2033-01-10"), None),
			(post(BANK, INCOME, 200, "2033-01-11"), "_Test GL Book"),
			(post(BANK, INCOME, 400, "2033-01-12"), "_Test GL Default Book"),
		]:
			frappe.db.set_value("GL Entry", {"voucher_no": voucher_no}, "finance_book", finance_book)
		frappe.db.set_value("Company", "_Test Company", "default_finance_book", "_Test GL Default Book")
		self.addCleanup(frappe.clear_document_cache, "Company", "_Test Company")

		for filters, expected in [
			({"finance_book": "_Test GL Book"}, [200]),
			# With the company's default book
			({"finance_book": "_Test GL Book", "include_default_book_entries": 1}, [200, 400]),
		]:
			rows = get_rows(run_report(account=BANK, **filters)[1])
			self.assertEqual([r.debit for r in rows if r.voucher_no], expected, filters)

	def test_merge_similar_entries(self):
		jv = make_journal_entry(BANK, INCOME, 100, posting_date="2033-01-10", save=False)
		jv.append("accounts", {**jv.accounts[0].as_dict(no_default_fields=True), "debit_in_account_currency": 50})
		jv.append("accounts", {**jv.accounts[1].as_dict(no_default_fields=True), "credit_in_account_currency": 50, "cost_center": OTHER_COST_CENTER})
		jv.insert()
		jv.submit()

		columns, data = run_report(account=INCOME, merge_similar_entries=1)
		self.assertEqual([(r.credit, r.cost_center) for r in get_rows(data) if r.voucher_no], [(100, "_Test Cost Center - _TC"), (50, OTHER_COST_CENTER)])
		self.assertNotIn("against_voucher_type", [c["fieldname"] for c in columns])

		data = run_report(account=INCOME, merge_similar_entries=1, merge_dimensions=1)[1]
		self.assertEqual([(r.credit, r.against) for r in get_rows(data) if r.voucher_no], [(150, BANK)])

	def test_party_ledger(self):
		si = make_invoice(1000, "2032-12-20")
		other = make_invoice(400, "2033-01-05")
		pe = make_payment(si, "2033-01-15")

		columns, data = run_report(party_type="Customer", party=CUSTOMER)
		rows = get_rows(data)
		self.assertEqual([(r.account, r.voucher_no, r.debit, r.credit, r.balance) for r in rows], [
			("'Opening'", None, 1000, 0, 1000),
			("Debtors - _TC", other.name, 400, 0, 1400),
			("Debtors - _TC", pe.name, 0, 1000, 400),
			("'Total'", None, 400, 1000, -600),
			("'Closing'", None, 1400, 1000, 400),
		])
		self.assertEqual((rows[1].party, rows[1].party_type, rows[2].against_voucher), (CUSTOMER, "Customer", si.name))
		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("party", fieldnames)
		self.assertNotIn("party_name", fieldnames)

		# The customer's linked supplier too
		bill = make_bill(300, "2033-01-25")
		rows = get_rows(run_report(party_type="Customer", party=CUSTOMER, merge_linked_parties=1)[1])
		self.assertEqual(rows[-1].balance, 100)
		self.assertIn(bill.name, [r.voucher_no for r in rows])
		self.assertEqual(get_rows(run_report(party_type="Supplier", party=SUPPLIER, merge_linked_parties=1)[1])[-1].balance, 100)
		self.assertEqual(get_rows(run_report(party_type="Supplier", party=SUPPLIER)[1])[-1].balance, -300)

		# The supplier's bill no against its payment
		frappe.db.set_value("Purchase Invoice", bill.name, "bill_no", "_TEST-GL-BILL")
		payment = make_payment(bill, "2033-01-28")
		rows = get_rows(run_report(party_type="Supplier", party=SUPPLIER)[1])
		self.assertEqual([r.against_bill_no for r in rows if r.voucher_no == payment.name], ["_TEST-GL-BILL"])
		rows = get_rows(run_report(party_type="Supplier", party=SUPPLIER, merge_similar_entries=1)[1])
		self.assertEqual([r.against_voucher for r in rows if r.voucher_no == payment.name], ["_TEST-GL-BILL"])

		# Also when the bill itself isn't in the report
		for merge in (0, 1):
			rows = get_rows(run_report(voucher_no=payment.name, merge_similar_entries=merge)[1])
			self.assertNotIn(bill.name, [r.voucher_no for r in rows])
			field = "against_voucher" if merge else "against_bill_no"
			self.assertEqual([r[field] for r in rows if r.party_type == "Supplier"], ["_TEST-GL-BILL"], merge)

	def test_party_grouping(self):
		si = make_invoice(1000, "2033-01-05", sales_person="_Test Sales Person")
		make_payment(si, "2033-01-15")

		data = run_report(party_type="Customer", group_by="Group by Party")[1]
		party = next(d for d in data[0].rows if d.group_value == ("Customer", CUSTOMER))
		self.assertEqual((party.account_manager, party.rows[0].party, party.rows[-1].balance), ("_Test Sales Person 2", CUSTOMER, 0))

		data = run_report(group_by="Group by Account Manager", account_manager="_Test Sales Person 2")[1]
		manager = data[0]
		customer = next(d for d in manager.rows if "rows" in d)
		self.assertEqual((manager.group_value, customer.group_value), ("_Test Sales Person 2", ("Customer", CUSTOMER)))
		self.assertEqual((manager.rows[0].account, customer.rows[0].account_manager), ("'Opening'", "_Test Sales Person 2"))
		self.assertIn("account_manager", [c["fieldname"] for c in run_report(group_by="Group by Account Manager", account_manager="_Test Sales Person 2")[0]])

		columns, data = run_report(group_by="Group by Sales Person", sales_person="_Test Sales Person")
		sales_person = data[0]
		self.assertEqual(sales_person.group_value, "_Test Sales Person")
		# Only the invoice has a sales team, and no opening or closing rows
		self.assertEqual([r.voucher_no for r in sales_person.rows[0].rows], [si.name, None])
		self.assertIn("sales_person", [c["fieldname"] for c in columns])

		# Without a sales person, account manager or party type: everyone's
		for group_by, group_value in [
			("Group by Sales Person", "_Test Sales Person"),
			("Group by Account Manager", "_Test Sales Person 2"),
			("Group by Party", ("Customer", CUSTOMER)),
		]:
			data = run_report(group_by=group_by)[1]
			self.assertIn(group_value, [d.get("group_value") for d in data[0].rows], group_by)

		data = run_report(group_by="Group by Voucher", party_type="Customer", party=CUSTOMER)[1]
		voucher = next(d for d in data[0].rows if d.group_value == ("Sales Invoice", si.name))
		self.assertEqual([r.account for r in voucher.rows], ["Debtors - _TC", "'Total'"])

	def test_voucher_filter_methods(self):
		si = make_invoice(1000, "2033-01-05")
		pe = make_payment(si, "2033-01-15")

		for method, expected in [
			("Posted By Voucher", {si.name}),
			# The invoice's own entries aren't against it
			("Posted Against Voucher", {pe.name}),
			("Posted By and Against Voucher", {si.name, pe.name}),
		]:
			rows = get_rows(run_report(voucher_no=si.name, voucher_filter_method=method)[1])
			self.assertEqual({r.voucher_no for r in rows if r.voucher_no}, expected, method)

		# Other filters still apply
		rows = get_rows(run_report(voucher_no=si.name, voucher_filter_method="Posted By and Against Voucher", to_date="2033-01-10")[1])
		self.assertEqual({r.voucher_no for r in rows if r.voucher_no}, {si.name})
		rows = get_rows(run_report(voucher_no=si.name, voucher_filter_method="Posted By and Against Voucher", from_date="2033-01-10")[1])
		self.assertEqual({r.voucher_no for r in rows if r.voucher_no}, {pe.name})
		rows = get_rows(run_report(voucher_no=si.name, voucher_filter_method="Posted By and Against Voucher", company="_Test Company 1")[1])
		self.assertEqual({r.voucher_no for r in rows if r.voucher_no}, set())
		rows = get_rows(run_report(voucher_no=si.name, voucher_filter_method="Posted By and Against Voucher", account="Debtors - _TC")[1])
		self.assertEqual({r.account for r in rows if r.voucher_no}, {"Debtors - _TC"})

		# A voucher needs no dates: all its entries, also those dated after today
		rows = get_rows(run_report(voucher_no=si.name, voucher_filter_method="Posted By and Against Voucher", from_date=None,
			to_date=None)[1])
		self.assertEqual({r.voucher_no for r in rows if r.voucher_no}, {si.name, pe.name})
		self.assertRaises(frappe.ValidationError, run_report, from_date=None)

	def test_invoice_details(self):
		si = make_invoice(1000, "2033-01-05", po_no="_TEST-GL-PO")
		with patch("erpnext.accounts.report.general_ledger.general_ledger.get_additional_sales_invoice_no_fields", return_value=["po_no"]):
			rows = get_rows(run_report(voucher_no=si.name, show_items=1)[1])

		row = next(r for r in rows if r.account == "Debtors - _TC")
		self.assertEqual((row.po_no, row.reference_no), ("_TEST-GL-PO", "_TEST-GL-PO"))
		self.assertEqual([(d.item_code, d.qty, d.net_amount) for d in row.invoice_items], [("_Test Item", 1, 1000)])

	def test_settings(self):
		post(BANK, INCOME, 500, "2032-12-15")
		post(BANK, INCOME, 100, "2033-01-10")

		with self.change_ledger_settings(no_total_row_general_ledger=1, no_opening_total_general_ledger=1):
			rows = get_rows(run_report(account=BANK)[1])
		self.assertEqual([r.account for r in rows], ["'Opening'", BANK, "'Closing'"])
		# Opening and closing show their balance, the debits and credits only of the period
		self.assertEqual([(r.debit, r.balance) for r in rows], [(0, 500), (100, 600), (100, 600)])

	def test_period_closing_entries(self):
		post(BANK, INCOME, 500, "2032-06-15")
		post(BANK, INCOME, 100, "2033-01-10")
		pcv = frappe.get_doc({
			"doctype": "Period Closing Voucher", "company": "_Test Company", "fiscal_year": "_Test Fiscal Year 2032",
			"posting_date": "2032-12-31", "closing_account_head": RESERVES, "cost_center": "_Test Cost Center - _TC",
			"remarks": "test",
		}).insert()
		pcv.submit()

		def opening_and_closing(**filters):
			rows = get_rows(run_report(**filters)[1])
			return [(r.account, r.debit, r.credit) for r in rows if r.account in ("'Opening'", "'Closing'")]

		# Included by default: earlier years' P&L is closed into reserves
		for value in [0, None]:
			with self.subTest(exclude_period_closing_entry=value):
				self.assertEqual(opening_and_closing(account=INCOME, exclude_period_closing_entry=value),
					[("'Opening'", 500, 500), ("'Closing'", 500, 600)])
				self.assertEqual(opening_and_closing(account=RESERVES, exclude_period_closing_entry=value),
					[("'Opening'", 0, 500), ("'Closing'", 0, 500)])

		# Excluded: no closing entries, and P&L starts from the fiscal year start
		self.assertEqual(opening_and_closing(account=INCOME, exclude_period_closing_entry=1),
			[("'Opening'", 0, 0), ("'Closing'", 0, 100)])
		self.assertEqual(opening_and_closing(account=RESERVES, exclude_period_closing_entry=1), [])
		# Balance sheet accounts keep their earlier years
		self.assertEqual(opening_and_closing(account=BANK, exclude_period_closing_entry=1),
			[("'Opening'", 500, 0), ("'Closing'", 600, 0)])

		# From Date in the closed year: P&L from that year's start, closing entry left out of the period
		rows = get_rows(run_report(account=INCOME, from_date="2032-12-01", exclude_period_closing_entry=1)[1])
		self.assertEqual([(r.account, r.debit, r.credit) for r in rows if r.account in ("'Opening'", "'Closing'")],
			[("'Opening'", 0, 500), ("'Closing'", 0, 600)])
		self.assertNotIn(pcv.name, [r.voucher_no for r in rows])
		rows = get_rows(run_report(account=INCOME, from_date="2032-12-01")[1])
		self.assertIn(pcv.name, [r.voucher_no for r in rows])

	def test_period_closing_entries_fiscal_year_start(self):
		post(BANK, INCOME, 500, "2032-06-15")
		post(BANK, INCOME, 100, "2032-07-10")

		# Test fiscal years are calendar years: P&L is read from 1 January
		filters = {"account": INCOME, "from_date": "2032-08-01", "to_date": "2032-08-31", "exclude_period_closing_entry": 1}
		opening = get_rows(run_report(**filters)[1])[0]
		self.assertEqual((opening.account, opening.credit), ("'Opening'", 600))

		# A July to June fiscal year leaves out the previous year's June
		fiscal_year = ("_Test Fiscal Year 2032-33", getdate("2032-07-01"), getdate("2033-06-30"))
		with patch("erpnext.accounts.report.general_ledger.general_ledger.get_fiscal_year", return_value=fiscal_year):
			opening = get_rows(run_report(**filters)[1])[0]
		self.assertEqual((opening.account, opening.credit), ("'Opening'", 100))

		# Only excluding closing entries needs a fiscal year
		with patch("erpnext.accounts.report.general_ledger.general_ledger.get_fiscal_year", side_effect=FiscalYearError):
			opening = get_rows(run_report(**{**filters, "exclude_period_closing_entry": 0})[1])[0]
			self.assertRaises(FiscalYearError, run_report, **filters)
		self.assertEqual((opening.account, opening.credit), ("'Opening'", 600))

	def change_ledger_settings(self, **values):
		from contextlib import contextmanager

		@contextmanager
		def change():
			old = {k: frappe.db.get_single_value("Accounts Settings", k) for k in values}
			frappe.db.set_single_value("Accounts Settings", values)
			frappe.clear_document_cache("Accounts Settings", "Accounts Settings")
			try:
				yield
			finally:
				frappe.db.set_single_value("Accounts Settings", old)
				frappe.clear_document_cache("Accounts Settings", "Accounts Settings")

		return change()


def post(debit_account, credit_account, amount, posting_date, cost_center=None, project=None):
	return make_journal_entry(debit_account, credit_account, amount, cost_center=cost_center, posting_date=posting_date,
		project=project, submit=True).name


def make_account_group(group_name, rows):
	return frappe.get_doc({
		"doctype": "Account Group", "group_name": group_name, "company": "_Test Company", "report_type": "Balance Sheet",
		"root_type": "Asset", "group_level": "Sub Group", "rows": rows,
	}).insert().name


def make_invoice(rate, posting_date, sales_person=None, **values):
	from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

	si = create_sales_invoice(customer=CUSTOMER, rate=rate, qty=1, posting_date=posting_date, do_not_save=1)
	if sales_person:
		si.append("sales_team", {"sales_person": sales_person, "allocated_percentage": 100})
	si.update(values)
	si.insert()
	si.submit()
	return si


def make_bill(rate, posting_date):
	from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice

	pi = make_purchase_invoice(supplier=SUPPLIER, qty=1, rate=rate, posting_date=posting_date, update_stock=0,
		item_code="_Test Non Stock Item", do_not_save=1)
	pi.set_posting_time = 1
	pi.insert()
	pi.submit()
	return pi


def make_payment(invoice, posting_date):
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	pe = get_payment_entry(invoice.doctype, invoice.name, bank_account="_Test Bank - _TC")
	pe.posting_date = posting_date
	pe.reference_no = f"_TEST-GL-{invoice.name}"
	pe.reference_date = posting_date
	pe.insert()
	pe.submit()
	return pe


def run_report(**filters):
	return execute(frappe._dict({"company": "_Test Company", "from_date": FROM_DATE, "to_date": TO_DATE, **filters}))


def get_rows(data):
	# Leaf rows of the grouped report, with group rows and their total rows
	rows = []
	for d in data or []:
		if "rows" in d:
			rows += get_rows(d.rows)
		else:
			rows.append(d)
	return rows
