import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.report.landed_cost_details.landed_cost_details import execute

ITEM = "_Test Landed Cost Report Item"
WAREHOUSE = "_Test Warehouse - _TC"
POSTING_DATE = "2026-07-15"
DUTY = {
	"category": "Valuation and Total",
	"charge_type": "Actual",
	"account_head": "_Test Account Customs Duty - _TC",
	"description": "Duty",
	"tax_amount": 30,
	"cost_center": "_Test Cost Center - _TC",
}
VAT = {
	"category": "Total",
	"charge_type": "On Net Total",
	"account_head": "_Test Account VAT - _TC",
	"description": "VAT",
	"rate": 10,
	"cost_center": "_Test Cost Center - _TC",
}


def make_landed_cost_voucher(doctype, name, charges):
	from erpnext.stock.doctype.landed_cost_voucher.landed_cost_voucher import get_landed_cost_voucher

	lcv = get_landed_cost_voucher(doctype, name)
	lcv.party_type = "Supplier"
	lcv.party = "_Test Supplier"
	lcv.posting_date = POSTING_DATE
	lcv.append("taxes", {
		"remarks": "Freight",
		"account_head": "Expenses Included In Valuation - _TC",
		"distribution_criteria": "Amount",
		"amount": charges,
	})
	lcv.insert()
	lcv.submit()
	return lcv


def get_rows(**filters):
	return execute({
		"company": "_Test Company",
		"from_date": POSTING_DATE,
		"to_date": POSTING_DATE,
		"qty_field": "Stock Qty",
		"item_code": ITEM,
		"group_same_items": 0,
		**filters,
	})[1]


