import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.report.customer_ledger_summary.customer_ledger_summary import execute
from erpnext.tests.utils import make_restricted_user

COST_CENTER = "_Test Cost Center - _TC"
OTHER_COST_CENTER = "_Test Cost Center 2 - _TC"


class TestCustomerLedgerSummary(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_customer_ledger_summary")
		self.addCleanup(frappe.db.rollback, save_point="before_test_customer_ledger_summary")

	def test_user_permissions(self):
		# Receivable entries only have a cost center with "Allow Cost Center in Entry of Balance Sheet Account"
		frappe.db.set_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account", 1)
		other_si = make_invoice(1000, COST_CENTER)
		si = make_invoice(100, OTHER_COST_CENTER)
		# Payments follow their invoice, whatever their own cost center, as in Accounts Receivable
		make_payment(si, 40, COST_CENTER)
		make_payment(other_si, 300, OTHER_COST_CENTER)

		self.assertEqual(get_totals(), (1100, 340, 760))

		make_restricted_user(self, ["Accounts Manager"], "Cost Center", OTHER_COST_CENTER)
		self.assertEqual(get_totals(), (100, 40, 60))

		# The Cost Center filter does the same
		frappe.set_user("Administrator")
		self.assertEqual(get_totals(cost_center=OTHER_COST_CENTER), (100, 40, 60))


def make_invoice(rate, cost_center):
	si = create_sales_invoice(customer="_Test Customer", rate=rate, posting_date="2045-06-15", do_not_save=1)
	si.cost_center = cost_center
	si.insert()
	si.submit()
	return si


def make_payment(si, amount, cost_center):
	jv = make_journal_entry("Debtors - _TC", "_Test Bank - _TC", -amount, cost_center=cost_center, posting_date="2045-06-20", save=False)
	jv.multi_currency = 0
	jv.accounts[0].update({"party_type": "Customer", "party": "_Test Customer", "reference_type": "Sales Invoice", "reference_name": si.name})
	jv.submit()


def get_totals(**filters):
	data = execute(frappe._dict({
		"company": "_Test Company",
		"from_date": "2045-06-01",
		"to_date": "2045-06-30",
		"party": "_Test Customer",
		**filters,
	}))[1]
	row = data[0]
	return row.invoiced_amount, row.paid_amount, row.closing_balance - row.opening_balance
