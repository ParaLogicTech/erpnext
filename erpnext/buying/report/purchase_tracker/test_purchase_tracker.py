import frappe
from frappe.utils import add_to_date, date_diff, getdate, today

from erpnext.buying.report.purchase_tracker.purchase_tracker import execute
from erpnext.stock.report.material_transfer_tracker.test_material_transfer_tracker import (
	ALL_DATES,
	ITEM,
	WAREHOUSE,
	OrderTrackerTestCase,
	get_request_item,
	run_report,
)
from erpnext.tests.utils import insert_record, make_restricted_user

SUPPLIER = "_Test Supplier"
OTHER_SUPPLIER = "_Test Supplier 1"

test_dependencies = ["Supplier"]

ITEM_TABLES = {
	"Purchase Order": "Purchase Order Item",
	"Purchase Receipt": "Purchase Receipt Item",
	"Purchase Invoice": "Purchase Invoice Item",
}


class TestPurchaseTracker(OrderTrackerTestCase):
	def make_purchase(self, doctype, date, stock_qty, against=None, request=None, document=None, **item):
		"""A purchase document with one line, against the line of the given document or request"""
		self.creation = add_to_date(self.creation, seconds=1)
		document = {"supplier": SUPPLIER, **(document or {})}
		name = insert_record(doctype, **{
			"company": "_Test Company", "docstatus": 1, "status": "To Bill", "transaction_date": date,
			"posting_date": date, "creation": self.creation,
			"supplier_name": frappe.db.get_value("Supplier", document["supplier"], "supplier_name"), **document,
		})

		links = {}
		if request:
			links.update({"material_request": request, "material_request_item": get_request_item(request)})
		if against:
			against_doctype = (frappe.db.get_value("Purchase Order", against, "name") and "Purchase Order") \
				or (frappe.db.get_value("Purchase Receipt", against, "name") and "Purchase Receipt")
			against_item = frappe.db.get_value(ITEM_TABLES[against_doctype], {"parent": against})
			if against_doctype == "Purchase Order":
				links.update({"purchase_order": against, "purchase_order_item": against_item})
			else:
				order_item = frappe.db.get_value("Purchase Receipt Item", against_item, "purchase_order_item")
				links.update({"purchase_receipt": against, "purchase_receipt_item": against_item,
					"purchase_order_item": order_item})

		insert_record(ITEM_TABLES[doctype], **{
			"parent": name, "parenttype": doctype, "parentfield": "items", "idx": 1, "docstatus": 1,
			"item_code": ITEM, "item_name": ITEM, "warehouse": WAREHOUSE, "uom": "Nos", "stock_uom": "Nos",
			"conversion_factor": 1, "qty": stock_qty, "stock_qty": stock_qty, "received_qty": stock_qty,
			"is_stock_item": 1, "billed_qty": 0, "schedule_date": "2026-11-10", **links, **item,
		})
		return name

	def make_return(self, doctype, date, stock_qty, against, reopen_order):
		against_item = frappe.db.get_value(ITEM_TABLES[doctype], {"parent": against})
		return_field = "purchase_receipt_item" if doctype == "Purchase Receipt" else "purchase_invoice_item"
		return self.make_purchase(doctype, date, -stock_qty,
			document={"is_return": 1, "return_against": against, "reopen_order": reopen_order},
			**{return_field: against_item})

	def make_purchases(self):
		# Ordered in part, received in part, billed in part
		partly = self.make_request("Purchase", 10)
		partly_ordered = self.make_purchase("Purchase Order", "2026-11-03", 8, request=partly, billed_qty=3)
		partly_received = self.make_purchase("Purchase Receipt", "2026-11-05", 5, partly_ordered, billed_qty=3)
		partly_billed = self.make_purchase("Purchase Invoice", "2026-11-07", 3, partly_received)

		# A service billed against the order: received by its invoice
		service_order = self.make_purchase("Purchase Order", "2026-11-03", 4, is_stock_item=0)
		service_billed = self.make_purchase("Purchase Invoice", "2026-11-04", 4, service_order, is_stock_item=0)

		# Billed against the order before it was received
		billed_order = self.make_purchase("Purchase Order", "2026-11-03", 5)
		billed_first = self.make_purchase("Purchase Invoice", "2026-11-04", 5, billed_order)

		closed_order = self.make_purchase("Purchase Order", "2026-11-03", 3, document={"status": "Closed"})

		stock_invoice = self.make_purchase("Purchase Invoice", "2026-11-04", 6, document={"update_stock": 1})
		bare_invoice = self.make_purchase("Purchase Invoice", "2026-11-04", 2)

		self.make_purchase("Purchase Order", "2026-11-03", 1, document={"docstatus": 0})

		return frappe._dict(locals())

	def test_stages(self):
		p = self.make_purchases()

		data = run_report(execute)
		self.assertEqual([
			(d.request_document, d.order_document, d.receipt_document, d.invoice_document, d.request_qty, d.order_qty,
				d.receipt_qty, d.invoice_qty, d.pending_qty, d.stage)
			for d in data
		], [
			(p.partly, p.partly_ordered, p.partly_received, p.partly_billed, 10, 8, 5, 3, 0, "Billed"),
			(p.partly, p.partly_ordered, p.partly_received, None, None, None, None, None, 2, "To Bill"),
			(p.partly, p.partly_ordered, None, None, None, None, None, None, 3, "To Receive"),
			(p.partly, None, None, None, None, None, None, None, 2, "To Order"),
			# A receipt made by its invoice has no document of its own
			(None, p.service_order, None, p.service_billed, None, 4, 4, 4, 0, "Billed"),
			# Billed before it was received: still to receive
			(None, p.billed_order, None, p.billed_first, None, 5, None, 5, 5, "To Receive (Billed)"),
			(None, p.closed_order, None, None, None, 3, None, None, 0, "Closed"),
			(None, None, None, p.stock_invoice, None, None, 6, 6, 0, "Billed"),
			(None, None, None, p.bare_invoice, None, None, None, 2, 2, "To Receive (Billed)"),
		])

		columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]
		fieldnames = [c["fieldname"] for c in columns]
		self.assertNotIn("first_qty", fieldnames)
		self.assertEqual(columns[0]["label"], "Start Date")
		self.assertEqual([c["label"] for c in columns if c["fieldname"] in ("request_qty", "order_qty")],
			["Requested", "Ordered"])
		self.assertEqual(data[4].receipt_date, getdate("2026-11-04"))
		# Received by its invoice: both count from the order
		self.assertEqual((data[4].receipt_days, data[4].invoice_days), (1, 1))
		self.assertEqual([(d.get("request_qty_repeated"), d.get("order_qty_repeated")) for d in data[:4]],
			[(None, None), (10, 8), (10, 8), (10, None)])

		pending = run_report(execute, stage="Pending")
		self.assertEqual([(d.stage, d.pending_qty) for d in pending], [
			("To Bill", 2), ("To Receive", 3), ("To Order", 2), ("To Receive (Billed)", 5), ("To Receive (Billed)", 2),
		])
		# What arrived: received, billed or both
		self.assertEqual([(d.order_document, d.stage) for d in run_report(execute, stage="Received")], [
			(p.partly_ordered, "Billed"), (p.partly_ordered, "To Bill"), (p.service_order, "Billed"), (None, "Billed"),
		])

		stopped = self.make_request("Purchase", 3, status="Stopped")
		# Stopped requests and closed documents under one filter, each keeping its label
		self.assertEqual([(d.request_document, d.order_document, d.stage) for d in run_report(execute, stage="Closed")],
			[(stopped, None, "Stopped"), (None, p.closed_order, "Closed")])

		# The chains through an order, from its request on
		self.assertEqual([(d.request_document, d.order_document, d.stage)
			for d in run_report(execute, purchase_order=p.partly_ordered)],
			[(p.partly, p.partly_ordered, "Billed"), (p.partly, p.partly_ordered, "To Bill"),
				(p.partly, p.partly_ordered, "To Receive")])
		self.assertEqual([(d.order_document, d.invoice_document) for d in run_report(execute,
			purchase_order=p.billed_order)], [(p.billed_order, p.billed_first)])

	def test_dates(self):
		p = self.make_purchases()

		# Rows through a receipt within the dates, whenever their chain started
		self.assertEqual([(d.order_document, d.receipt_document, d.invoice_document, d.stage) for d in run_report(execute,
			date_based_on="receipt", from_date="2026-11-05", to_date="2026-11-05")], [
			(p.partly_ordered, p.partly_received, p.partly_billed, "Billed"),
			(p.partly_ordered, p.partly_received, None, "To Bill"),
		])
		# Received by their invoices
		self.assertEqual([(d.order_document, d.invoice_document) for d in run_report(execute,
			date_based_on="receipt", from_date="2026-11-04", to_date="2026-11-04")],
			[(p.service_order, p.service_billed), (None, p.stock_invoice)])
		self.assertEqual([d.invoice_document for d in run_report(execute, date_based_on="invoice",
			from_date="2026-11-07", to_date="2026-11-30")], [p.partly_billed])

		# Anything that happened within the dates
		self.assertEqual([(d.order_document, d.invoice_document, d.stage) for d in run_report(execute,
			date_based_on="activity", from_date="2026-11-04", to_date="2026-11-04")], [
			(p.service_order, p.service_billed, "Billed"),
			(p.billed_order, p.billed_first, "To Receive (Billed)"),
			(None, p.stock_invoice, "Billed"),
			(None, p.bare_invoice, "To Receive (Billed)"),
		])
		self.assertEqual([(d.request_document, d.stage) for d in run_report(execute, date_based_on="activity",
			from_date="2026-11-02", to_date="2026-11-02")],
			[(p.partly, "Billed"), (p.partly, "To Bill"), (p.partly, "To Receive"), (p.partly, "To Order")])

		# A picked order's chains, by their activity within the dates
		for date, expected in [("2026-11-05", [p.partly_received, p.partly_received]), ("2026-11-20", [])]:
			self.assertEqual([d.receipt_document for d in run_report(execute, date_based_on="activity",
				purchase_order=p.partly_ordered, from_date=date, to_date=date)], expected, date)

		# Still pending, however long ago it started
		for date_based_on in ("start", "activity"):
			self.assertEqual([(d.request_document, d.stage) for d in run_report(execute, stage="Pending",
				date_based_on=date_based_on, from_date="2026-11-20", to_date="2026-11-30")], [
				(p.partly, "To Bill"), (p.partly, "To Receive"), (p.partly, "To Order"), (None, "To Receive (Billed)"),
				(None, "To Receive (Billed)"),
			], date_based_on)
		self.assertEqual(run_report(execute, from_date="2026-11-20", to_date="2026-11-30"), [])

	def test_delay(self):
		# After the row's Required By (the order's) until the item was received, billed or not, else until today; none for
		# a closed order's rest
		late = self.make_request("Purchase", 4, schedule_date="2026-11-05")
		order = self.make_purchase("Purchase Order", "2026-11-03", 4, request=late)
		received = self.make_purchase("Purchase Receipt", "2026-11-12", 3, order)
		self.make_purchase("Purchase Invoice", "2026-11-20", 3, received)
		closed = self.make_purchase("Purchase Order", "2026-11-03", 2, document={"status": "Closed"},
			schedule_date="2026-11-04")

		data = run_report(execute)
		self.assertEqual([(d.order_document, d.stage, d.schedule_date, d.delay_days, d.total_days) for d in data], [
			(order, "Billed", getdate("2026-11-10"), 2, 10),
			(order, "To Receive", getdate("2026-11-10"), date_diff(today(), "2026-11-10"), date_diff(today(), "2026-11-02")),
			(closed, "Closed", getdate("2026-11-04"), None, None),
		])

		tree = run_report(execute, tree_view=1)
		self.assertEqual(tree[0].delay_days, date_diff(today(), "2026-11-05"))

	def test_billed_before_receipt(self):
		# Received after it was billed against the order: the received part pairs with the bill
		order = self.make_purchase("Purchase Order", "2026-11-03", 5)
		billed = self.make_purchase("Purchase Invoice", "2026-11-04", 5, order)
		received = self.make_purchase("Purchase Receipt", "2026-11-06", 3, order)

		self.assertEqual([(d.receipt_document, d.invoice_document, d.receipt_qty, d.pending_qty, d.stage)
			for d in run_report(execute)], [
			(received, billed, 3, 0, "Billed"),
			(None, billed, None, 2, "To Receive (Billed)"),
		])

	def test_returns(self):
		# A return that doesn't reopen the order leaves it done, one that does takes back what it returned
		order = self.make_purchase("Purchase Order", "2026-11-03", 5)
		received = self.make_purchase("Purchase Receipt", "2026-11-04", 5, order)
		self.make_return("Purchase Receipt", "2026-11-05", 2, received, reopen_order=1)
		self.make_return("Purchase Receipt", "2026-11-06", 1, received, reopen_order=0)
		billed = self.make_purchase("Purchase Invoice", "2026-11-07", 3, received)
		self.make_return("Purchase Invoice", "2026-11-08", 1, billed, reopen_order=1)

		self.assertEqual([(d.order_qty, d.receipt_qty, d.invoice_qty, d.pending_qty, d.stage)
			for d in run_report(execute)], [(5, 3, 2, 0, "Billed"), (None, None, None, 0, "Returned"),
			(None, None, None, 2, "To Receive")])

	def test_returned_in_full(self):
		order = self.make_purchase("Purchase Order", "2026-11-03", 2)
		received = self.make_purchase("Purchase Receipt", "2026-11-04", 2, order)
		debited = self.make_purchase("Purchase Invoice", "2026-11-05", 2, received)
		self.make_return("Purchase Invoice", "2026-11-06", 2, debited, reopen_order=1)
		billed = self.make_purchase("Purchase Invoice", "2026-11-07", 2, received)

		returned_order = self.make_purchase("Purchase Order", "2026-11-03", 1)
		returned = self.make_purchase("Purchase Receipt", "2026-11-04", 1, returned_order)
		self.make_return("Purchase Receipt", "2026-11-05", 1, returned, reopen_order=1)

		self.assertEqual([(d.receipt_document, d.invoice_document, d.receipt_qty, d.invoice_qty, d.pending_qty, d.stage)
			for d in run_report(execute)], [
			(received, debited, 2, 0, 0, "Debited"),
			(received, billed, None, 2, 0, "Billed"),
			(returned, None, 0, None, 0, "Returned"),
			(None, None, None, None, 1, "To Receive"),
		])

	def test_received_beyond_order(self):
		# The order counts itself billed, the receipt doesn't
		order = self.make_purchase("Purchase Order", "2026-11-03", 2, billed_qty=2)
		received = self.make_purchase("Purchase Receipt", "2026-11-04", 2.5, order)
		billed = self.make_purchase("Purchase Invoice", "2026-11-05", 2, received)

		self.assertEqual([(d.invoice_document, d.receipt_qty, d.pending_qty, d.stage) for d in run_report(execute)],
			[(billed, 2.5, 0, "Billed"), (None, None, 0.5, "To Bill")])
		self.assertEqual([d.pending_qty for d in run_report(execute, stage="Pending")], [0.5])

	def test_ordered_beyond_request(self):
		request = self.make_request("Purchase", 4)
		order = self.make_purchase("Purchase Order", "2026-11-03", 6, request=request)

		self.assertEqual([(d.request_qty, d.order_qty, d.pending_qty, d.stage) for d in run_report(execute)],
			[(4, 6, 6, "To Receive")])

		received = self.make_purchase("Purchase Receipt", "2026-11-04", 2, order)
		self.make_purchase("Purchase Invoice", "2026-11-05", 2, received)
		self.assertEqual([(d.receipt_qty, d.invoice_qty, d.pending_qty, d.stage) for d in run_report(execute)],
			[(2, 2, 0, "Billed"), (None, None, 4, "To Receive")])
		self.assertEqual([d.pending_qty for d in run_report(execute, stage="Pending")], [4])

	def test_tree_view(self):
		p = self.make_purchases()

		data = run_report(execute, tree_view=1)
		self.assertEqual([(d.reference, d.indent, d.get("_excludeFromTotal")) for d in data[:8]], [
			(p.partly, 0, None),
			(p.partly_ordered, 1, 1),
			(p.partly_received, 2, 1),
			(p.partly_billed, 3, 1),
			(p.service_order, 0, None),
			# The invoice that received it, in place of a receipt
			(p.service_billed, 1, 1),
			(p.billed_order, 0, None),
			(p.billed_first, 1, 1),
		])
		self.assertEqual((data[5].receipt_qty, data[5].invoice_qty), (4, 4))
		self.assertEqual([(d.receipt_days, d.invoice_days) for d in data[4:6]], [(1, 1), (1, 1)])
		self.assertEqual([(d.reference, d.indent, d.get("_excludeFromTotal")) for d in data[-2:]],
			[(p.stock_invoice, 0, None), (p.bare_invoice, 0, None)])

		flat_data = run_report(execute)
		for fieldname in ("request_qty", "order_qty", "receipt_qty", "invoice_qty", "pending_qty"):
			self.assertEqual(
				sum(d.get(fieldname) or 0 for d in data if not d.get("_excludeFromTotal")),
				sum(d.get(fieldname) or 0 for d in flat_data),
				fieldname,
			)

	def test_supplier(self):
		request = self.make_request("Purchase", 4)
		self.make_purchase("Purchase Order", "2026-11-03", 3, request=request)
		other = self.make_purchase("Purchase Order", "2026-11-03", 2, document={"supplier": OTHER_SUPPLIER},
			supplier_quotation="_Test Supplier Quotation")

		data = run_report(execute)
		self.assertEqual([d.supplier for d in data], [SUPPLIER, None, OTHER_SUPPLIER])
		self.assertEqual(data[2].supplier_name, frappe.db.get_value("Supplier", OTHER_SUPPLIER, "supplier_name"))
		# Reference columns show when a row has a value
		for supplier, shown in [(SUPPLIER, False), (OTHER_SUPPLIER, True)]:
			columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM, "supplier": supplier})[0]
			fieldnames = [c["fieldname"] for c in columns]
			self.assertEqual("supplier_quotation" in fieldnames, shown, supplier)
			# Request columns when a row has a request
			self.assertEqual("request_document" in fieldnames, not shown, supplier)
			self.assertEqual("order_days" in fieldnames, not shown, supplier)
		self.assertEqual([d.order_document for d in run_report(execute, supplier=OTHER_SUPPLIER)], [other])

		# Supplier Name shows when suppliers are named by a naming series
		self.addCleanup(frappe.db.set_default, "supp_master_name", frappe.db.get_default("supp_master_name"))
		for value, shown in [("Supplier Name", False), ("Naming Series", True)]:
			frappe.db.set_default("supp_master_name", value)
			columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]
			self.assertEqual("supplier_name" in [c["fieldname"] for c in columns], shown, value)

	def test_user_permissions(self):
		allowed = self.make_purchase("Purchase Order", "2026-11-03", 3)
		self.make_purchase("Purchase Order", "2026-11-03", 2, document={"supplier": OTHER_SUPPLIER})
		allowed_invoice = self.make_purchase("Purchase Invoice", "2026-11-04", 1)
		self.make_purchase("Purchase Invoice", "2026-11-04", 1, document={"supplier": OTHER_SUPPLIER})
		self.assertEqual(len(run_report(execute)), 4)

		# Chains start only at the documents the user may read
		make_restricted_user(self, ["Purchase User", "Accounts User"], "Supplier", SUPPLIER)
		self.assertEqual([(d.order_document, d.invoice_document) for d in run_report(execute)],
			[(allowed, None), (None, allowed_invoice)])
