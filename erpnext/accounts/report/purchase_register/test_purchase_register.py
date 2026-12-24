from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from erpnext.accounts.report.purchase_register.purchase_register import execute
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_invoice, make_purchase_receipt
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
from erpnext.tests.utils import make_restricted_user

test_dependencies = ["Supplier", "Item", "Project", "Cost Center"]

POSTING_DATE = "2045-06-15"
EXPENSE_ACCOUNT = "_Test Account Cost for Goods Sold - _TC"
VAT_FIELD = frappe.scrub("_Test Account VAT - _TC")
WITHHOLDING_FIELD = frappe.scrub("_Test Account Service Tax - _TC")
VAT = {
	"category": "Total",
	"add_deduct_tax": "Add",
	"charge_type": "On Net Total",
	"account_head": "_Test Account VAT - _TC",
	"description": "VAT",
	"rate": 10,
	"cost_center": "_Test Cost Center - _TC",
}
WITHHOLDING = {
	"category": "Total",
	"add_deduct_tax": "Deduct",
	"charge_type": "On Net Total",
	"account_head": "_Test Account Service Tax - _TC",
	"description": "Withholding",
	"rate": 5,
	"cost_center": "_Test Cost Center - _TC",
}


def make_invoice(items=(("_Test Non Stock Item", 1, 500),), taxes=(), **kwargs):
	pi = frappe.get_doc({
		"doctype": "Purchase Invoice",
		"company": "_Test Company",
		"supplier": "_Test Supplier",
		"credit_to": "Creditors - _TC",
		"currency": "INR",
		"conversion_rate": 1,
		"set_posting_time": 1,
		"posting_date": POSTING_DATE,
		"cost_center": "_Test Cost Center - _TC",
		"items": [{
			"item_code": item_code,
			"qty": qty,
			"rate": rate,
			"expense_account": EXPENSE_ACCOUNT,
			"cost_center": "_Test Cost Center - _TC",
		} for item_code, qty, rate in items],
		"taxes": [dict(tax) for tax in taxes],
		**kwargs,
	})
	pi.insert()
	pi.submit()
	return pi


def run_report(**filters):
	return execute(frappe._dict({
		"company": "_Test Company",
		"from_date": POSTING_DATE,
		"to_date": POSTING_DATE,
		**filters,
	}))


def get_invoices(**filters):
	return [row.invoice for row in run_report(**filters)[1]]


class TestPurchaseRegister(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_purchase_register")
		self.addCleanup(frappe.db.rollback, save_point="before_test_purchase_register")

	def test_account_columns(self):
		pi = make_invoice(taxes=[VAT, WITHHOLDING])
		# invoices saved without rounding have no rounded total
		frappe.db.set_value("Purchase Invoice", pi.name, "base_rounded_total", 0)
		columns, data = run_report()
		row = data[0]

		# account amounts from the GL, totals from the invoice
		self.assertEqual(
			(row.invoice, row.supplier, row[frappe.scrub(EXPENSE_ACCOUNT)], row[VAT_FIELD], row[WITHHOLDING_FIELD]),
			(pi.name, "_Test Supplier", 500, 50, -25),
		)
		self.assertEqual(
			(row.net_total, row.tax_total, row.grand_total, row.rounded_total, row.outstanding_amount, row.payable_account),
			(500, 25, 525, 525, 525, "Creditors - _TC"),
		)

		fieldnames = [c["fieldname"] for c in columns]
		self.assertLess(fieldnames.index(frappe.scrub(EXPENSE_ACCOUNT)), fieldnames.index("net_total"))
		self.assertLess(fieldnames.index("net_total"), fieldnames.index(VAT_FIELD))
		self.assertLess(fieldnames.index(VAT_FIELD), fieldnames.index("tax_total"))
		self.assertNotIn("branch", fieldnames)
		self.assertEqual((fieldnames[-1], row.company), ("company", "_Test Company"))

	def test_accounts_without_amounts_are_hidden(self):
		pi = make_invoice(taxes=[VAT])
		frappe.db.delete("GL Entry", {"voucher_no": pi.name, "account": "_Test Account VAT - _TC"})
		self.assertNotIn(VAT_FIELD, [c["fieldname"] for c in run_report()[0]])

	def test_orders_receipts_and_projects(self):
		po = create_purchase_order(qty=10, rate=50)
		pi = make_purchase_invoice(po.name)
		pi.items[0].project = "_Test Project"
		pi.insert()
		pi.submit()

		receipts = []
		for qty in (4, 6):
			pr = make_purchase_receipt(po.name)
			pr.items[0].qty = pr.items[0].received_qty = qty
			pr.insert()
			pr.submit()
			receipts.append(pr.name)

		row = run_report(from_date=nowdate(), to_date=nowdate(), supplier=po.supplier)[1][0]
		self.assertEqual(row.purchase_order, po.name)
		self.assertCountEqual(row.purchase_receipt.split(", "), receipts)
		self.assertEqual((row.project, row.warehouse), ("_Test Project", "_Test Warehouse - _TC"))

	def test_filters(self):
		pi = make_invoice()
		other = make_invoice(supplier="_Test Supplier 1")

		self.assertEqual(get_invoices(supplier="_Test Supplier 1"), [other.name])
		root_group = frappe.db.get_value("Supplier Group", {"parent_supplier_group": ("is", "not set")})
		self.assertCountEqual(get_invoices(supplier_group=root_group), [pi.name, other.name])
		self.assertEqual(get_invoices(owner="Guest"), [])
		self.assertEqual(get_invoices(from_date="2045-06-16", to_date="2045-06-30"), [])

		if not frappe.db.exists("Supplier Group", "_Test Supplier Group 1"):
			frappe.get_doc({
				"doctype": "Supplier Group",
				"supplier_group_name": "_Test Supplier Group 1",
				"parent_supplier_group": root_group,
			}).insert()
		frappe.db.set_value("Supplier", "_Test Supplier 1", "supplier_group", "_Test Supplier Group 1")
		self.assertEqual(get_invoices(supplier_group="_Test Supplier Group 1"), [other.name])

	def test_cost_center_filter_on_items(self):
		make_invoice()
		# cost center on the items only
		other = make_invoice(cost_center=None)
		frappe.db.set_value("Purchase Invoice Item", other.items[0].name, "cost_center", "_Test Cost Center 2 - _TC")

		self.assertEqual(get_invoices(cost_center="_Test Cost Center 2 - _TC"), [other.name])
		self.assertEqual(len(get_invoices(cost_center="_Test Company - _TC")), 2)

	@patch("erpnext.accounts.report.purchase_register.purchase_register.get_accounting_dimensions", return_value=[])
	def test_branch_filter(self, _get_accounting_dimensions):
		if not frappe.db.exists("Branch", "_Test Register Branch"):
			frappe.get_doc({"doctype": "Branch", "branch": "_Test Register Branch"}).insert()

		make_invoice()
		other = make_invoice(branch="_Test Register Branch")

		self.assertEqual(get_invoices(branch="_Test Register Branch"), [other.name])
		self.assertIn("branch", [c["fieldname"] for c in run_report()[0]])

	def test_user_permissions(self):
		make_invoice()
		other = make_invoice(cost_center="_Test Cost Center 2 - _TC")
		self.assertEqual(len(get_invoices()), 2)

		# rows go by the Purchase Invoice's own User Permissions
		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertEqual(get_invoices(), [other.name])
