import frappe

from erpnext.stock.report.material_issue_tracker.material_issue_tracker import execute
from erpnext.stock.report.material_transfer_tracker.test_material_transfer_tracker import (
	ALL_DATES,
	ITEM,
	SOURCE,
	WAREHOUSE,
	OrderTrackerTestCase,
	run_report,
)
from erpnext.tests.utils import insert_record, make_restricted_user

COST_CENTER = "_Test Cost Center - _TC"
OTHER_COST_CENTER = "_Test Cost Center 2 - _TC"
OTHER_PROJECT = "_Test Project 1"

test_dependencies = ["Project", "Cost Center"]


class TestMaterialIssueTracker(OrderTrackerTestCase):
	def test_issues(self):
		sales_order = insert_record("Sales Order", company="_Test Company", docstatus=1, transaction_date="2026-10-30")
		partly = self.make_request("Material Issue", 5, project="_Test Project", sales_order=sales_order)
		issued = self.make_stock_entry("Material Issue", "2026-11-04", 3, partly)
		unrequested = self.make_stock_entry("Material Issue", "2026-11-03", 2)

		data = run_report(execute)
		self.assertEqual([
			(d.request_document, d.issue_document, d.first_qty, d.issue_qty, d.pending_qty, d.stage)
			for d in data
		], [
			(partly, issued, 5, 3, 0, "Issued"),
			(partly, None, 5, None, 2, "To Issue"),
			(None, unrequested, 2, 2, 0, "Issued"),
		])
		self.assertEqual((data[0].issue_days, data[0].project, data[0].sales_order), (2, "_Test Project", sales_order))
		self.assertEqual(data[2].warehouse, SOURCE)

		completion = frappe.get_doc("Material Request", partly).get_completion_data()
		self.assertEqual(sum(d.issue_qty or 0 for d in data[:2]), sum(completion.received_qty_map.values()))

		# Like the request itself, a line naming the request's row but not the request doesn't count
		self.make_stock_entry("Material Issue", "2026-11-05", 1, partly, material_request=None)
		self.assertEqual([d.issue_qty for d in run_report(execute) if d.request_document == partly], [3, None])
		completion = frappe.get_doc("Material Request", partly).get_completion_data()
		self.assertEqual(sum(completion.received_qty_map.values()), 3)

		self.assertEqual([d.request_document for d in run_report(execute, stage="Pending")], [partly])
		self.assertEqual([d.issue_document for d in run_report(execute, stage="Issued")], [issued, unrequested])
		# Chains starting at the request: not the issue made without one
		self.assertEqual([d.issue_document for d in run_report(execute, material_request=partly)], [issued, None])

		fieldnames = [c["fieldname"] for c in execute({"company": "_Test Company", **ALL_DATES})[0]]
		for fieldname in ("sales_order", "project"):
			self.assertIn(fieldname, fieldnames)
		for fieldname in ("from_warehouse", "branch"):
			self.assertNotIn(fieldname, fieldnames)

	def test_dimensions(self):
		# The item row's cost center over its document's, as in Sales Details
		request = self.make_request("Material Issue", 1)
		item_cost_center = self.make_stock_entry("Material Issue", "2026-11-03", 1, cost_center=OTHER_COST_CENTER,
			document={"cost_center": COST_CENTER, "branch": "_Test Branch"})
		document_cost_center = self.make_stock_entry("Material Issue", "2026-11-04", 1,
			document={"cost_center": COST_CENTER})

		data = run_report(execute)
		self.assertEqual([(d.request_document, d.issue_document, d.cost_center, d.branch) for d in data], [
			(request, None, None, None),
			(None, item_cost_center, OTHER_COST_CENTER, "_Test Branch"),
			(None, document_cost_center, COST_CENTER, None),
		])

		for filters, expected in [
			({"cost_center": COST_CENTER}, [document_cost_center]),
			({"cost_center": OTHER_COST_CENTER}, [item_cost_center]),
			({"cost_center": "_Test Company - _TC"}, [item_cost_center, document_cost_center]),
			({"branch": "_Test Branch"}, [item_cost_center]),
		]:
			self.assertEqual([d.issue_document for d in run_report(execute, **filters)], expected, filters)

		fieldnames = [c["fieldname"] for c in execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]]
		self.assertEqual(fieldnames[fieldnames.index("branch") + 1], "cost_center")

	def test_last_document_values(self):
		# Where each share ended up: the issue's project, the request's for what's still to issue
		request = self.make_request("Material Issue", 5, project="_Test Project")
		issued = self.make_stock_entry("Material Issue", "2026-11-04", 3, request, project=OTHER_PROJECT)

		data = run_report(execute)
		self.assertEqual([(d.issue_document, d.issue_qty, d.pending_qty, d.project) for d in data], [
			(issued, 3, 0, OTHER_PROJECT),
			(None, None, 2, "_Test Project"),
		])
		self.assertEqual([d.issue_document for d in run_report(execute, project=OTHER_PROJECT)], [issued])
		self.assertEqual([d.pending_qty for d in run_report(execute, project="_Test Project")], [2])

		# The tree shows each document's own, and its parents for context
		data = run_report(execute, tree_view=1)
		self.assertEqual([(d.indent, d.reference, d.project, d.request_qty, d.issue_qty) for d in data], [
			(0, request, "_Test Project", 5, 3),
			(1, issued, OTHER_PROJECT, 5, 3),
		])
		# What the issue line doesn't have comes from its request
		sales_order = insert_record("Sales Order", company="_Test Company", docstatus=1, transaction_date="2026-10-30")
		frappe.db.set_value("Material Request Item", {"parent": request}, "sales_order", sales_order)
		self.assertEqual([d.sales_order for d in run_report(execute, tree_view=1)], [sales_order, sales_order])

		data = run_report(execute, tree_view=1, project=OTHER_PROJECT)
		self.assertEqual([(d.indent, d.reference, d.project, d.request_qty, d.issue_qty) for d in data], [
			(0, request, "_Test Project", 5, 3),
			(1, issued, OTHER_PROJECT, 5, 3),
		])

	def test_user_permissions(self):
		self.make_request("Material Issue", 1, set_warehouse=SOURCE)
		allowed = self.make_request("Material Issue", 1, set_warehouse=WAREHOUSE)
		self.assertEqual(len(run_report(execute)), 2)

		make_restricted_user(self, ["Stock User"], "Warehouse", WAREHOUSE)
		self.assertEqual([d.request_document for d in run_report(execute)], [allowed])
