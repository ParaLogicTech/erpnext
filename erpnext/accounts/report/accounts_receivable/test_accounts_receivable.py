import frappe
from frappe.desk.query_report import run
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_days, flt, getdate, today

from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport, execute
from erpnext.tests.utils import apply_branch_user_permissions, make_branch_dimension, make_restricted_user

test_dependencies = ["Project"]


class TestAccountsReceivable(IntegrationTestCase):
	def test_accounts_receivable(self):
		filters = {
			"company": "_Test Company 2",
			"customer": "_Test Customer 2",
			"report_date": today(),
			"ageing_range": "30,60,90,120",
		}

		# one row per invoice, with the whole amount outstanding
		name = make_sales_invoice()
		row = get_invoice_row(filters, name)
		self.assertEqual([row.invoiced_amount, row.paid_amount, row.return_amount, row.outstanding_amount],
			[100, 0, 0, 100])
		self.assertEqual(row.range1, 100)

		make_payment(name, 40)
		row = get_invoice_row(filters, name)
		self.assertEqual([row.invoiced_amount, row.paid_amount, row.return_amount, row.outstanding_amount],
			[100, 40, 0, 60])

		# a credit note for the whole invoice leaves the payment as a credit
		make_credit_note(name)
		row = get_invoice_row(filters, name)
		self.assertEqual([row.invoiced_amount, row.paid_amount, row.return_amount, row.outstanding_amount],
			[100, 40, 100, -40])


def get_invoice_row(filters, name):
	data = execute(dict(filters))[1]
	return next(frappe._dict(d) for d in data if d.get("voucher_no") == name)


def make_sales_invoice():
	frappe.set_user("Administrator")

	si = create_sales_invoice(company="_Test Company 2",
		customer="_Test Customer 2",
		currency="EUR",
		warehouse="Stores - _TC2",
		debit_to="Debtors - _TC2",
		income_account="Sales - _TC2",
		expense_account="Cost of Goods Sold - _TC2",
		cost_center="Main - _TC2",
		do_not_save=1)

	si.append("payment_schedule", dict(due_date=add_days(today(), 30), invoice_portion=30.00, payment_amount=30))
	si.append("payment_schedule", dict(due_date=add_days(today(), 60), invoice_portion=50.00, payment_amount=50))
	si.append("payment_schedule", dict(due_date=add_days(today(), 90), invoice_portion=20.00, payment_amount=20))

	si.submit()

	return si.name


def make_payment(docname, amount):
	pe = get_payment_entry("Sales Invoice", docname, bank_account="Cash - _TC2")
	pe.paid_amount = pe.received_amount = amount
	pe.references[0].allocated_amount = amount
	pe.insert()
	pe.submit()


def make_credit_note(docname):
	create_sales_invoice(company="_Test Company 2",
		customer="_Test Customer 2",
		currency="EUR",
		qty=-1,
		warehouse="Stores - _TC2",
		debit_to="Debtors - _TC2",
		income_account="Sales - _TC2",
		expense_account="Cost of Goods Sold - _TC2",
		cost_center="Main - _TC2",
		is_return=1,
		return_against=docname)


# No other GL Entries are for this customer
CUSTOMER = "_Test AR Customer"
REPORT_DATE = "2025-06-30"
BRANCH = "_Test AR Branch"
OTHER_BRANCH = "_Test AR Branch 2"


