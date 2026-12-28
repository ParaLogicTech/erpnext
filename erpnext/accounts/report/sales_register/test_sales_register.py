from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.report.sales_register.sales_register import execute
from erpnext.tests.utils import make_restricted_user

test_dependencies = ["Customer", "Item", "Cost Center"]


class TestSalesRegister(IntegrationTestCase):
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

	@patch("erpnext.accounts.report.sales_register.sales_register.get_accounting_dimensions", return_value=[])
	def test_branch_filter(self, _get_accounting_dimensions):
		if not frappe.db.exists("Branch", "_Test Register Branch"):
			frappe.get_doc({"doctype": "Branch", "branch": "_Test Register Branch"}).insert()

		make_invoice("_Test Cost Center - _TC")
		other = make_invoice("_Test Cost Center - _TC", branch="_Test Register Branch")
		self.assertEqual(get_invoices(branch="_Test Register Branch"), [other.name])

	def test_rounded_total_missing(self):
		si = make_invoice("_Test Cost Center - _TC", rate=100.4)
		frappe.db.set_value("Sales Invoice", si.name, "base_rounded_total", 0)
		row = get_rows()[0]
		self.assertEqual((row.invoice, row.grand_total, row.rounded_total), (si.name, 100.4, 100.4))

	def test_company_column(self):
		make_invoice("_Test Cost Center - _TC")
		columns, data = execute(frappe._dict({"company": "_Test Company", "from_date": "2045-06-01", "to_date": "2045-06-30"}))
		self.assertEqual((columns[-1]["fieldname"], data[0].company), ("company", "_Test Company"))


def make_invoice(cost_center, rate=100, **kwargs):
	si = create_sales_invoice(customer="_Test Customer", posting_date="2045-06-15", rate=rate, do_not_save=1)
	si.cost_center = cost_center
	si.update(kwargs)
	si.insert()
	si.submit()
	return si


def get_rows(**filters):
	return execute(frappe._dict({
		"company": "_Test Company",
		"from_date": "2045-06-01",
		"to_date": "2045-06-30",
		"customer": "_Test Customer",
		**filters,
	}))[1]


def get_invoices(**filters):
	return [row.invoice for row in get_rows(**filters)]
