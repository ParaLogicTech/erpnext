import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.report.sales_register.sales_register import execute
from erpnext.tests.utils import make_restricted_user


class TestSalesRegister(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_sales_register")
		self.addCleanup(frappe.db.rollback, save_point="before_test_sales_register")

	def test_user_permissions(self):
		make_invoice("_Test Cost Center - _TC")
		other = make_invoice("_Test Cost Center 2 - _TC")
		self.assertEqual(len(get_invoices()), 2)

		# Rows go by the Sales Invoice's own User Permissions
		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertEqual(get_invoices(), [other.name])


def make_invoice(cost_center):
	si = create_sales_invoice(customer="_Test Customer", posting_date="2045-06-15", do_not_save=1)
	si.cost_center = cost_center
	si.insert()
	si.submit()
	return si


def get_invoices():
	data = execute(frappe._dict({
		"company": "_Test Company",
		"from_date": "2045-06-01",
		"to_date": "2045-06-30",
		"customer": "_Test Customer",
	}))[1]
	return [row.invoice for row in data]