class TestAccountsReceivableReport(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_branch_dimension(cls, (BRANCH, OTHER_BRANCH))
		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc({
				"doctype": "Customer", "customer_name": CUSTOMER, "customer_group": "_Test Customer Group",
				"territory": "_Test Territory", "tax_id": "AR-TAX-1", "account_manager": "_Test Sales Person",
			}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_accounts_receivable_report")
		self.addCleanup(frappe.db.rollback, save_point="before_test_accounts_receivable_report")

	def test_outstanding_and_ageing(self):
		si = make_invoice(1000, "2025-01-10")
		pay(si, 300, "2025-02-01")
		create_sales_invoice(customer=CUSTOMER, posting_date="2025-02-15", qty=-1, rate=100, is_return=1, return_against=si.name)
		advance = pay(None, 50, "2025-03-01")
		# A payment after the report date is post-dated
		pay(si, 200, "2025-07-10")

		rows = get_rows()
		row = rows[si.name]
		self.assertEqual((row.invoiced_amount, row.paid_amount, row.return_amount, row.outstanding_amount), (1000, 300, 100, 600))
		self.assertEqual((row.age, row.range1, row.range5), (171, 0, 600))
		self.assertEqual((row["pdc/lc_amount"], row.remaining_balance), (200, 400))
		# The invoice's territory, else the customer's
		self.assertEqual((row.party, row.party_name, row.customer_group, row.territory, row.account_manager),
			(CUSTOMER, CUSTOMER, "_Test Customer Group", si.territory, "_Test Sales Person"))
		self.assertEqual(rows[advance.name].outstanding_amount, -50)
		self.assertEqual(list(rows.values())[-1].cumulative_outstanding, 550)

		# As of an earlier date
		row = get_rows(report_date="2025-01-31")[si.name]
		self.assertEqual((row.outstanding_amount, row.age, row.range1), (1000, 21, 1000))

		# By due date, not due yet: no ageing buckets
		si = make_invoice(100, "2025-06-20", due_date="2025-07-20")
		row = get_rows(ageing_based_on="Due Date")[si.name]
		self.assertEqual((row.due_date, [row[f"range{i}"] for i in range(1, 6)]), (getdate("2025-07-20"), [0] * 5))

	def test_filters(self):
		si = make_invoice(100, "2025-01-10", project="_Test Project", sales_person="_Test Sales Person 1")
		other = make_invoice(200, "2025-01-10")

		for filters, expected in [
			({"project": "_Test Project"}, [si.name]),
			({"sales_person": "_Test Sales Person 1"}, [si.name]),
			({"has_item": "_Test Item Home Desktop 100"}, []),
			({"customer_group": "_Test Customer Group"}, [si.name, other.name]),
			({"territory": "_Test Territory"}, [si.name, other.name]),
			({"account_manager": "_Test Sales Person"}, [si.name, other.name]),
			({"payment_terms_template": "_Test Payment Term Template"}, []),
		]:
			self.assertCountEqual(list(get_rows(**filters)), expected, filters)

		self.assertEqual(get_rows(project="_Test Project")[si.name].project, "_Test Project")

		# Receivable entries only have a cost center with "Allow Cost Center in Entry of Balance Sheet Account"
		self.assertEqual(list(get_rows(cost_center="_Test Cost Center 2 - _TC")), [])
		frappe.db.set_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account", 1)
		cost_center_si = make_invoice(100, "2025-01-11", cost_center="_Test Cost Center 2 - _TC")
		self.assertEqual(list(get_rows(cost_center="_Test Cost Center 2 - _TC")), [cost_center_si.name])
		self.assertEqual(get_rows()[si.name].sales_person, "_Test Sales Person 1")

	def test_project_of_payment_entry(self):
		# Its receivable entry has none
		advance = make_advance(50, "2025-02-01", project="_Test Project")
		pay(None, 30, "2025-02-02")

		rows = get_rows(project="_Test Project")
		self.assertEqual(list(rows), [advance.name])
		self.assertEqual((rows[advance.name].project, rows[advance.name].outstanding_amount), ("_Test Project", -50))

	@change_settings("Accounts Settings", {"allow_project_in_entry_of_bs_account": 1})
	def test_project_rows_match_unfiltered(self):
		# The setting keeps the journal entry's project on its receivable entry
		si = make_invoice(1000, "2025-01-10", project="_Test Project")
		pay(si, 300, "2025-02-01")
		make_invoice(200, "2025-01-12")
		advance = make_advance(200, "2025-02-02", project="_Test Project")
		# Later reconciled with an invoice outside the project
		reconcile(advance, make_invoice(500, "2025-03-01"))
		jv = make_journal_entry("2025-03-05", [{"credit_in_account_currency": 100, "project": "_Test Project"}])

		for report_date, expected in [
			("2025-02-15", {si.name: 700, advance.name: -200}),
			(REPORT_DATE, {si.name: 700, jv.name: -100}),
		]:
			rows = get_rows(project="_Test Project", report_date=report_date)
			self.assertEqual({name: row.outstanding_amount for name, row in rows.items()}, expected)

			unfiltered = {
				name: row for name, row in get_rows(report_date=report_date).items() if row.project == "_Test Project"
			}
			for row in [*rows.values(), *unfiltered.values()]:
				del row["cumulative_outstanding"]
			self.assertEqual(rows, unfiltered)

	def test_sales_person_of_unallocated_amount(self):
		# Not the sales person of the invoice the payment partly pays
		si = make_invoice(500, "2025-01-11", sales_person="_Test Sales Person 1")
		pe = get_payment_entry("Sales Invoice", si.name, bank_account="_Test Bank - _TC")
		pe.update({
			"posting_date": "2025-02-02", "reference_no": "_TEST-AR-UNALLOCATED", "reference_date": "2025-02-02",
			"paid_amount": 700, "received_amount": 700,
		})
		pe.references[0].allocated_amount = 500
		pe.insert()
		pe.submit()

		self.assertEqual(get_rows()[pe.name].sales_person, "")
		self.assertEqual(list(get_rows(sales_person="_Test Sales Person 1")), [])

	def test_user_permissions(self):
		# Receivable entries only have a cost center with "Allow Cost Center in Entry of Balance Sheet Account"
		frappe.db.set_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account", 1)
		si = make_invoice(100, "2025-01-10", cost_center="_Test Cost Center - _TC")
		other = make_invoice(200, "2025-01-10", cost_center="_Test Cost Center 2 - _TC")
		self.assertCountEqual(list(get_rows()), [si.name, other.name])

		# A payment from the other cost center still counts against the invoice, but isn't a row of its own
		pay(other, 50, "2025-02-01")

		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center 2 - _TC")
		rows = get_rows()
		self.assertEqual(list(rows), [other.name])
		self.assertEqual(rows[other.name].outstanding_amount, 150)

	def test_unallocated_amount_by_cost_center(self):
		frappe.db.set_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account", 1)
		si = make_invoice(1000, "2025-01-10", cost_center="_Test Cost Center 2 - _TC")
		other = make_invoice(500, "2025-01-10", cost_center="_Test Cost Center - _TC")
		# A receipt against invoices of two cost centers, with 100 left unallocated without a cost center
		jv = frappe.get_doc({"doctype": "Journal Entry", "company": "_Test Company", "posting_date": "2025-02-01", "accounts": [
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "credit_in_account_currency": 300,
				"reference_type": "Sales Invoice", "reference_name": si.name, "cost_center": "_Test Cost Center 2 - _TC"},
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "credit_in_account_currency": 200,
				"reference_type": "Sales Invoice", "reference_name": other.name, "cost_center": "_Test Cost Center - _TC"},
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "credit_in_account_currency": 100},
			{"account": "_Test Bank - _TC", "debit_in_account_currency": 600, "cost_center": "_Test Cost Center - _TC"},
		]}).insert()
		jv.submit()

		rows = get_rows()
		self.assertEqual({d: rows[d].outstanding_amount for d in rows}, {si.name: 700, other.name: 300, jv.name: -100})

		# Filtered by cost center, the unallocated amount has none, so it counts under neither
		for cost_center, invoice, outstanding in [("_Test Cost Center 2 - _TC", si, 700), ("_Test Cost Center - _TC", other, 300)]:
			rows = get_rows(cost_center=cost_center)
			self.assertEqual({d: rows[d].outstanding_amount for d in rows}, {invoice.name: outstanding}, cost_center)

		# A refund of part of it, from a cost center, follows the unallocated amount
		refund = frappe.get_doc({"doctype": "Journal Entry", "company": "_Test Company", "posting_date": "2025-02-05", "accounts": [
			{"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "debit_in_account_currency": 40,
				"reference_type": "Journal Entry", "reference_name": jv.name, "cost_center": "_Test Cost Center 2 - _TC"},
			{"account": "_Test Bank - _TC", "credit_in_account_currency": 40, "cost_center": "_Test Cost Center 2 - _TC"},
		]}).insert()
		refund.submit()
		self.assertEqual(get_rows()[jv.name].outstanding_amount, -60)
		self.assertNotIn(jv.name, get_rows(cost_center="_Test Cost Center 2 - _TC"))

	def test_branch_user_permissions(self):
		apply_branch_user_permissions(self)
		si = make_invoice(100, "2025-01-10", branch=BRANCH)
		other = make_invoice(200, "2025-01-10", branch=OTHER_BRANCH)
		# A payment from the other branch still counts against the invoice, but isn't a row of its own
		make_journal_entry("2025-02-01", [
			{"credit_in_account_currency": 50, "reference_type": "Sales Invoice", "reference_name": other.name},
		], branch=BRANCH)
		self.assertCountEqual(list(get_rows()), [si.name, other.name])

		make_restricted_user(self, ["Accounts User"], "Branch", OTHER_BRANCH)
		rows = get_rows()
		self.assertEqual(list(rows), [other.name])
		self.assertEqual(rows[other.name].outstanding_amount, 150)

	def test_accounts_user_can_open_branch_and_territory(self):
		si = make_invoice(100, "2025-01-10", branch=BRANCH)
		row = get_rows()[si.name]
		self.assertTrue(row.branch and row.territory)

		make_restricted_user(self, ["Accounts User"])
		result = run("Accounts Receivable", {"company": si.company, "customer": si.customer, "report_date": "2025-03-01"})["result"]
		self.assertIn(si.name, [d.get("voucher_no") for d in result if isinstance(d, dict)])

	def test_branch_filter_follows_invoice(self):
		si = make_invoice(1000, "2025-01-10", branch=BRANCH)
		other = make_invoice(500, "2025-01-10", branch=OTHER_BRANCH)
		# A receipt against invoices of both branches, with 100 left unallocated without a branch
		jv = make_journal_entry("2025-02-01", [
			{"credit_in_account_currency": 300, "reference_type": "Sales Invoice", "reference_name": si.name, "branch": BRANCH},
			{"credit_in_account_currency": 200, "reference_type": "Sales Invoice", "reference_name": other.name,
				"branch": OTHER_BRANCH},
			{"credit_in_account_currency": 100},
		])
		# A payment from the other branch, and an unallocated payment of the branch
		make_journal_entry("2025-02-02", [
			{"credit_in_account_currency": 50, "reference_type": "Sales Invoice", "reference_name": si.name},
		], branch=OTHER_BRANCH)
		advance = make_journal_entry("2025-02-03", [{"credit_in_account_currency": 70}], branch=BRANCH)

		rows = get_rows()
		self.assertEqual({d: rows[d].outstanding_amount for d in rows},
			{si.name: 650, other.name: 300, jv.name: -100, advance.name: -70})

		# The unallocated amount without a branch counts under neither
		for branch, outstanding in [(BRANCH, {si.name: 650, advance.name: -70}), (OTHER_BRANCH, {other.name: 300})]:
			rows = get_rows(branch=branch)
			self.assertEqual({d: rows[d].outstanding_amount for d in rows}, outstanding, branch)

		# A refund of part of it, from a branch, follows the unallocated amount
		make_journal_entry("2025-02-05", [
			{"debit_in_account_currency": 40, "reference_type": "Journal Entry", "reference_name": jv.name},
		], branch=OTHER_BRANCH)
		self.assertEqual(get_rows()[jv.name].outstanding_amount, -60)
		self.assertNotIn(jv.name, get_rows(branch=OTHER_BRANCH))

	def test_branch_filter(self):
		# Branch is only on GL Entries when it's an accounting dimension
		report = ReceivablePayableReport({"company": "_Test Company", "report_date": REPORT_DATE, "branch": "_Test AR Branch"})
		report.validate_filters({"party_type": "Customer", "naming_by": ["Selling Settings", "cust_master_name"]})
		self.assertTrue(report.is_in_branch(frappe._dict(branch="_Test AR Branch")))
		self.assertFalse(report.is_in_branch(frappe._dict(branch=None)))
		# Not a branch whose name contains this one
		self.assertFalse(report.is_in_branch(frappe._dict(branch="_Test AR")))

	def test_grouping(self):
		customer = frappe.get_doc("Customer", CUSTOMER)
		customer.payment_terms = "_Test Payment Term Template"
		customer.append("credit_limits", {"company": "_Test Company", "credit_limit": 5000})
		customer.save()
		si = make_invoice(100, "2025-01-10")
		make_invoice(50, "2025-02-10")

		group = get_data(group_by="Group by Customer")[0].rows[0]
		self.assertEqual((group.group_field, group.group_value, [d["voucher_no"] for d in group.rows][0]), ("party", CUSTOMER, si.name))
		total = frappe._dict(group.totals)
		self.assertEqual((total.outstanding_amount, total.party, total.party_name, total.currency, total.customer_group),
			(150, CUSTOMER, CUSTOMER, "INR", "_Test Customer Group"))
		# The party's details for the print, on the group
		self.assertEqual((group.party, group.tax_id, group.payment_terms, group.credit_limit),
			(CUSTOMER, "AR-TAX-1", "_Test Payment Term Template", 5000))

		# With a second level the customer's rows are groups, and its total still gets the party's details
		group = get_data(group_by="Group by Customer", group_by_2="Group by Territory")[0].rows[0]
		total = frappe._dict(group.totals)
		self.assertEqual((group.rows[0].get("_isGroup"), total.party_name, total.currency), (1, CUSTOMER, "INR"))

	def test_date_range_totals(self):
		make_invoice(100, "2025-01-10")
		within = make_invoice(200, "2025-03-10")
		make_invoice(400, "2025-05-10")
		# A Journal Entry has no due date
		jv = pay(None, -30, "2025-03-15")

		for ageing_based_on in ("Posting Date", "Due Date"):
			with self.subTest(ageing_based_on):
				self.check_date_range_totals(ageing_based_on, within, jv)

	def check_date_range_totals(self, ageing_based_on, within, jv):
		data = get_data(from_date="2025-02-01", to_date="2025-04-30", ageing_based_on=ageing_based_on)
		self.assertEqual([d.get("voucher_no") for d in data if d.get("voucher_no")], [within.name, jv.name])
		# Totals before, between and after the dates
		totals = [d.get("outstanding_amount") for d in data if d and not d.get("voucher_no")]
		self.assertEqual(sorted(totals), [100, 230, 400])

	def test_delivery_notes(self):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice
		from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_item("_Test AR Item", {"is_stock_item": 1})
		make_stock_entry(item_code="_Test AR Item", target="_Test Warehouse - _TC", qty=5, basic_rate=100, posting_date="2025-01-01")
		dn = create_delivery_note(item_code="_Test AR Item", customer=CUSTOMER, qty=1, posting_date="2025-01-05")
		si = make_sales_invoice(dn.name)
		si.update({"posting_date": "2025-01-10", "set_posting_time": 1})
		si.insert()
		si.submit()
		self.assertEqual(get_rows()[si.name].delivery_note, dn.name)

	def test_supplier_invoices(self):
		from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
		from erpnext.accounts.report.accounts_payable.accounts_payable import execute as execute_payable

		supplier = frappe.get_doc({"doctype": "Supplier", "supplier_name": "_Test AR Supplier", "supplier_group": "_Test Supplier Group"}).insert()
		pi = make_purchase_invoice(supplier=supplier.name, qty=1, rate=500, posting_date="2025-01-10", do_not_save=1)
		pi.update({"set_posting_time": 1, "bill_no": "AR-BILL-1", "bill_date": "2024-12-31"})
		pi.insert()
		pi.submit()

		filters = {"company": "_Test Company", "supplier": supplier.name, "report_date": REPORT_DATE, "ageing_range": "30, 60, 90, 120"}
		rows = {d["voucher_no"]: frappe._dict(d) for d in execute_payable({**filters, "ageing_based_on": "Supplier Invoice Date"})[1]}
		row = rows[pi.name]
		self.assertEqual((row.outstanding_amount, row.bill_no, row.bill_date, row.supplier_group, row.party_name),
			(500, "AR-BILL-1", getdate("2024-12-31"), "_Test Supplier Group", supplier.name))
		self.assertEqual(row.age, 181)

	def test_employee_advance(self):
		from erpnext.hr.doctype.employee_advance.employee_advance import make_bank_entry
		from erpnext.hr.report.employees_receivable.employees_receivable import execute as execute_employees

		advance = frappe.get_doc({
			"doctype": "Employee Advance", "employee": "_T-Employee-00001", "company": "_Test Company", "purpose": "_Test AR advance",
			"advance_amount": 700, "posting_date": "2025-01-10", "advance_account": "_Test Employee Advance - _TC",
		}).insert()
		advance.submit()
		jv = frappe.get_doc(make_bank_entry("Employee Advance", advance.name))
		jv.update({"posting_date": "2025-01-12", "cheque_no": "AR-1", "cheque_date": "2025-01-12"})
		jv.submit()

		data = execute_employees({"company": "_Test Company", "employee": "_T-Employee-00001", "report_date": REPORT_DATE,
			"ageing_range": "30, 60, 90, 120"})[1]
		row = next(frappe._dict(d) for d in data if d.get("voucher_no") == advance.name)
		self.assertEqual((row.voucher_type, row.invoiced_amount, row.paid_amount, row.outstanding_amount, row.remarks),
			("Employee Advance", 700, 0, 700, "_Test AR advance"))


