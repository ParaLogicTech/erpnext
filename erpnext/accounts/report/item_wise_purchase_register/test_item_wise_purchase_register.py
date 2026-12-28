import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from erpnext.accounts.report.item_wise_purchase_register.item_wise_purchase_register import execute
from erpnext.accounts.report.purchase_register.test_purchase_register import (
	POSTING_DATE,
	VAT,
	WITHHOLDING,
	make_invoice,
)
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_invoice, make_purchase_receipt
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
from erpnext.tests.utils import make_restricted_user

test_dependencies = ["Supplier", "Item", "Cost Center"]

FREIGHT = {
	"category": "Valuation",
	"add_deduct_tax": "Add",
	"charge_type": "Actual",
	"account_head": "_Test Account Shipping Charges - _TC",
	"description": "Freight",
	"tax_amount": 40,
	"cost_center": "_Test Cost Center - _TC",
}


def run_report(**filters):
	return execute(frappe._dict({
		"company": "_Test Company",
		"from_date": POSTING_DATE,
		"to_date": POSTING_DATE,
		**filters,
	}))


def get_rows(**filters):
	return [row for row in run_report(**filters)[1] if row and not row.get("bold")]


class TestItemWisePurchaseRegister(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_item_wise_purchase_register")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_wise_purchase_register")

	def test_item_taxes(self):
		pi = make_invoice([("_Test Item", 2, 100), ("_Test Item 2", 1, 300)], [VAT, WITHHOLDING, FREIGHT])
		columns, data = run_report()[:2]

		# deducted taxes are negative, valuation-only charges aren't on the invoice total
		self.assertEqual(
			[(row.item_code, row.amount, row.vat_amount, row.withholding_amount, row.total_tax, row.total) for row in data],
			[("_Test Item", 200, 20, -10, 10, 210), ("_Test Item 2", 300, 30, -15, 15, 315)],
		)
		self.assertNotIn("freight_amount", [c["fieldname"] for c in columns])
		self.assertEqual((columns[-1]["fieldname"], data[0].company), ("company", "_Test Company"))
		self.assertEqual((data[0].invoice, data[0].supplier, data[0].payable_account), (pi.name, "_Test Supplier", "Creditors - _TC"))

	def test_purchase_receipts_from_order(self):
		po = create_purchase_order(qty=10, rate=50)
		pi = make_purchase_invoice(po.name)
		pi.insert()
		pi.submit()

		receipts = []
		for qty in (4, 6):
			pr = make_purchase_receipt(po.name)
			pr.items[0].qty = pr.items[0].received_qty = qty
			pr.insert()
			pr.submit()
			receipts.append(pr.name)

		row = get_rows(from_date=nowdate(), to_date=nowdate(), supplier=po.supplier)[0]
		self.assertEqual(row.purchase_order, po.name)
		self.assertCountEqual(row.purchase_receipt.split(", "), receipts)

	def test_rows_without_stock_qty(self):
		pi = make_invoice([("_Test Non Stock Item", 1, 500)])
		frappe.db.set_value("Purchase Invoice Item", pi.items[0].name, "stock_qty", 0)
		self.assertEqual([(row.amount, row.rate) for row in get_rows()], [(500, 500)])

	def test_group_by_supplier(self):
		make_invoice([("_Test Item", 1, 100), ("_Test Item 2", 1, 200)])
		make_invoice([("_Test Item", 1, 300)], supplier="_Test Supplier 1")

		columns, data, *_rest, skip_total_row = run_report(group_by="Supplier")
		self.assertEqual(skip_total_row, 1)
		self.assertNotIn("supplier", [c["fieldname"] for c in columns])
		self.assertEqual(
			[(row.item_code, row.amount, round(row.percent_gt, 2)) for row in data if row and row.get("bold")],
			[("_Test Supplier", 300, 50), ("_Test Supplier 1", 300, 50), ("Total", 600, 100)],
		)

	def test_filters(self):
		make_invoice([("_Test Item", 1, 100)])
		other = make_invoice([("_Test Item", 1, 300)], supplier="_Test Supplier 1")

		self.assertEqual([row.invoice for row in get_rows(supplier="_Test Supplier 1")], [other.name])
		root_group = frappe.db.get_value("Supplier Group", {"parent_supplier_group": ("is", "not set")})
		self.assertEqual(len(get_rows(supplier_group=root_group)), 2)
		self.assertEqual(get_rows(item_code="_Test Item 2"), [])

	def test_user_permissions(self):
		make_invoice()
		other = make_invoice(cost_center="_Test Cost Center 2 - _TC")
		self.assertEqual(len(get_rows()), 2)

		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertEqual([row.invoice for row in get_rows()], [other.name])
