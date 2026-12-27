from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, date_diff, getdate, today

from erpnext.selling.report.sales_tracker.sales_tracker import execute
from erpnext.stock.report.material_transfer_tracker.test_material_transfer_tracker import (
	ALL_DATES,
	ITEM,
	SOURCE,
	WAREHOUSE,
	OrderTrackerTestCase,
	run_report,
)
from erpnext.tests.utils import insert_record

CUSTOMER = "_Test Customer"
PLACEHOLDER_ITEM = "_Test Order Tracker Placeholder"

test_dependencies = ["Customer"]
# Before a test patches it
get_hooks = frappe.get_hooks

ITEM_TABLES = {
	"Quotation": "Quotation Item",
	"Sales Order": "Sales Order Item",
	"Delivery Note": "Delivery Note Item",
	"Proforma Invoice": "Proforma Invoice Item",
	"Sales Invoice": "Sales Invoice Item",
	"Material Request": "Material Request Item",
	"Purchase Order": "Purchase Order Item",
	"Purchase Receipt": "Purchase Receipt Item",
	"Purchase Invoice": "Purchase Invoice Item",
	"Stock Entry": "Stock Entry Detail",
}


class TestSalesTracker(OrderTrackerTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		make_item(PLACEHOLDER_ITEM, {"is_stock_item": 1})

	def make_sale(self, doctype, date, stock_qty, document=None, **item):
		"""A sales document with one line; links to earlier lines are passed as item fields"""
		self.creation = add_to_date(self.creation, seconds=1)
		name = insert_record(doctype, **{
			"company": "_Test Company", "docstatus": 1, "status": "To Bill", "transaction_date": date,
			"posting_date": date, "creation": self.creation, "customer": CUSTOMER, "customer_name": CUSTOMER,
			"quotation_to": "Customer", "party_name": CUSTOMER, "delivery_status": "To Deliver",
			"billing_status": "To Bill", **(document or {}),
		})
		insert_record(ITEM_TABLES[doctype], **{
			"parent": name, "parenttype": doctype, "parentfield": "items", "idx": 1, "docstatus": 1,
			"item_code": ITEM, "item_name": ITEM, "warehouse": WAREHOUSE, "uom": "Nos", "stock_uom": "Nos",
			"conversion_factor": 1, "qty": stock_qty, "stock_qty": stock_qty, "is_stock_item": 1,
			"delivery_date": "2026-11-10", **item,
		})
		return name

	def add_line(self, doctype, name, stock_qty, **item):
		"""Another line of the document, copying its first line's values"""
		item_doctype = ITEM_TABLES[doctype]
		line = frappe.db.get_value(item_doctype, {"parent": name, "idx": 1}, "*", as_dict=1)
		idx = frappe.db.count(item_doctype, {"parent": name}) + 1
		for fieldname in ("name", "creation", "modified"):
			line.pop(fieldname)
		return insert_record(item_doctype, **{**line, "idx": idx, "qty": stock_qty, "stock_qty": stock_qty, **item})

	def make_purchase(self, doctype, stock_qty, document=None, **item):
		name = insert_record(doctype, **{"company": "_Test Company", "docstatus": 1, **(document or {})})
		return insert_record(ITEM_TABLES[doctype], **{
			"parent": name, "parenttype": doctype, "parentfield": "items", "idx": 1, "docstatus": 1, "item_code": ITEM,
			"uom": "Nos", "stock_uom": "Nos", "conversion_factor": 1, "qty": stock_qty, "stock_qty": stock_qty, **item,
		})

	def against(self, doctype, name):
		"""The link fields of a line made from the given document's line, as the mappers set them"""
		line = frappe.db.get_value(ITEM_TABLES[doctype], {"parent": name}, "*", as_dict=1)
		if doctype == "Quotation":
			return {"quotation": name, "quotation_item": line.name}
		if doctype == "Sales Order":
			return {"sales_order": name, "sales_order_item": line.name}
		if doctype == "Delivery Note":
			return {"delivery_note": name, "delivery_note_item": line.name, "sales_order": line.sales_order,
				"sales_order_item": line.sales_order_item}
		if doctype == "Proforma Invoice":
			return {"proforma_invoice": name, "proforma_invoice_item": line.name, "sales_order": line.sales_order,
				"sales_order_item": line.sales_order_item, "delivery_note": line.delivery_note,
				"delivery_note_item": line.delivery_note_item}
		return {"sales_invoice": name, "sales_invoice_item": line.name}

	def make_sales(self):
		# Ordered, delivered in part, billed in part
		partly = self.make_sale("Sales Order", "2026-11-03", 10)
		partly_delivered = self.make_sale("Delivery Note", "2026-11-05", 6, **self.against("Sales Order", partly))
		partly_billed = self.make_sale("Sales Invoice", "2026-11-07", 4, **self.against("Delivery Note", partly_delivered))

		# Billed against the order before it was delivered, then delivered in part
		billed_order = self.make_sale("Sales Order", "2026-11-03", 5)
		billed_first = self.make_sale("Sales Invoice", "2026-11-04", 5, **self.against("Sales Order", billed_order))
		delivered_after = self.make_sale("Delivery Note", "2026-11-06", 3, **self.against("Sales Order", billed_order))

		# A service: its invoice delivers it
		service_order = self.make_sale("Sales Order", "2026-11-03", 2, skip_delivery_note=1, is_stock_item=0)
		service_billed = self.make_sale("Sales Invoice", "2026-11-04", 2, skip_delivery_note=1, is_stock_item=0,
			**self.against("Sales Order", service_order))
		unbilled_service = self.make_sale("Sales Order", "2026-11-03", 1, skip_delivery_note=1, is_stock_item=0)

		closed_order = self.make_sale("Sales Order", "2026-11-03", 3, document={"status": "Closed"})

		# Billed without an order, its Delivery Note made from it in part
		invoice_first = self.make_sale("Sales Invoice", "2026-11-04", 4, document={"delivery_note_required": 1},
			delivered_qty=3)
		delivered_from_invoice = self.make_sale("Delivery Note", "2026-11-08", 3,
			**self.against("Sales Invoice", invoice_first))

		stock_invoice = self.make_sale("Sales Invoice", "2026-11-04", 6, document={"update_stock": 1})

		self.make_sale("Sales Order", "2026-11-03", 1, document={"docstatus": 0})

		return frappe._dict(locals())

	def test_stages(self):
		s = self.make_sales()

		data = run_report(execute)
		self.assertEqual([
			(d.order_document, d.delivery_document, d.invoice_document, d.order_qty, d.delivery_qty, d.invoice_qty,
				d.pending_qty, d.stage)
			for d in data
		], [
			(s.partly, s.partly_delivered, s.partly_billed, 10, 6, 4, 0, "Completed"),
			(s.partly, s.partly_delivered, None, None, None, None, 2, "To Bill"),
			(s.partly, None, None, None, None, None, 4, "To Deliver"),
			# Billed before delivery: the part delivered after pairs with it
			(s.billed_order, s.delivered_after, s.billed_first, 5, 3, 5, 0, "Completed"),
			(s.billed_order, None, s.billed_first, None, None, None, 2, "To Deliver (Billed)"),
			# Delivered by its invoice: no Delivery Note of its own
			(s.service_order, None, s.service_billed, 2, 2, 2, 0, "Completed"),
			(s.unbilled_service, None, None, 1, None, None, 1, "To Bill"),
			(s.closed_order, None, None, 3, None, None, 0, "Closed"),
			# A Delivery Note made from its invoice
			(None, s.delivered_from_invoice, s.invoice_first, None, 3, 4, 0, "Completed"),
			(None, None, s.invoice_first, None, None, None, 1, "To Deliver (Billed)"),
			(None, None, s.stock_invoice, None, 6, 6, 0, "Completed"),
		])
		self.assertEqual([(d.get("order_qty_repeated"), d.get("invoice_qty_repeated")) for d in data[3:5]],
			[(None, None), (5, 5)])

		pending = run_report(execute, stage="Pending")
		self.assertEqual([(d.stage, d.pending_qty) for d in pending], [
			("To Bill", 2), ("To Deliver", 4), ("To Deliver (Billed)", 2), ("To Bill", 1),
			("To Deliver (Billed)", 1),
		])
		self.assertEqual([d.invoice_document for d in run_report(execute, stage="To Deliver (Billed)")],
			[s.billed_first, s.invoice_first])
		self.assertEqual([d.order_document for d in run_report(execute, stage="Closed")], [s.closed_order])

		# The chains through an order
		self.assertEqual([(d.delivery_document, d.invoice_document, d.stage)
			for d in run_report(execute, sales_order=s.billed_order)],
			[(s.delivered_after, s.billed_first, "Completed"), (None, s.billed_first, "To Deliver (Billed)")])

		columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]
		fieldnames = [c["fieldname"] for c in columns]
		# Quotations and proforma invoices show when a row has one
		for fieldname in ("quotation_document", "quotation_qty", "order_days", "proforma_document", "proforma_qty"):
			self.assertNotIn(fieldname, fieldnames)
		self.assertEqual([c["label"] for c in columns if c["fieldname"].endswith("_qty")][:3],
			["Ordered", "Delivered", "Billed"])

	def test_quotations(self):
		quoted = self.make_sale("Quotation", "2026-11-01", 3, document={"status": "Open"})
		lost = self.make_sale("Quotation", "2026-11-01", 2, document={"status": "Lost"})
		expired = self.make_sale("Quotation", "2026-11-01", 2, document={"status": "Expired"})

		# Ordered: its order starts the chain, the quotation shown with it
		ordered = self.make_sale("Quotation", "2026-11-01", 5, document={"status": "Ordered"})
		order = self.make_sale("Sales Order", "2026-11-03", 4, **self.against("Quotation", ordered))
		# Quoted as another item: its quantity can't be compared
		placeholder = self.make_sale("Quotation", "2026-11-02", 1, document={"status": "Ordered"},
			item_code=PLACEHOLDER_ITEM)
		replaced = self.make_sale("Sales Order", "2026-11-03", 6, **self.against("Quotation", placeholder))

		data = run_report(execute)
		self.assertEqual([
			(d.quotation_document, d.order_document, d.quotation_qty, d.order_qty, d.order_days, d.pending_qty, d.stage)
			for d in data
		], [
			(quoted, None, 3, None, None, 3, "To Order"),
			(lost, None, 2, None, None, 0, "Lost"),
			(expired, None, 2, None, None, 0, "Expired"),
			(ordered, order, 5, 4, 2, 4, "To Deliver"),
			(placeholder, replaced, None, 6, 1, 6, "To Deliver"),
		])
		self.assertEqual(data[0].date, getdate("2026-11-01"))
		self.assertEqual(data[3].date, getdate("2026-11-03"))

		self.assertEqual([d.stage for d in run_report(execute, stage="Pending")], ["To Order", "To Deliver", "To Deliver"])
		self.assertEqual([d.stage for d in run_report(execute, stage="Closed")], ["Lost", "Expired"])

		columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]
		self.assertEqual([c["label"] for c in columns if c["fieldname"] in ("quotation_qty", "order_qty", "order_days")],
			["Quoted", "Ordered", "Days to Order"])

		# A quotation's chains: its lines not ordered, and what was made from it
		invoiced = self.make_sale("Quotation", "2026-11-01", 1, document={"status": "Ordered"})
		billed = self.make_sale("Sales Invoice", "2026-11-04", 1, document={"update_stock": 1},
			**self.against("Quotation", invoiced))
		for quotation, expected in [(quoted, [(quoted, None, None)]), (ordered, [(ordered, order, None)]),
				(invoiced, [(invoiced, None, billed)])]:
			self.assertEqual([(d.quotation_document, d.order_document, d.invoice_document)
				for d in run_report(execute, quotation=quotation)], expected)

	def test_proforma(self):
		order = self.make_sale("Sales Order", "2026-11-03", 4)
		delivered = self.make_sale("Delivery Note", "2026-11-04", 4, **self.against("Sales Order", order))
		proforma = self.make_sale("Proforma Invoice", "2026-11-05", 4, **self.against("Delivery Note", delivered))
		billed = self.make_sale("Sales Invoice", "2026-11-06", 3, **self.against("Proforma Invoice", proforma))

		# Billed from the Delivery Note, not from its proforma
		other_order = self.make_sale("Sales Order", "2026-11-03", 2)
		other_delivered = self.make_sale("Delivery Note", "2026-11-04", 2, **self.against("Sales Order", other_order))
		other_proforma = self.make_sale("Proforma Invoice", "2026-11-05", 2,
			**self.against("Delivery Note", other_delivered))
		other_billed = self.make_sale("Sales Invoice", "2026-11-06", 2, **self.against("Delivery Note", other_delivered))

		# A service proforma'd and billed from the order
		service_order = self.make_sale("Sales Order", "2026-11-03", 1, skip_delivery_note=1, is_stock_item=0)
		service_proforma = self.make_sale("Proforma Invoice", "2026-11-04", 1, is_stock_item=0,
			**self.against("Sales Order", service_order))
		service_billed = self.make_sale("Sales Invoice", "2026-11-05", 1, skip_delivery_note=1, is_stock_item=0,
			**self.against("Proforma Invoice", service_proforma))

		data = run_report(execute)
		self.assertEqual([
			(d.delivery_document, d.proforma_document, d.invoice_document, d.delivery_qty, d.proforma_qty, d.invoice_qty,
				d.pending_qty, d.stage)
			for d in data
		], [
			(delivered, proforma, billed, 4, 4, 3, 0, "Completed"),
			(delivered, proforma, None, None, None, None, 1, "To Bill"),
			(other_delivered, other_proforma, other_billed, 2, 2, 2, 0, "Completed"),
			(None, service_proforma, service_billed, 1, 1, 1, 0, "Completed"),
		])
		self.assertEqual((data[0].proforma_days, data[0].invoice_days), (1, 1))

	def test_returns_and_claims(self):
		# A return that doesn't reopen the order leaves it done, one that does takes back what it returned
		order = self.make_sale("Sales Order", "2026-11-03", 6)
		delivered = self.make_sale("Delivery Note", "2026-11-04", 6, **self.against("Sales Order", order))
		delivery_item = self.against("Delivery Note", delivered)["delivery_note_item"]
		self.make_sale("Delivery Note", "2026-11-05", -2, document={"is_return": 1, "reopen_order": 0},
			delivery_note_item=delivery_item)
		self.make_sale("Delivery Note", "2026-11-05", -1, document={"is_return": 1, "reopen_order": 1},
			delivery_note_item=delivery_item)
		self.make_sale("Sales Invoice", "2026-11-06", 2, **self.against("Delivery Note", delivered))
		# The depreciation share of a claim bills an amount, not its quantity
		self.make_sale("Sales Invoice", "2026-11-06", 2, document={"depreciation_type": "Depreciation Amount Only"},
			**self.against("Delivery Note", delivered))

		self.assertEqual([(d.delivery_qty, d.invoice_qty, d.pending_qty, d.stage) for d in run_report(execute)], [
			(5, 2, 0, "Completed"),
			(None, None, 1, "To Bill"),
			(None, None, 0, "Returned"),
			(None, None, 1, "To Deliver"),
		])

	def test_credit_note_returning_goods(self):
		# A credit note that updates stock and reopens the order takes back the delivery and the bill
		order = self.make_sale("Sales Order", "2026-11-03", 2)
		delivered = self.make_sale("Delivery Note", "2026-11-04", 2, **self.against("Sales Order", order))
		billed = self.make_sale("Sales Invoice", "2026-11-05", 2, **self.against("Delivery Note", delivered))
		self.make_sale("Sales Invoice", "2026-11-06", -2, document={"is_return": 1, "update_stock": 1, "reopen_order": 1},
			delivery_note_item=self.against("Delivery Note", delivered)["delivery_note_item"],
			sales_invoice_item=self.against("Sales Invoice", billed)["sales_invoice_item"])

		self.assertEqual([(d.delivery_document, d.delivery_qty, d.invoice_qty, d.pending_qty, d.stage)
			for d in run_report(execute)], [(delivered, 0, 0, 0, "Returned"), (None, None, None, 2, "To Deliver")])

	def test_credit_note_billed_again(self):
		order = self.make_sale("Sales Order", "2026-11-03", 2)
		delivered = self.make_sale("Delivery Note", "2026-11-04", 2, **self.against("Sales Order", order))
		credited = self.make_sale("Sales Invoice", "2026-11-05", 2, **self.against("Delivery Note", delivered))
		self.make_sale("Sales Invoice", "2026-11-06", -2, document={"is_return": 1, "reopen_order": 1},
			sales_invoice_item=self.against("Sales Invoice", credited)["sales_invoice_item"])
		billed = self.make_sale("Sales Invoice", "2026-11-07", 2, **self.against("Delivery Note", delivered))

		self.assertEqual([(d.invoice_document, d.delivery_qty, d.invoice_qty, d.pending_qty, d.stage)
			for d in run_report(execute)], [(credited, 2, 0, 0, "Credited"), (billed, None, 2, 0, "Completed")])

		# An invoice that updates stock takes the goods back: credited in full, or a line of its own below zero
		stock_order = self.make_sale("Sales Order", "2026-11-03", 2)
		stock_billed = self.make_sale("Sales Invoice", "2026-11-04", 2, document={"update_stock": 1},
			**self.against("Sales Order", stock_order))
		self.make_sale("Sales Invoice", "2026-11-05", -2, document={"is_return": 1, "update_stock": 1, "reopen_order": 1},
			sales_invoice_item=self.against("Sales Invoice", stock_billed)["sales_invoice_item"])
		negative_order = self.make_sale("Sales Order", "2026-11-03", 2)
		self.make_sale("Sales Invoice", "2026-11-04", -2, document={"update_stock": 1},
			**self.against("Sales Order", negative_order))
		for order in (stock_order, negative_order):
			self.assertEqual([(d.pending_qty, d.stage) for d in run_report(execute, sales_order=order)],
				[(0, "Returned"), (2, "To Deliver")])

	def test_billed_delivery_returned(self):
		# The bill stays with the delivery it was made from, returned to its reopened order: delivered again, to bill
		# though the order counts it delivered and billed
		order = self.make_sale("Sales Order", "2026-11-03", 2, delivered_qty=2, billed_qty=2)
		delivered = self.make_sale("Delivery Note", "2026-11-04", 2, **self.against("Sales Order", order))
		billed = self.make_sale("Sales Invoice", "2026-11-05", 2, **self.against("Delivery Note", delivered))
		self.make_sale("Delivery Note", "2026-11-06", -2, document={"is_return": 1, "reopen_order": 1},
			delivery_note_item=self.against("Delivery Note", delivered)["delivery_note_item"])

		def get_rows():
			return [(d.delivery_document, d.invoice_document, d.delivery_qty, d.invoice_qty, d.pending_qty, d.stage)
				for d in run_report(execute, sales_order=order)]

		self.assertEqual(get_rows(), [(None, None, None, None, 2, "To Deliver"), (delivered, billed, 0, 2, 0, "Returned")])
		delivered_again = self.make_sale("Delivery Note", "2026-11-07", 2, **self.against("Sales Order", order))
		self.assertEqual(get_rows(), [(delivered_again, None, 2, None, 2, "To Bill"), (delivered, billed, 0, 2, 0, "Returned")])
		self.assertEqual([(d.delivery_document, d.pending_qty) for d in run_report(execute, stage="Pending")],
			[(delivered_again, 2)])

	def test_delivered_beyond_order(self):
		# The order counts itself billed within its allowance, the Delivery Note doesn't
		order = self.make_sale("Sales Order", "2026-11-03", 2, delivered_qty=2.5, billed_qty=2,
			document={"status": "Completed", "delivery_status": "Delivered"})
		delivered = self.make_sale("Delivery Note", "2026-11-04", 2.5, **self.against("Sales Order", order))

		def get_rows():
			return [(d.delivery_qty, d.invoice_qty, d.pending_qty, d.stage) for d in run_report(execute, sales_order=order)]

		self.assertEqual(get_rows(), [(2.5, None, 2.5, "To Bill")])
		self.make_sale("Sales Invoice", "2026-11-05", 2, **self.against("Delivery Note", delivered))
		self.assertEqual(get_rows(), [(2.5, 2, 0, "Completed"), (None, None, 0.5, "To Bill")])
		self.assertEqual([d.pending_qty for d in run_report(execute, stage="Pending")], [0.5])
		self.make_sale("Sales Invoice", "2026-11-06", 0.5, **self.against("Delivery Note", delivered))
		self.assertEqual(get_rows(), [(2.5, 2, 0, "Completed"), (None, 0.5, 0, "Completed")])

	def test_claims(self):
		# A service billed so far only to the customer, not to the claim customer: delivered, still to bill. A customer
		# invoice of no amount isn't shown, one with an amount is a row of its own, its quantity not counted.
		claim_order = self.make_sale("Sales Order", "2026-11-03", 1, skip_delivery_note=1, is_stock_item=0,
			claim_customer="_Test Customer 1")
		self.make_sale("Sales Invoice", "2026-11-04", 1, skip_delivery_note=1, is_stock_item=0,
			**self.against("Sales Order", claim_order))
		self.assertEqual([(d.delivery_qty, d.invoice_document, d.pending_qty, d.stage)
			for d in run_report(execute, sales_order=claim_order)], [(1, None, 1, "To Bill")])

		discounted = self.make_sale("Sales Invoice", "2026-11-05", 1, skip_delivery_note=1, is_stock_item=0,
			base_net_amount=100, **self.against("Sales Order", claim_order))
		data = run_report(execute, sales_order=claim_order)
		self.assertEqual([(d.delivery_qty, d.invoice_document, d.invoice_qty, d.get("invoice_qty_repeated"), d.pending_qty,
			d.stage) for d in data], [(1, None, None, None, 1, "To Bill"), (None, discounted, None, 1, None, "To Bill")])
		self.assertEqual((data[1].get("order_qty_repeated"), data[1].invoice_days), (1, 2))

		# Billed after depreciation and for the depreciation: one part, billed by the first, the second its own row
		order = self.make_sale("Sales Order", "2026-11-03", 1, skip_delivery_note=1, is_stock_item=0)
		billed = self.make_sale("Sales Invoice", "2026-11-04", 1, skip_delivery_note=1, is_stock_item=0,
			document={"depreciation_type": "After Depreciation Amount"}, **self.against("Sales Order", order))
		depreciation = self.make_sale("Sales Invoice", "2026-11-04", 1, skip_delivery_note=1, is_stock_item=0,
			base_net_amount=50, document={"depreciation_type": "Depreciation Amount Only"},
			**self.against("Sales Order", order))
		data = run_report(execute, sales_order=order)
		self.assertEqual([(d.delivery_qty, d.invoice_document, d.invoice_qty, d.pending_qty, d.stage) for d in data],
			[(1, billed, 1, 0, "Completed"), (None, depreciation, None, None, "Completed")])

		tree = run_report(execute, sales_order=order, tree_view=1)
		self.assertEqual([(d.reference, d.indent, d.get("_excludeFromTotal")) for d in tree],
			[(order, 0, None), (billed, 1, 1), (depreciation, 1, 1)])
		for fieldname in ("order_qty", "delivery_qty", "invoice_qty", "pending_qty"):
			self.assertEqual(sum(d.get(fieldname) or 0 for d in tree if not d.get("_excludeFromTotal")),
				sum(d.get(fieldname) or 0 for d in data), fieldname)

	def test_dates(self):
		s = self.make_sales()

		# Delivered within the dates: by Delivery Notes, invoices that deliver, and Delivery Notes made from invoices
		self.assertEqual([(d.order_document, d.delivery_document, d.invoice_document) for d in run_report(execute,
			date_based_on="delivery", from_date="2026-11-04", to_date="2026-11-06")], [
			(s.partly, s.partly_delivered, s.partly_billed),
			(s.partly, s.partly_delivered, None),
			(s.billed_order, s.delivered_after, s.billed_first),
			(s.service_order, None, s.service_billed),
			(None, None, s.stock_invoice),
		])
		self.assertEqual([d.delivery_document for d in run_report(execute, date_based_on="delivery",
			from_date="2026-11-08", to_date="2026-11-08")], [s.delivered_from_invoice])
		self.assertEqual([(d.invoice_document, d.stage) for d in run_report(execute, date_based_on="invoice",
			from_date="2026-11-04", to_date="2026-11-04")], [
			(s.billed_first, "Completed"), (s.billed_first, "To Deliver (Billed)"), (s.service_billed, "Completed"),
			(s.invoice_first, "Completed"), (s.invoice_first, "To Deliver (Billed)"), (s.stock_invoice, "Completed"),
		])

		# Still pending, however long ago it started
		self.assertEqual([d.stage for d in run_report(execute, stage="Pending", date_based_on="activity",
			from_date="2026-11-20", to_date="2026-11-30")],
			["To Bill", "To Deliver", "To Deliver (Billed)", "To Bill", "To Deliver (Billed)"])

	def test_delay(self):
		# Until delivered, billed or not, else until today
		order = self.make_sale("Sales Order", "2026-11-03", 4, delivery_date="2026-11-05")
		self.make_sale("Delivery Note", "2026-11-08", 3, **self.against("Sales Order", order))
		billed = self.make_sale("Sales Order", "2026-11-03", 2, delivery_date="2026-11-05")
		self.make_sale("Sales Invoice", "2026-11-04", 2, **self.against("Sales Order", billed))

		data = run_report(execute)
		self.assertEqual([(d.stage, d.delay_days, d.total_days) for d in data], [
			("To Bill", 3, 5),
			("To Deliver", date_diff(today(), "2026-11-05"), date_diff(today(), "2026-11-03")),
			("To Deliver (Billed)", date_diff(today(), "2026-11-05"), date_diff(today(), "2026-11-03")),
		])

		# The rest of an order delivered within its allowance: done, not delayed
		allowed = self.make_sale("Sales Order", "2026-11-03", 4, delivery_date="2026-11-05",
			document={"delivery_status": "Delivered"})
		self.make_sale("Delivery Note", "2026-11-08", 3, **self.against("Sales Order", allowed))
		self.assertEqual([(d.stage, d.delay_days, d.total_days) for d in run_report(execute, sales_order=allowed)],
			[("To Bill", 3, 5), ("Completed", None, None)])

	def test_tree_view(self):
		s = self.make_sales()

		data = run_report(execute, tree_view=1)
		self.assertEqual([(d.reference, d.indent, d.get("_excludeFromTotal")) for d in data], [
			(s.partly, 0, None),
			(s.partly_delivered, 1, 1),
			(s.partly_billed, 2, 1),
			(s.billed_order, 0, None),
			(s.delivered_after, 1, 1),
			(s.billed_first, 1, 1),
			(s.service_order, 0, None),
			# The invoice that delivered it, in place of a Delivery Note
			(s.service_billed, 1, 1),
			(s.unbilled_service, 0, None),
			(s.closed_order, 0, None),
			(s.invoice_first, 0, None),
			# Made from the invoice: under it
			(s.delivered_from_invoice, 1, 1),
			(s.stock_invoice, 0, None),
		])
		self.assertEqual([(d.delivery_qty, d.invoice_qty) for d in data[10:12]], [(3, 4), (3, 4)])

		flat_data = run_report(execute)
		for fieldname in ("order_qty", "delivery_qty", "invoice_qty", "pending_qty"):
			self.assertEqual(
				sum(d.get(fieldname) or 0 for d in data if not d.get("_excludeFromTotal")),
				sum(d.get(fieldname) or 0 for d in flat_data),
				fieldname,
			)

	def test_split_lines(self):
		# A Delivery Note splitting the order line (by packing slip or warehouse) and its invoice copying the split: one
		# row while its parts reach the same documents
		order = self.make_sale("Sales Order", "2026-11-03", 10)
		delivered = self.make_sale("Delivery Note", "2026-11-04", 3, **self.against("Sales Order", order))
		against_delivery = self.against("Delivery Note", delivered)
		second_line = self.add_line("Delivery Note", delivered, 4, warehouse=SOURCE)
		self.add_line("Delivery Note", delivered, 2)
		billed = self.make_sale("Sales Invoice", "2026-11-05", 3, **against_delivery)
		self.add_line("Sales Invoice", billed, 4, delivery_note_item=second_line, warehouse=SOURCE)

		data = run_report(execute, sales_order=order)
		self.assertEqual([(d.delivery_document, d.invoice_document, d.order_qty, d.delivery_qty, d.invoice_qty,
			d.get("delivery_qty_repeated"), d.pending_qty, d.stage) for d in data], [
			(delivered, billed, 10, 7, 7, None, 0, "Completed"),
			(delivered, None, None, 2, None, None, 2, "To Bill"),
			(None, None, None, None, None, None, 1, "To Deliver"),
		])

		# The Delivery Note's lines under the order, their invoice's under them
		tree = run_report(execute, sales_order=order, tree_view=1)
		self.assertEqual([(d.reference, d.indent, d.delivery_qty, d.invoice_qty, d.pending_qty, d.stage, d.warehouse)
			for d in tree], [
			(order, 0, 9, 7, 3, "To Deliver", WAREHOUSE),
			(delivered, 1, 9, 7, 2, "To Bill", None),
			(billed, 2, 7, 7, 0, "Completed", None),
		])
		self.assertEqual((tree[0].delivery_document, tree[0].invoice_document), (delivered, billed))
		for fieldname in ("order_qty", "delivery_qty", "invoice_qty", "pending_qty"):
			self.assertEqual(sum(d.get(fieldname) or 0 for d in tree if not d.get("_excludeFromTotal")),
				sum(d.get(fieldname) or 0 for d in data), fieldname)

	def test_supplies(self):
		# Requested, on backorder and received for the order line, by purchase or transfer, of its own item, shown on
		# its first row
		order = self.make_sale("Sales Order", "2026-11-03", 6)
		line = self.against("Sales Order", order)
		request = self.make_purchase("Material Request", 4, document={"material_request_type": "Purchase"}, **line)
		ordered = self.make_purchase("Purchase Order", 3, material_request_item=request, **line)
		self.make_purchase("Purchase Receipt", 2, purchase_order_item=ordered)
		self.make_purchase("Purchase Invoice", 2, purchase_order_item=ordered)
		# Made from the order, closed: what it didn't receive won't come
		ordered_directly = self.make_purchase("Purchase Order", 2, document={"status": "Closed"}, **line)
		self.make_purchase("Purchase Invoice", 1, document={"update_stock": 1}, purchase_order_item=ordered_directly)
		self.make_purchase("Purchase Order", 2, item_code=PLACEHOLDER_ITEM, **line)
		self.make_sale("Delivery Note", "2026-11-10", 2, **line)

		data = run_report(execute, sales_order=order)
		self.assertEqual([(d.stage, d.requested_qty, d.backorder_qty, d.received_qty, d.get("requested_qty_repeated"),
			d.get("received_qty_repeated")) for d in data], [
			("To Bill", 4, 1, 3, None, None),
			("To Deliver", None, None, None, 4, 3),
		])
		fieldnames = [c["fieldname"] for c in execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM,
			"sales_order": order})[0]]
		i = fieldnames.index("order_qty")
		self.assertEqual(fieldnames[i + 1:i + 4], ["requested_qty", "backorder_qty", "received_qty"])

		tree = run_report(execute, sales_order=order, tree_view=1)
		self.assertEqual([(d.requested_qty, d.backorder_qty, d.received_qty) for d in tree], [(4, 1, 3), (None, None, None)])

		# Transferred from another warehouse: in transit until received, or at once
		transferred_order = self.make_sale("Sales Order", "2026-11-03", 3)
		transfer_line = self.against("Sales Order", transferred_order)
		transfer_request = self.make_purchase("Material Request", 3, document={"material_request_type": "Material Transfer"},
			**transfer_line)
		request_links = {"material_request": frappe.db.get_value("Material Request Item", transfer_request, "parent"),
			"material_request_item": transfer_request}
		sent = self.make_purchase("Stock Entry", 2, document={"purpose": "Send to Warehouse"}, **request_links)
		self.make_purchase("Stock Entry", 1, document={"purpose": "Receive at Warehouse"}, ste_detail=sent,
			against_stock_entry=frappe.db.get_value("Stock Entry Detail", sent, "parent"))
		self.make_purchase("Stock Entry", 1, document={"purpose": "Material Transfer"}, **request_links)
		self.assertEqual([(d.requested_qty, d.backorder_qty, d.received_qty)
			for d in run_report(execute, sales_order=transferred_order)], [(3, 1, 2)])

	def test_references_and_packing(self):
		packed = self.make_sale("Sales Order", "2026-11-03", 4, packed_qty=3)
		other = self.make_sale("Sales Order", "2026-11-03", 2, document={"customer": "_Test Customer 1",
			"customer_name": "_Test Customer 1"})

		self.assertEqual([d.order_document for d in run_report(execute, customer="_Test Customer 1")], [other])

		# By start date, found from any line with the value, whatever its date: the order has no cost center, its
		# delivery has, and its invoice made before the order's date
		project_order = self.make_sale("Sales Order", "2026-11-03", 1, document={"project": "_Test Tracker Project"})
		project_billed = self.make_sale("Sales Invoice", "2026-11-04", 1, document={"update_stock": 1, "project":
			"_Test Tracker Project"})
		order = self.make_sale("Sales Order", "2026-11-03", 3, document={"branch": "_Test Branch"})
		delivered = self.make_sale("Delivery Note", "2026-11-04", 2, cost_center="_Test Cost Center 2 - _TC",
			**self.against("Sales Order", order))
		backdated_order = self.make_sale("Sales Order", "2026-11-05", 1)
		backdated_billed = self.make_sale("Sales Invoice", "2026-11-01", 1, cost_center="_Test Cost Center 2 - _TC",
			**self.against("Sales Order", backdated_order))

		dates = {"date_based_on": "start", "from_date": "2026-11-03", "to_date": "2026-11-30"}
		self.assertEqual([(d.order_document, d.invoice_document, d.project)
			for d in run_report(execute, project="_Test Tracker Project", **dates)],
			[(project_order, None, "_Test Tracker Project"), (None, project_billed, "_Test Tracker Project")])
		for filters, expected in [
			({"cost_center": "_Test Cost Center 2 - _TC"}, [(order, delivered, None),
				(backdated_order, None, backdated_billed)]),
			({"branch": "_Test Branch"}, [(order, delivered, None), (order, None, None)]),
			({"branch": "_Test Branch", "cost_center": "_Test Cost Center 2 - _TC"}, [(order, delivered, None)]),
		]:
			self.assertEqual([(d.order_document, d.delivery_document, d.invoice_document)
				for d in run_report(execute, **filters, **dates)], expected, filters)
		self.assertEqual(run_report(execute, project="_Test Tracker Project", date_based_on="start",
			from_date="2026-11-10", to_date="2026-11-30"), [])

		data = run_report(execute)
		self.assertEqual([(d.customer, d.packed_qty) for d in data][:2], [(CUSTOMER, 3), ("_Test Customer 1", None)])
		fieldnames = [c["fieldname"] for c in execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]]
		self.assertEqual(fieldnames[fieldnames.index("order_qty") + 1], "packed_qty")
		fieldnames = [c["fieldname"] for c in execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM,
			"customer": "_Test Customer 1"})[0]]
		self.assertNotIn("packed_qty", fieldnames)
		self.assertEqual(packed, data[0].order_document)

		# By another date, a project's chains whatever their dates, then the rows in the dates: the earlier order's
		# invoice has no project of its own, the other invoice's line has
		earlier_order = self.make_sale("Sales Order", "2026-10-01", 1, document={"project": "_Test Tracker Project"})
		earlier_billed = self.make_sale("Sales Invoice", "2026-11-06", 1, **self.against("Sales Order", earlier_order))
		line_billed = self.make_sale("Sales Invoice", "2026-11-07", 1, document={"update_stock": 1},
			project="_Test Tracker Project")
		self.assertEqual([(d.order_document, d.invoice_document)
			for d in run_report(execute, project="_Test Tracker Project", date_based_on="invoice", from_date="2026-11-03",
				to_date="2026-11-30")],
			[(earlier_order, earlier_billed), (None, project_billed), (None, line_billed)])

	def test_without_dates(self):
		# A project's or document's chains whatever their dates; anything else needs From Date
		project = {"project": "_Test Tracker Project"}
		quoted = self.make_sale("Quotation", "2020-01-01", 2, document={"status": "Open", **project})
		order = self.make_sale("Sales Order", "2026-11-03", 1, document=project)
		self.make_sale("Sales Order", "2026-11-03", 1)

		no_dates = {"from_date": None, "to_date": None}
		self.assertEqual([(d.quotation_document, d.order_document) for d in run_report(execute, **no_dates, **project)],
			[(quoted, None), (None, order)])
		self.assertEqual([d.order_document for d in run_report(execute, **no_dates, sales_order=order)], [order])
		self.assertRaises(frappe.ValidationError, run_report, execute, **no_dates)

	def test_link_filters(self):
		# Other apps' documents the lines name: the claim customer stands in for one here
		patcher = patch("frappe.get_hooks", side_effect=get_hooks_with_link_filters)
		patcher.start()
		self.addCleanup(patcher.stop)

		order = self.make_sale("Sales Order", "2026-11-03", 2, claim_customer="_Test Customer 1")
		delivered = self.make_sale("Delivery Note", "2026-11-04", 2, **self.against("Sales Order", order))
		self.make_sale("Sales Order", "2026-11-03", 1)
		standalone = self.make_sale("Delivery Note", "2026-11-04", 1, claim_customer="_Test Customer 1")
		# Quotation lines have no such field
		self.make_sale("Quotation", "2026-11-01", 1, document={"status": "Open"})

		self.assertEqual([(d.order_document, d.delivery_document) for d in run_report(execute,
			claim_customer="_Test Customer 1", date_based_on="start", from_date="2026-11-01", to_date="2026-11-30")],
			[(order, delivered), (None, standalone)])


def get_hooks_with_link_filters(hook=None, *args, **kwargs):
	if hook == "sales_tracker_link_filters":
		return ["claim_customer"]
	return get_hooks(hook, *args, **kwargs)