def make_invoice(amount, posting_date, due_date=None, sales_person=None, **args):
	si = create_sales_invoice(customer=CUSTOMER, rate=amount, posting_date=posting_date, do_not_save=1, **args)
	if args.get("project"):
		si.project = args["project"]
	if args.get("cost_center"):
		si.cost_center = args["cost_center"]
	if args.get("branch"):
		si.branch = args["branch"]
	if due_date:
		si.due_date = due_date
		si.payment_schedule = []
	if sales_person:
		si.append("sales_team", {"sales_person": sales_person, "allocated_percentage": 100})
	si.insert()
	si.submit()
	return si


def pay(invoice, amount, posting_date):
	from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry

	jv = make_journal_entry("Debtors - _TC", "_Test Bank - _TC", -amount, posting_date=posting_date, save=False)
	jv.multi_currency = 0
	jv.accounts[0].update({"party_type": "Customer", "party": CUSTOMER})
	if invoice:
		jv.accounts[0].update({"reference_type": "Sales Invoice", "reference_name": invoice.name})
	jv.submit()
	return jv


def make_advance(amount, posting_date, project=None):
	pe = frappe.get_doc({
		"doctype": "Payment Entry", "payment_type": "Receive", "company": "_Test Company", "posting_date": posting_date,
		"party_type": "Customer", "party": CUSTOMER, "paid_from": "Debtors - _TC", "paid_to": "_Test Bank - _TC",
		"paid_amount": amount, "received_amount": amount, "reference_no": "_TEST-AR-ADVANCE", "reference_date": posting_date,
		"project": project,
	}).insert()
	pe.submit()
	return pe


