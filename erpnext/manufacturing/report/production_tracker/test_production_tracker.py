from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, date_diff, getdate, today

from erpnext.manufacturing.report.production_tracker.production_tracker import execute
from erpnext.stock.report.material_transfer_tracker.test_material_transfer_tracker import (
	ALL_DATES,
	ITEM,
	WAREHOUSE,
	OrderTrackerTestCase,
	get_request_item,
	run_report,
)
from erpnext.stock.report.order_tracker import get_dimension_fields
from erpnext.tests.utils import insert_record

CUSTOMER = "_Test Customer"
# Before a test patches it
get_hooks = frappe.get_hooks

test_dependencies = ["Customer"]


class TestProductionTracker(OrderTrackerTestCase):
	def make_work_order(self, date, qty, request=None, **values):
		"""A Work Order as its status updates leave it: the report reads its quantities and statuses"""
		self.creation = add_to_date(self.creation, seconds=1)
		links = {}
		if request:
			links = {"material_request": request, "material_request_item": get_request_item(request)}

		return insert_record("Work Order", **{
			"company": "_Test Company", "docstatus": 1, "status": "Not Started", "transaction_date": date,
			"creation": self.creation, "production_item": ITEM, "item_name": ITEM, "qty": qty, "stock_uom": "Nos",
			"fg_warehouse": WAREHOUSE, "production_status": "To Produce", "packing_status": "Not Applicable",
			"subcontracting_status": "Not Applicable", "packing_slip_required": 1, **links, **values,
		})

	def make_order(self, qty, status="To Deliver and Bill"):
		"""A Sales Order line, standing for another app's order"""
		self.creation = add_to_date(self.creation, seconds=1)
		name = insert_record("Sales Order", **{
			"company": "_Test Company", "docstatus": 1, "status": status, "transaction_date": "2026-11-02",
			"creation": self.creation, "customer": CUSTOMER,
		})
		line = insert_record("Sales Order Item", **{
			"parent": name, "parenttype": "Sales Order", "parentfield": "items", "idx": 1, "docstatus": 1,
			"item_code": ITEM, "item_name": ITEM, "warehouse": WAREHOUSE, "uom": "Nos", "stock_uom": "Nos",
			"conversion_factor": 1, "qty": qty, "stock_qty": qty, "delivery_date": "2026-11-10",
		})
		return name, line

	def make_manufacture_entry(self, work_order, date, purpose="Manufacture"):
		insert_record("Stock Entry", **{
			"company": "_Test Company", "docstatus": 1, "purpose": purpose, "posting_date": date,
			"work_order": work_order,
		})

	def make_packing_slip(self, work_order, date, qty):
		name = insert_record("Packing Slip", **{"company": "_Test Company", "docstatus": 1, "posting_date": date})
		insert_record("Packing Slip Item", **{
			"parent": name, "parenttype": "Packing Slip", "parentfield": "items", "idx": 1, "docstatus": 1,
			"item_code": ITEM, "qty": qty, "stock_qty": qty, "work_order": work_order,
		})

	def make_work_orders(self):
		# Planned in part, produced in part, packed in part
		requested = self.make_request("Manufacture", 10)
		producing = self.make_work_order("2026-11-03", 8, request=requested, status="In Process", completed_qty=5,
			packed_qty=3, packing_status="To Pack", actual_end_date=None, last_packing_date="2026-11-06",
			material_transferred_for_manufacturing=6)
		self.make_manufacture_entry(producing, "2026-11-03", "Material Transfer for Manufacture")
		self.make_manufacture_entry(producing, "2026-11-04")
		self.make_manufacture_entry(producing, "2026-11-05")
		self.make_packing_slip(producing, "2026-11-06", 3)

		# Produced, packed in part, some rejected
		packing = self.make_work_order("2026-11-04", 6, status="To Pack", completed_qty=6, packed_qty=4,
			rejected_qty=1, production_status="Produced", packing_status="To Pack", actual_end_date="2026-11-05",
			last_packing_date="2026-11-07", customer=CUSTOMER, sales_order="_Test Sales Order")
		self.make_manufacture_entry(packing, "2026-11-05")
		self.make_packing_slip(packing, "2026-11-07", 4)

		# Not packed: done once produced, process loss included
		unpacked = self.make_work_order("2026-11-04", 6, status="Completed", completed_qty=5, process_loss_qty=1,
			production_status="Produced", packing_slip_required=0, actual_end_date="2026-11-08")
		self.make_manufacture_entry(unpacked, "2026-11-08")

		# Stopping leaves the statuses done, whatever is left
		stopped = self.make_work_order("2026-11-05", 4, status="Stopped", completed_qty=1, reconciled_qty=1,
			production_status="Produced", packing_status="Not Applicable")
		reconciled = self.make_work_order("2026-11-05", 2, status="Stopped", completed_qty=2, packed_qty=1,
			reconciled_qty=1, production_status="Produced", packing_status="Packed")

		self.make_work_order("2026-11-05", 3, docstatus=0, status="Draft")

		return frappe._dict(locals())

	def test_stages(self):
		p = self.make_work_orders()

		data = run_report(execute)
		self.assertEqual([
			(d.request_document, d.work_order_document, d.request_qty, d.work_order_qty, d.transferred_qty,
				d.produced_qty, d.process_loss_qty, d.packed_qty, d.rejected_qty, d.reconciled_qty, d.pending_qty, d.stage)
			for d in data
		], [
			(p.requested, p.producing, 10, 8, 6, 5, None, 3, None, None, 5, "To Produce"),
			(p.requested, None, None, None, None, None, None, None, None, None, 2, "To Plan"),
			(None, p.packing, None, 6, None, 6, None, 4, 1, None, 1, "To Pack"),
			(None, p.unpacked, None, 6, None, 5, 1, None, None, None, 0, "Completed"),
			(None, p.stopped, None, 4, None, 1, None, None, None, 1, 0, "Stopped"),
			(None, p.reconciled, None, 2, None, 2, None, 1, None, 1, 0, "Completed"),
		])
		self.assertEqual(data[1].request_qty_repeated, 10)

		columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]
		self.assertEqual([c["label"] for c in columns if c["fieldname"].endswith("_qty")], [
			"Requested", "Planned", "Transferred", "Produced", "Process Loss", "Packed", "Rejected", "Reconciled",
			"Pending",
		])

		# Request columns only when a row has a request
		columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM, "work_order": p.packing})[0]
		self.assertEqual([c["label"] for c in columns if c["fieldname"].startswith(("request_", "work_order_"))],
			["Planned", "Work Order", "Planned On"])
		# Transfer columns only when a row has a transfer
		fieldnames = [c["fieldname"] for c in columns]
		i = fieldnames.index("work_order_date") + 1
		self.assertEqual(fieldnames[i:i + 4], ["production_date", "production_days", "packing_date", "packing_days"])
		self.assertNotIn("transferred_qty", fieldnames)

		# Transferred, produced and packed on the last entry and slip, each counting from the date before
		self.assertEqual([(d.transfer_date, d.transfer_days, d.production_date, d.production_days, d.packing_date,
			d.packing_days) for d in data[:3]], [
			(getdate("2026-11-03"), 0, getdate("2026-11-05"), 2, getdate("2026-11-06"), 1),
			(None, None, None, None, None, None),
			(None, None, getdate("2026-11-05"), 1, getdate("2026-11-07"), 2),
		])

		self.assertEqual([(d.work_order_document, d.stage, d.pending_qty) for d in run_report(execute, stage="Pending")],
			[(p.producing, "To Produce", 5), (None, "To Plan", 2), (p.packing, "To Pack", 1)])
		self.assertEqual([d.work_order_document for d in run_report(execute, stage="To Pack")], [p.packing])
		self.assertEqual([d.work_order_document for d in run_report(execute, stage="Completed")],
			[p.unpacked, p.reconciled])
		self.assertEqual([d.work_order_document for d in run_report(execute, stage="Closed")], [p.stopped])

		# The chains through a Work Order, from its request on
		self.assertEqual([(d.request_document, d.work_order_document) for d in run_report(execute,
			work_order=p.producing)], [(p.requested, p.producing)])

		self.assertEqual([(d.customer, d.sales_order) for d in run_report(execute, customer=CUSTOMER)],
			[(CUSTOMER, "_Test Sales Order")])
		self.assertEqual([d.work_order_document for d in run_report(execute, sales_order="_Test Sales Order")],
			[p.packing])

	def test_dates(self):
		p = self.make_work_orders()

		def get_work_orders(date_based_on, from_date, to_date, **filters):
			return [d.work_order_document for d in run_report(execute, date_based_on=date_based_on,
				from_date=from_date, to_date=to_date, **filters)]

		self.assertEqual(get_work_orders("work_order", "2026-11-04", "2026-11-04"), [p.packing, p.unpacked])
		# By any Manufacture entry or Packing Slip within the dates, not only the last
		self.assertEqual(get_work_orders("production", "2026-11-04", "2026-11-04"), [p.producing])
		self.assertEqual(get_work_orders("production", "2026-11-05", "2026-11-05"), [p.producing, p.packing])
		self.assertEqual(get_work_orders("packing", "2026-11-07", "2026-11-30"), [p.packing])

		# Anything that happened within the dates
		self.assertEqual(get_work_orders("activity", "2026-11-06", "2026-11-08"), [p.producing, p.packing, p.unpacked])
		self.assertEqual(get_work_orders("activity", "2026-11-02", "2026-11-02"), [p.producing, None])

		# A picked Work Order by its activity within the dates
		for date, expected in [("2026-11-06", [p.producing]), ("2026-11-20", [])]:
			self.assertEqual(get_work_orders("activity", date, date, work_order=p.producing), expected, date)

		# Still pending, however long ago it started
		self.assertEqual(get_work_orders("activity", "2026-11-20", "2026-11-30", stage="Pending"),
			[p.producing, None, p.packing])
		self.assertEqual(get_work_orders("start", "2026-11-20", "2026-11-30"), [])

		# A material transfer is activity too
		frappe.db.set_value("Material Request", p.requested, "transaction_date", "2026-10-01")
		frappe.db.set_value("Work Order", p.producing, "transaction_date", "2026-10-01")
		self.assertEqual(get_work_orders("activity", "2026-11-03", "2026-11-03"), [p.producing])

	def test_delay(self):
		# Until it was packed, or produced when it isn't packed, else until today; none for a stopped one
		late = self.make_work_order("2026-11-03", 2, status="Completed", completed_qty=2, packed_qty=2,
			production_status="Produced", packing_status="Packed", actual_end_date="2026-11-06",
			last_packing_date="2026-11-09", expected_delivery_date="2026-11-05")
		unpacked = self.make_work_order("2026-11-03", 2, status="Completed", completed_qty=2, packing_slip_required=0,
			production_status="Produced", actual_end_date="2026-11-08", expected_delivery_date="2026-11-05")
		open_order = self.make_work_order("2026-11-03", 2, expected_delivery_date="2026-11-05")
		stopped = self.make_work_order("2026-11-03", 2, status="Stopped", production_status="Not Applicable",
			expected_delivery_date="2026-11-05")
		requested = self.make_request("Manufacture", 2, schedule_date="2026-11-04")
		requested_order = self.make_work_order("2026-11-03", 2, request=requested, expected_delivery_date="2026-11-10")

		# Late after the row's Required By: the Work Order's expected delivery, else its request's; total from the start
		self.assertEqual([(d.work_order_document, d.schedule_date, d.delay_days, d.total_days)
			for d in run_report(execute)], [
			(requested_order, getdate("2026-11-10"), date_diff(today(), "2026-11-10"), date_diff(today(), "2026-11-02")),
			(late, getdate("2026-11-05"), 4, 6),
			(unpacked, getdate("2026-11-05"), 3, 5),
			(open_order, getdate("2026-11-05"), date_diff(today(), "2026-11-05"), date_diff(today(), "2026-11-03")),
			(stopped, getdate("2026-11-05"), None, None),
		])
		tree = run_report(execute, tree_view=1)
		self.assertEqual((tree[0].reference, tree[0].schedule_date, tree[0].delay_days),
			(requested, getdate("2026-11-04"), date_diff(today(), "2026-11-04")))

	def test_tree_view(self):
		requested = self.make_request("Manufacture", 10)
		first = self.make_work_order("2026-11-03", 4, request=requested, status="Completed", completed_qty=4,
			packed_qty=4, production_status="Produced", packing_status="Packed")
		second = self.make_work_order("2026-11-04", 4, request=requested, status="In Process", completed_qty=1,
			reconciled_qty=1)

		data = run_report(execute, tree_view=1)
		self.assertEqual([(d.reference, d.indent, d.get("_excludeFromTotal"), d.produced_qty, d.packed_qty,
			d.reconciled_qty, d.pending_qty, d.stage) for d in data], [
			(requested, 0, None, 5, 4, 1, 5, "To Plan"),
			(first, 1, 1, 4, 4, None, 0, "Completed"),
			(second, 1, 1, 1, None, 1, 3, "To Produce"),
		])

		flat_data = run_report(execute)
		for fieldname in ("request_qty", "work_order_qty", "produced_qty", "packed_qty", "reconciled_qty", "pending_qty"):
			self.assertEqual(
				sum(d.get(fieldname) or 0 for d in data if not d.get("_excludeFromTotal")),
				sum(d.get(fieldname) or 0 for d in flat_data),
				fieldname,
			)

	def test_orders_from_other_apps(self):
		patcher = patch("frappe.get_hooks", side_effect=get_hooks_with_order_sources)
		patcher.start()
		self.addCleanup(patcher.stop)

		order, line = self.make_order(10)
		producing = self.make_work_order("2026-11-03", 6, sales_order_item=line, status="In Process", completed_qty=2,
			packed_qty=2)
		# Another on the line (a sub-assembly, say): each counts its own quantity
		second = self.make_work_order("2026-11-04", 6, sales_order_item=line)
		unplanned, _ = self.make_order(5)
		closed, _ = self.make_order(3, status="Closed")
		completed, _ = self.make_order(2, status="Completed")

		# An order of another type; a Work Order made from it and a request goes under the order
		self.creation = add_to_date(self.creation, seconds=1)
		plan = insert_record("Production Plan", **{"company": "_Test Company", "docstatus": 1, "status": "Submitted",
			"posting_date": "2026-11-02", "creation": self.creation})
		plan_line = insert_record("Production Plan Item", **{"parent": plan, "parenttype": "Production Plan",
			"parentfield": "po_items", "idx": 1, "docstatus": 1, "item_code": ITEM, "planned_qty": 4, "stock_uom": "Nos",
			"warehouse": WAREHOUSE})
		requested = self.make_request("Manufacture", 4)
		planned = self.make_work_order("2026-11-03", 4, request=requested, production_plan_item=plan_line)

		data = run_report(execute)
		self.assertEqual([(d.order_doctype, d.order_document, d.request_document, d.work_order_document, d.order_qty,
			d.work_order_qty, d.pending_qty, d.stage) for d in data], [
			("Sales Order", order, None, producing, 10, 6, 4, "To Produce"),
			("Sales Order", order, None, second, None, 6, 6, "To Produce"),
			("Sales Order", unplanned, None, None, 5, None, 5, "To Plan"),
			("Sales Order", closed, None, None, 3, None, 0, "Closed"),
			("Sales Order", completed, None, None, 2, None, 0, "Completed"),
			("Production Plan", plan, None, planned, 4, 4, 4, "To Produce"),
			(None, None, requested, None, None, None, 4, "To Plan"),
		])

		columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]
		order_column = next(c for c in columns if c["fieldname"] == "order_document")
		self.assertEqual((order_column["label"], order_column["fieldtype"], order_column["options"]),
			("Order", "Dynamic Link", "order_doctype"))

		self.assertEqual([(d.order_document, d.work_order_document) for d in run_report(execute, work_order=second)],
			[(order, second)])
		self.assertEqual([d.work_order_document for d in run_report(execute, test_order=order)], [producing, second])
		self.assertEqual([(d.order_document, d.stage) for d in run_report(execute, stage="Pending")], [
			(order, "To Produce"), (order, "To Produce"), (unplanned, "To Plan"), (plan, "To Produce"),
			(None, "To Plan"),
		])

		tree = run_report(execute, tree_view=1)
		self.assertEqual([(d.reference_type, d.reference, d.indent) for d in tree[:3]],
			[("Sales Order", order, 0), ("Work Order", producing, 1), ("Work Order", second, 1)])


