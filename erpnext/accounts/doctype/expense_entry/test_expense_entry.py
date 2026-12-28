# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, nowdate

COMPANY = "_Test Company"
PAYABLE_ACCOUNT = "Creditors - _TC"
PAID_FROM_ACCOUNT = "_Test Cash - _TC"
EXPENSE_ACCOUNT = "Office Rent - _TC"
VAT_ACCOUNT = "_Test Account VAT - _TC"
SERVICE_TAX_ACCOUNT = "_Test Account Service Tax - _TC"
SUPPLIER = "_Test Supplier"
OTHER_SUPPLIER = "_Test Supplier 1"


class TestExpenseEntry(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.vat_template = make_item_tax_template("_Test Expense VAT", {VAT_ACCOUNT: 10})
		cls.two_tax_template = make_item_tax_template("_Test Expense VAT and Service Tax", {
			VAT_ACCOUNT: 10,
			SERVICE_TAX_ACCOUNT: 5,
		})

	def setUp(self):
		frappe.db.savepoint("before_test_expense_entry")
		self.addCleanup(frappe.db.rollback, save_point="before_test_expense_entry")

	def test_bill_and_payment_per_row(self):
		bill_date = add_days(nowdate(), -1)
		expense_entry = make_expense_entry([{
			"supplier": SUPPLIER,
			"bill_no": f"BILL-{frappe.generate_hash(length=6)}",
			"bill_date": bill_date,
			"total_amount": 110,
			"item_tax_template": self.vat_template,
		}])
		row = expense_entry.accounts[0]
		self.assertEqual((row.tax_amount, row.expense_amount), (10, 100))
		self.assertEqual((expense_entry.total, expense_entry.total_tax_amount, expense_entry.total_expense_amount), (110, 10, 100))

		expense_entry.submit()

		# The bill: expense and tax debited, the supplier credited, on the bill date
		bill_jv = get_journal_entries(expense_entry)[0]
		self.assertEqual(getdate(bill_jv.posting_date), getdate(bill_date))
		self.assertEqual(bill_jv.bill_no, row.bill_no)
		self.assertEqual(
			sorted((d.account, d.party, d.debit, d.credit) for d in bill_jv.accounts),
			sorted([(EXPENSE_ACCOUNT, None, 100, 0), (VAT_ACCOUNT, None, 10, 0), (PAYABLE_ACCOUNT, SUPPLIER, 0, 110)]),
		)

		# The payment, against the bill
		payment_entry = get_payment_entries(expense_entry)[0]
		self.assertEqual((payment_entry.payment_type, payment_entry.party, payment_entry.paid_amount), ("Pay", SUPPLIER, 110))
		self.assertEqual([(d.reference_name, d.allocated_amount) for d in payment_entry.references], [(bill_jv.name, 110)])

		# Cancelling cancels both
		expense_entry.cancel()
		self.assertEqual(get_journal_entries(expense_entry), [])
		self.assertEqual(get_payment_entries(expense_entry), [])

	def test_payment_without_supplier(self):
		expense_entry = make_expense_entry([{"total_amount": 220, "item_tax_template": self.vat_template}], payable_account=None)
		expense_entry.submit()

		journal_entries = get_journal_entries(expense_entry)
		self.assertEqual(len(journal_entries), 1)
		self.assertEqual(
			sorted((d.account, d.debit, d.credit) for d in journal_entries[0].accounts),
			sorted([(EXPENSE_ACCOUNT, 200, 0), (VAT_ACCOUNT, 20, 0), (PAID_FROM_ACCOUNT, 0, 220)]),
		)
		self.assertEqual(get_payment_entries(expense_entry), [])

	def test_single_entry_on_transaction_date(self):
		expense_entry = make_expense_entry([
			{"supplier": SUPPLIER, "total_amount": 100, "bill_date": add_days(nowdate(), -2)},
			{"supplier": SUPPLIER, "total_amount": 50},
			{"supplier": OTHER_SUPPLIER, "total_amount": 30},
		], posting_method="Single Entry on Transaction Date")
		expense_entry.submit()

		# One bill for all rows, on the transaction date, and a payment per supplier
		journal_entries = get_journal_entries(expense_entry)
		self.assertEqual(len(journal_entries), 1)
		self.assertEqual(getdate(journal_entries[0].posting_date), getdate())
		self.assertEqual(
			sorted((d.party, d.credit) for d in journal_entries[0].accounts if d.party),
			sorted([(SUPPLIER, 100), (SUPPLIER, 50), (OTHER_SUPPLIER, 30)]),
		)
		self.assertEqual(
			sorted((d.party, d.paid_amount) for d in get_payment_entries(expense_entry)),
			sorted([(SUPPLIER, 150), (OTHER_SUPPLIER, 30)]),
		)

		# A row without a supplier can't be accrued in a single entry
		expense_entry = make_expense_entry([{"total_amount": 100}], posting_method="Single Entry on Transaction Date", submit=False)
		self.assertRaises(frappe.ValidationError, expense_entry.submit)

	def test_bill_without_payment(self):
		expense_entry = make_expense_entry([{"supplier": SUPPLIER, "total_amount": 75}], paid_from_account=None)
		expense_entry.submit()
		self.assertEqual(len(get_journal_entries(expense_entry)), 1)
		self.assertEqual(get_payment_entries(expense_entry), [])

	def test_two_tax_accounts(self):
		expense_entry = make_expense_entry([{"total_amount": 115, "item_tax_template": self.two_tax_template}], payable_account=None)
		row = expense_entry.accounts[0]
		self.assertEqual(row.tax_amount, 15.93)
		self.assertEqual(row.expense_amount, 99.07)

		expense_entry.submit()

		# Each tax account gets its share, and the entry balances
		accounts = {d.account: (d.debit, d.credit) for d in get_journal_entries(expense_entry)[0].accounts}
		self.assertEqual(accounts[VAT_ACCOUNT], (10.45, 0))
		self.assertEqual(accounts[SERVICE_TAX_ACCOUNT], (5.48, 0))
		self.assertEqual(accounts[PAID_FROM_ACCOUNT], (0, 115))

	def test_expense_entry_validations(self):
		for args in (
			{"payable_account": "Debtors - _TC"},
			{"paid_from_account": "Sales - _TC"},
			{"payable_account": None},
		):
			self.assertRaises(frappe.ValidationError, make_expense_entry, [{"supplier": SUPPLIER, "total_amount": 10}], **args)

		self.assertRaises(frappe.ValidationError, make_expense_entry, [{"total_amount": 10}], paid_from_account=None)
		self.assertRaises(frappe.ValidationError, make_expense_entry, [{"supplier": SUPPLIER, "total_amount": 0}])

		# The same bill no for the same supplier
		bill_no = f"BILL-{frappe.generate_hash(length=6)}"
		submitted = make_expense_entry([{"supplier": SUPPLIER, "total_amount": 10, "bill_no": bill_no}], submit=True)
		self.assertRaises(frappe.ValidationError, make_expense_entry, [{"supplier": SUPPLIER, "total_amount": 10, "bill_no": bill_no}])
		# The submitted entry isn't a duplicate of itself
		submitted.check_duplicate_bill_no()
		make_expense_entry([{"supplier": OTHER_SUPPLIER, "total_amount": 10, "bill_no": bill_no}])

		# A supplier on the Expense Entry applies to every row
		expense_entry = make_expense_entry([{"total_amount": 10}, {"total_amount": 20}], supplier=SUPPLIER)
		self.assertEqual([d.supplier for d in expense_entry.accounts], [SUPPLIER, SUPPLIER])


def make_expense_entry(rows, submit=False, **args):
	expense_entry = frappe.new_doc("Expense Entry")
	expense_entry.update({
		"company": COMPANY,
		"transaction_date": nowdate(),
		"payable_account": PAYABLE_ACCOUNT,
		"paid_from_account": PAID_FROM_ACCOUNT,
		"mode_of_payment": "Cash",
		"posting_method": "Multiple Entries on Bill Date",
		**args,
	})
	for row in rows:
		expense_entry.append("accounts", {"expense_account": EXPENSE_ACCOUNT, "cost_center": "_Test Cost Center - _TC", **row})

	expense_entry.insert()
	if submit:
		expense_entry.submit()

	return expense_entry


def make_item_tax_template(title, rates):
	name = frappe.db.get_value("Item Tax Template", {"title": title})
	if name:
		return name

	return frappe.get_doc({
		"doctype": "Item Tax Template",
		"title": title,
		"taxes": [{"tax_type": account, "tax_rate": rate} for account, rate in rates.items()],
	}).insert().name


def get_journal_entries(expense_entry):
	names = frappe.get_all("Journal Entry", filters={"expense_entry_name": expense_entry.name, "docstatus": 1},
		pluck="name", order_by="creation")
	return [frappe.get_doc("Journal Entry", name) for name in names]


def get_payment_entries(expense_entry):
	names = frappe.get_all("Payment Entry", filters={"expense_entry_name": expense_entry.name, "docstatus": 1},
		pluck="name", order_by="creation")
	return [frappe.get_doc("Payment Entry", name) for name in names]