def reconcile(payment, invoice):
	from erpnext.accounts.doctype.payment_reconciliation.test_payment_reconciliation import make_reconciliation_tool

	tool = make_reconciliation_tool(CUSTOMER)
	tool.get_unreconciled_entries()
	tool.allocate_entries({
		"payments": [d.as_dict() for d in tool.payments if d.reference_name == payment.name],
		"invoices": [d.as_dict() for d in tool.invoices if d.invoice_number == invoice.name],
	})
	tool.reconcile()


def make_journal_entry(posting_date, party_rows, branch=None):
	"""Receipts or refunds of the customer through the bank, with the bank's line and `branch` (unless the row has
	its own) on every line"""
	jv = frappe.get_doc({"doctype": "Journal Entry", "company": "_Test Company", "posting_date": posting_date})
	for row in party_rows:
		jv.append("accounts", {"account": "Debtors - _TC", "party_type": "Customer", "party": CUSTOMER, "branch": branch, **row})

	bank_amount = sum(flt(row.get("credit_in_account_currency")) - flt(row.get("debit_in_account_currency")) for row in party_rows)
	jv.append("accounts", {
		"account": "_Test Bank - _TC",
		"debit_in_account_currency": max(bank_amount, 0),
		"credit_in_account_currency": max(-bank_amount, 0),
		"branch": branch,
	})
	jv.insert()
	jv.submit()
	return jv


def get_data(**filters):
	return [frappe._dict(d) for d in execute({"company": "_Test Company", "customer": CUSTOMER, "report_date": REPORT_DATE,
		"ageing_range": "30, 60, 90, 120", "ageing_based_on": "Posting Date", **filters})[1]]


def get_rows(**filters):
	return {d.voucher_no: d for d in get_data(**filters) if d.get("voucher_no")}