def get_hooks_with_order_sources(hook=None, *args, **kwargs):
	if hook == "update_production_tracker_stages":
		return ["erpnext.manufacturing.report.production_tracker.test_production_tracker.add_order_sources"]
	return get_hooks(hook, *args, **kwargs)


def add_order_sources(stages):
	"""Sales Order and Production Plan lines, standing for other apps' orders of two types"""
	order = next(stage for stage in stages if stage["key"] == "order")
	order["sources"] += [
		{
			"doctype": "Sales Order",
			"item_doctype": "Sales Order Item",
			"fields": {
				"date": "p.transaction_date",
				"qty": "i.stock_qty",
				"item_code": "i.item_code",
				"item_name": "i.item_name",
				"warehouse": "i.warehouse",
				"company": "p.company",
				"uom": "i.uom",
				"stock_uom": "i.stock_uom",
				"conversion_factor": "i.conversion_factor",
				"alt_uom": None,
				"alt_uom_size": "1",
				"schedule_date": "i.delivery_date",
				"customer": "p.customer",
				"customer_name": "p.customer_name",
				"sales_order": "p.name",
				**get_dimension_fields("Sales Order", "Sales Order Item"),
				"stopped": "p.status = 'Closed'",
				"status": "p.status",
			},
			"document_filter": "test_order",
			"work_order_field": "sales_order_item",
		},
		{
			"doctype": "Production Plan",
			"item_doctype": "Production Plan Item",
			"fields": {
				"date": "p.posting_date",
				"qty": "i.planned_qty",
				"item_code": "i.item_code",
				"item_name": None,
				"warehouse": "i.warehouse",
				"company": "p.company",
				"uom": "i.stock_uom",
				"stock_uom": "i.stock_uom",
				"conversion_factor": "1",
				"alt_uom": None,
				"alt_uom_size": "1",
				"schedule_date": None,
				"customer": None,
				"customer_name": None,
				"sales_order": None,
				**get_dimension_fields("Production Plan", "Production Plan Item"),
				"stopped": "p.status = 'Closed'",
				"status": "p.status",
			},
			"work_order_field": "production_plan_item",
		},
	]