class TestLandedCostDetails(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import make_debit_note
		from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import (
			make_purchase_invoice as make_invoice_from_receipt,
		)
		from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt

		make_item(ITEM, {"is_stock_item": 1})

		# billed after receipt, with a landed cost voucher on the receipt
		receipt = make_purchase_receipt(item_code=ITEM, warehouse=WAREHOUSE, qty=10, rate=100, posting_date=POSTING_DATE)
		make_landed_cost_voucher("Purchase Receipt", receipt.name, 50)
		cls.invoice = make_invoice_from_receipt(receipt.name)
		cls.invoice.update({"set_posting_time": 1, "posting_date": POSTING_DATE})
		cls.invoice.extend("taxes", [DUTY, VAT])
		cls.invoice.insert()
		cls.invoice.submit()

		# received by the invoice, with a landed cost voucher on the invoice
		cls.stock_invoice = make_purchase_invoice(item_code=ITEM, warehouse=WAREHOUSE, qty=5, rate=100, update_stock=1,
			do_not_save=True)
		cls.stock_invoice.update({"set_posting_time": 1, "posting_date": POSTING_DATE})
		cls.stock_invoice.insert()
		cls.stock_invoice.submit()
		make_landed_cost_voucher("Purchase Invoice", cls.stock_invoice.name, 25)

		# a debit note without stock is shown as a debit note amount, and not as a row (returns are left out)
		debit_note = make_debit_note(cls.stock_invoice.name)
		debit_note.update({"set_posting_time": 1, "posting_date": POSTING_DATE, "update_stock": 0})
		debit_note.items[0].qty = -1
		debit_note.insert()
		debit_note.submit()

	def setUp(self):
		frappe.db.savepoint("before_test_landed_cost_details")
		self.addCleanup(frappe.db.rollback, save_point="before_test_landed_cost_details")

	def test_landed_costs(self):
		columns = execute({
			"company": "_Test Company", "from_date": POSTING_DATE, "to_date": POSTING_DATE, "qty_field": "Stock Qty",
			"item_code": ITEM,
		})[0]
		rows = {d.parent: d for d in get_rows()}
		self.assertEqual(set(rows), {self.invoice.name, self.stock_invoice.name})

		billed = rows[self.invoice.name]
		self.assertEqual(
			(billed.base_net_amount, billed.debit_note_amount, billed.taxes_in_valuation, billed.taxes_not_in_valuation,
				billed.total_landed_cost, billed.landed_cost_rate),
			(1000, 0, 80, 100, 1080, 108),
		)
		self.assertEqual((billed.tax_duty_1, billed.tax_vat_0, billed.lcv_expenses_included_in_valuation), (30, 100, 50))

		received = rows[self.stock_invoice.name]
		self.assertEqual(
			(received.debit_note_amount, received.taxes_in_valuation, received.total_landed_cost, received.landed_cost_rate),
			(100, 25, 525, 105),
		)

		labels = {c["fieldname"]: c["label"] for c in columns}
		self.assertEqual((labels["tax_duty_1"], labels["tax_vat_0"], labels["lcv_expenses_included_in_valuation"]),
			("Duty (PINV Cost)", "VAT (Not in Valuation)", "Expenses Included In Valuation (LCV Cost)"))

	def test_totals_by_item(self):
		totals = get_rows(group_by_1="Group by Item", totals_only=1)[0].rows
		self.assertEqual(
			[(d.qty, d.base_net_amount, d.lcv_expenses_included_in_valuation, d.total_landed_cost, d.landed_cost_rate)
				for d in totals],
			[(15, 1500, 75, 1605, 107)],
		)

	def test_receipt_billed_in_parts(self):
		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import (
			make_purchase_invoice as make_invoice_from_receipt,
		)
		from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt

		receipt = make_purchase_receipt(item_code=ITEM, warehouse=WAREHOUSE, qty=10, rate=100, posting_date=POSTING_DATE)
		make_landed_cost_voucher("Purchase Receipt", receipt.name, 40)
		invoices = []
		for _i in range(2):
			invoice = make_invoice_from_receipt(receipt.name)
			invoice.update({"set_posting_time": 1, "posting_date": POSTING_DATE})
			invoice.items[0].qty = 5
			invoice.insert()
			invoice.submit()
			invoices.append(invoice.name)

		# each invoice gets its share of the receipt's landed cost
		rows = [d for d in get_rows() if d.parent in invoices]
		self.assertEqual([d.lcv_expenses_included_in_valuation for d in rows], [20, 20])

	def test_over_billed_receipt(self):
		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import (
			make_purchase_invoice as make_invoice_from_receipt,
		)
		from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt

		frappe.db.set_single_value("Accounts Settings", "over_billing_allowance", 50)
		receipt = make_purchase_receipt(item_code=ITEM, warehouse=WAREHOUSE, qty=10, rate=100, posting_date=POSTING_DATE)
		make_landed_cost_voucher("Purchase Receipt", receipt.name, 30)

		# 15 billed against 10 received, the second invoice on a later date
		invoices = {}
		for posting_date, qty in [("2026-07-16", 5), (POSTING_DATE, 10)]:
			invoice = make_invoice_from_receipt(receipt.name)
			invoice.update({"set_posting_time": 1, "posting_date": posting_date})
			invoice.items[0].qty = qty
			invoice.insert()
			invoice.submit()
			invoices[invoice.name] = qty

		def get_landed_costs(**filters):
			return {invoices[d.parent]: d.lcv_expenses_included_in_valuation for d in get_rows(**filters) if d.parent in invoices}

		# the shares add up to the landed cost posted, whichever invoices the filters show
		self.assertEqual(get_landed_costs(to_date="2026-07-16"), {10: 20, 5: 10})
		self.assertEqual(get_landed_costs(), {10: 20})

	def test_partly_returned_receipt(self):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc
		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import (
			make_purchase_invoice as make_invoice_from_receipt,
		)
		from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt

		receipt = make_purchase_receipt(item_code=ITEM, warehouse=WAREHOUSE, qty=10, rate=100, posting_date=POSTING_DATE)
		make_landed_cost_voucher("Purchase Receipt", receipt.name, 50)

		purchase_return = make_return_doc("Purchase Receipt", receipt.name)
		purchase_return.update({"set_posting_time": 1, "posting_date": POSTING_DATE})
		purchase_return.items[0].update({"qty": -2, "received_qty": -2})
		purchase_return.insert()
		purchase_return.submit()

		invoice = make_invoice_from_receipt(receipt.name)
		invoice.update({"set_posting_time": 1, "posting_date": POSTING_DATE})
		invoice.insert()
		invoice.submit()
		self.assertEqual(invoice.items[0].qty, 8)

		# the landed cost of the kept units, as in their stock valuation; the returned units took theirs out of stock
		row = next(d for d in get_rows() if d.parent == invoice.name)
		self.assertEqual((row.lcv_expenses_included_in_valuation, row.landed_cost_rate), (40, 105))

	def test_stock_debit_note(self):
		from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import make_debit_note
		from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice

		invoice = make_purchase_invoice(item_code=ITEM, warehouse=WAREHOUSE, qty=10, rate=100, update_stock=1,
			do_not_save=True)
		invoice.update({"set_posting_time": 1, "posting_date": POSTING_DATE})
		invoice.insert()
		invoice.submit()
		make_landed_cost_voucher("Purchase Invoice", invoice.name, 50)

		debit_note = make_debit_note(invoice.name)
		debit_note.update({"set_posting_time": 1, "posting_date": POSTING_DATE, "update_stock": 1})
		debit_note.items[0].update({"qty": -2, "received_qty": -2})
		debit_note.insert()
		debit_note.submit()

		# the row is everything the invoice bought, so it keeps all the landed cost, at the rate the units were valued.
		# A debit note that returns stock isn't a debit note amount: only those without stock revalue the invoice.
		row = next(d for d in get_rows() if d.parent == invoice.name)
		self.assertEqual(
			(row.debit_note_amount, row.lcv_expenses_included_in_valuation, row.landed_cost_rate),
			(0, 50, 105),
		)
