import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, getdate, now_datetime

from erpnext.stock.report.material_transfer_tracker.material_transfer_tracker import execute
from erpnext.tests.utils import insert_record, make_restricted_user

test_dependencies = ["Project"]

# The reports need From Date unless a project or document is picked; documents of any date
ALL_DATES = {"from_date": "2000-01-01", "to_date": "2099-12-31"}
ITEM = "_Test Order Tracker Item"
WAREHOUSE = "_Test Warehouse - _TC"
SOURCE = "_Test Warehouse 1 - _TC"
TRANSIT = "_Test Warehouse 2 - _TC"
SOURCE_BRANCH = "_Test Tracker Source Branch"
TARGET_BRANCH = "_Test Tracker Target Branch"
OTHER_BRANCH = "_Test Tracker Other Branch"


class OrderTrackerTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		make_item(ITEM, {"is_stock_item": 1})

	def setUp(self):
		frappe.db.savepoint("before_test_order_tracker")
		self.addCleanup(frappe.db.rollback, save_point="before_test_order_tracker")
		self.creation = now_datetime()

	def make_request(
		self,
		request_type,
		stock_qty,
		docstatus=1,
		status="Pending",
		from_warehouse=None,
		project=None,
		branch=None,
		set_warehouse=None,
		**item,
	):
		# Inserted as they are: the report only reads them
		self.creation = add_to_date(self.creation, seconds=1)
		name = insert_record("Material Request", **{
			"company": "_Test Company", "material_request_type": request_type, "docstatus": docstatus, "status": status,
			"transaction_date": "2026-11-02", "creation": self.creation, "from_warehouse": from_warehouse,
			"project": project, "branch": branch, "set_warehouse": set_warehouse,
		})
		insert_record("Material Request Item", **{
			"parent": name, "parenttype": "Material Request", "parentfield": "items", "idx": 1, "docstatus": docstatus,
			"item_code": ITEM, "item_name": ITEM, "warehouse": WAREHOUSE, "uom": "Nos", "stock_uom": "Nos",
			"conversion_factor": 1, "qty": stock_qty, "stock_qty": stock_qty, "alt_uom_qty": stock_qty,
			"alt_uom_size": 1, "ordered_qty": 0, "received_qty": 0, "schedule_date": "2026-11-05",
			**item,
		})
		return name

	def make_stock_entry(self, purpose, date, stock_qty, request=None, against=None, document=None, **item):
		self.creation = add_to_date(self.creation, seconds=1)
		name = insert_record("Stock Entry", **{
			"company": "_Test Company", "docstatus": 1, "purpose": purpose, "posting_date": date,
			"creation": self.creation, "to_warehouse": WAREHOUSE if purpose == "Send to Warehouse" else None,
			**(document or {}),
		})
		insert_record("Stock Entry Detail", **{
			"parent": name, "parenttype": "Stock Entry", "parentfield": "items", "idx": 1, "docstatus": 1,
			"item_code": ITEM, "item_name": ITEM, "uom": "Nos", "stock_uom": "Nos", "conversion_factor": 1,
			"s_warehouse": TRANSIT if purpose == "Receive at Warehouse" else SOURCE,
			"t_warehouse": {"Send to Warehouse": TRANSIT, "Material Issue": None}.get(purpose, WAREHOUSE),
			"qty": stock_qty, "stock_qty": stock_qty, "material_request": request,
			"material_request_item": get_request_item(request) if request else None,
			"against_stock_entry": against, "ste_detail": get_entry_item(against) if against else None,
			**item,
		})
		return name


class TestMaterialTransferTracker(OrderTrackerTestCase):
	def make_transfers(self):
		# Sent in two entries, the first received in two
		partly = self.make_request("Material Transfer", 10, from_warehouse=SOURCE)
		first_sent = self.make_stock_entry("Send to Warehouse", "2026-11-03", 6, partly, transferred_qty=6)
		first_received = self.make_stock_entry("Receive at Warehouse", "2026-11-05", 4, partly, first_sent)
		second_received = self.make_stock_entry("Receive at Warehouse", "2026-11-06", 2, partly, first_sent)
		second_sent = self.make_stock_entry("Send to Warehouse", "2026-11-04", 3, partly)

		one_step = self.make_request("Material Transfer", 5, from_warehouse=SOURCE)
		transferred = self.make_stock_entry("Material Transfer", "2026-11-03", 5, one_step)

		stopped = self.make_request("Material Transfer", 2, from_warehouse=SOURCE, status="Stopped")
		stopped_in_transit = self.make_request("Material Transfer", 3, from_warehouse=SOURCE, status="Stopped")
		sent_before_stopping = self.make_stock_entry("Send to Warehouse", "2026-11-03", 1, stopped_in_transit)

		over_sent = self.make_request("Material Transfer", 2, from_warehouse=SOURCE)
		sent_more = self.make_stock_entry("Send to Warehouse", "2026-11-03", 3, over_sent, transferred_qty=3)
		received_more = self.make_stock_entry("Receive at Warehouse", "2026-11-04", 3, over_sent, sent_more)

		unrequested = self.make_stock_entry("Send to Warehouse", "2026-11-04", 4, transferred_qty=4)
		unrequested_received = self.make_stock_entry("Receive at Warehouse", "2026-11-05", 4, against=unrequested)

		self.make_request("Material Transfer", 1, from_warehouse=SOURCE, docstatus=0)

		return frappe._dict(locals())

	def test_shares(self):
		r = self.make_transfers()

		# Each document's own quantity on the first row that reaches it
		data = run_report(execute)
		self.assertEqual([
			(d.request_document, d.send_document, d.receive_document, d.first_qty, d.send_qty, d.receive_qty,
				d.pending_qty, d.stage)
			for d in data
		], [
			(r.partly, r.first_sent, r.first_received, 10, 6, 4, 0, "Received"),
			(r.partly, r.first_sent, r.second_received, 10, None, 2, 0, "Received"),
			(r.partly, r.second_sent, None, 10, 3, None, 3, "In Transit"),
			(r.partly, None, None, 10, None, None, 1, "To Send"),
			(r.one_step, r.transferred, r.transferred, 5, 5, 5, 0, "Received"),
			(r.stopped, None, None, 2, None, None, 0, "Stopped"),
			(r.stopped_in_transit, r.sent_before_stopping, None, 3, 1, None, 1, "In Transit"),
			(r.stopped_in_transit, None, None, 3, None, None, 0, "Stopped"),
			(r.over_sent, r.sent_more, r.received_more, 2, 3, 3, 0, "Received"),
			(None, r.unrequested, r.unrequested_received, 4, 4, 4, 0, "Received"),
		])
		columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]
		self.assertNotIn("request_qty", [c["fieldname"] for c in columns])
		self.assertEqual(next(c for c in columns if c["fieldname"] == "first_qty")["disable_total"], 1)

		self.assertEqual(
			(data[0].date, data[0].request_date, data[0].send_date, data[0].receive_date),
			(getdate("2026-11-02"), getdate("2026-11-02"), getdate("2026-11-03"), getdate("2026-11-05")),
		)
		self.assertEqual((data[0].send_days, data[0].receive_days), (1, 2))
		self.assertEqual((data[0].from_warehouse, data[0].warehouse), (SOURCE, WAREHOUSE))
		self.assertEqual((data[9].from_warehouse, data[9].warehouse), (SOURCE, WAREHOUSE))

		# As the requests count them themselves
		for request in (r.partly, r.one_step, r.over_sent):
			completion = frappe.get_doc("Material Request", request).get_completion_data()
			rows = [d for d in data if d.request_document == request]
			self.assertEqual(sum(d.send_qty or 0 for d in rows), sum(completion.ordered_qty_map.values()), request)
			self.assertEqual(sum(d.receive_qty or 0 for d in rows), sum(completion.received_qty_map.values()), request)

	def test_partly_received_send(self):
		# One send, partly received: what's still in transit gets a row of its own
		request = self.make_request("Material Transfer", 5, from_warehouse=SOURCE)
		sent = self.make_stock_entry("Send to Warehouse", "2026-11-03", 5, request, transferred_qty=4)
		received = self.make_stock_entry("Receive at Warehouse", "2026-11-05", 4, request, sent)

		self.assertEqual([
			(d.send_document, d.receive_document, d.first_qty, d.send_qty, d.receive_qty, d.pending_qty, d.stage)
			for d in run_report(execute)
		], [(sent, received, 5, 5, 4, 0, "Received"), (sent, None, 5, None, None, 1, "In Transit")])
		# Shown greyed on the later row, out of the total
		self.assertEqual([d.get("send_qty_repeated") for d in run_report(execute)], [None, 5])

		# Only what's in transit: the send's quantity moves to its row
		self.assertEqual([(d.send_document, d.receive_document, d.send_qty, d.receive_qty, d.pending_qty)
			for d in run_report(execute, stage="In Transit")], [(sent, None, 5, None, 1)])

	def test_tree_view(self):
		r = self.make_transfers()

		data = run_report(execute, tree_view=1)
		self.assertEqual([
			(d.indent, d.request_document, d.send_document, d.receive_document, d.request_qty, d.send_qty,
				d.receive_qty, d.pending_qty, d.stage, d.get("_excludeFromTotal"))
			for d in data[:6]
		], [
			(0, r.partly, None, None, 10, 9, 6, 4, "To Send", None),
			(1, r.partly, r.first_sent, None, 10, 6, 6, 0, "Received", 1),
			(2, r.partly, r.first_sent, r.first_received, 10, 6, 4, 0, "Received", 1),
			(2, r.partly, r.first_sent, r.second_received, 10, 6, 2, 0, "Received", 1),
			(1, r.partly, r.second_sent, None, 10, 3, None, 3, "In Transit", 1),
			(0, r.one_step, r.transferred, r.transferred, 5, 5, 5, 0, "Received", None),
		])
		self.assertEqual((data[2].receive_days, data[4].send_days), (2, 2))

		# A row's later stages: the document when there's one, the latest date, the days between the dates shown
		self.assertEqual([
			(d.send_document, d.send_date, d.send_days, d.receive_document, d.receive_date, d.receive_days)
			for d in (data[0], data[1], data[4], data[5])
		], [
			(None, getdate("2026-11-04"), 2, None, getdate("2026-11-06"), 2),
			(r.first_sent, getdate("2026-11-03"), 1, None, getdate("2026-11-06"), 3),
			(r.second_sent, getdate("2026-11-04"), 2, None, None, None),
			(r.transferred, getdate("2026-11-03"), 1, r.transferred, getdate("2026-11-03"), 0),
		])

		# A child row's earlier documents, as in the flat view, and what its own line lacks from them
		self.assertEqual((data[2].request_date, data[2].send_date, data[2].send_days, data[2].receive_days),
			(getdate("2026-11-02"), getdate("2026-11-03"), 1, 2))
		self.assertEqual({d.schedule_date for d in data[:5]}, {getdate("2026-11-05")})
		self.assertEqual([d.first_qty for d in data[:5]], [10, 10, 10, 10, 10])

		# Each row's own warehouses, and the item's group on every row
		item_group = frappe.db.get_value("Item", ITEM, "item_group")
		self.assertEqual([(d.from_warehouse, d.warehouse, d.item_group) for d in data[:3]], [
			(SOURCE, WAREHOUSE, item_group),
			(SOURCE, TRANSIT, item_group),
			(TRANSIT, WAREHOUSE, item_group),
		])
		# A one-step transfer goes straight to its target
		self.assertEqual([(d.reference, d.from_warehouse, d.warehouse) for d in data if d.reference == r.transferred],
			[(r.transferred, SOURCE, WAREHOUSE), (r.transferred, SOURCE, WAREHOUSE)])
		self.assertEqual([(d.reference_type, d.reference, d.date) for d in data[:3]], [
			("Material Request", r.partly, getdate("2026-11-02")),
			("Stock Entry", r.first_sent, getdate("2026-11-03")),
			("Stock Entry", r.first_received, getdate("2026-11-05")),
		])

		columns = execute({"company": "_Test Company", **ALL_DATES, "tree_view": 1})[0]
		self.assertEqual([(c["fieldname"], c["label"]) for c in columns[:2]], [("reference", "Reference"), ("date", "Date")])
		self.assertNotIn("reference", [c["fieldname"] for c in execute({"company": "_Test Company", **ALL_DATES})[0]])

		# Order Qty is totalled in Tree View, where it shows once per chain
		columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM, "tree_view": 1})[0]
		self.assertEqual(next(c for c in columns if c["fieldname"] == "first_qty")["disable_total"], 0)

		flat_data = run_report(execute)
		for fieldname in ("send_qty", "receive_qty", "pending_qty"):
			self.assertEqual(
				sum(d.get(fieldname) or 0 for d in data if not d.get("_excludeFromTotal")),
				sum(d.get(fieldname) or 0 for d in flat_data),
				fieldname,
			)

	def test_stages(self):
		r = self.make_transfers()

		for stage, expected in [
			("Pending", [(r.partly, r.second_sent), (r.partly, None), (r.stopped_in_transit, r.sent_before_stopping)]),
			("To Send", [(r.partly, None)]),
			("In Transit", [(r.partly, r.second_sent), (r.stopped_in_transit, r.sent_before_stopping)]),
			("Closed", [(r.stopped, None), (r.stopped_in_transit, None)]),
		]:
			rows = run_report(execute, stage=stage)
			self.assertEqual([(d.request_document, d.send_document) for d in rows], expected, stage)

		self.assertEqual(len(run_report(execute, stage="Received")), 5)

	def test_dates(self):
		r = self.make_transfers()

		# Received within the dates, by a receive entry or a one-step transfer
		for date, expected in [
			("2026-11-03", [(r.one_step, r.transferred)]),
			("2026-11-05", [(r.partly, r.first_received), (None, r.unrequested_received)]),
		]:
			rows = run_report(execute, date_based_on="receive", from_date=date, to_date=date)
			self.assertEqual([(d.request_document, d.receive_document) for d in rows], expected, date)

		rows = run_report(execute, date_based_on="send", from_date="2026-11-04", to_date="2026-11-04")
		self.assertEqual([(d.send_document, d.receive_document) for d in rows],
			[(r.second_sent, None), (r.unrequested, r.unrequested_received)])

	def test_qty_types(self):
		request = self.make_request("Material Transfer", 10, from_warehouse=SOURCE, **{
			"qty": 5, "uom": "Box", "conversion_factor": 2, "alt_uom": "Kg", "alt_uom_size": 3, "alt_uom_qty": 30,
		})
		self.make_stock_entry("Send to Warehouse", "2026-11-03", 4, request)

		for qty_field, expected in [
			("Transaction Qty", [("Box", 5, 2, 2), ("Box", 5, None, 3)]),
			("Stock Qty", [("Nos", 10, 4, 4), ("Nos", 10, None, 6)]),
			("Contents Qty", [("Kg", 30, 12, 12), ("Kg", 30, None, 18)]),
		]:
			rows = run_report(execute, qty_field=qty_field)
			self.assertEqual([(d.uom, d.first_qty, d.send_qty, d.pending_qty) for d in rows], expected, qty_field)

	def test_filters(self):
		requested = self.make_request("Material Transfer", 1, from_warehouse=SOURCE, project="_Test Project",
			branch="_Test Branch")
		other = self.make_request("Material Transfer", 1, from_warehouse=TRANSIT)
		unrequested = self.make_stock_entry("Send to Warehouse", "2026-11-04", 1)

		for filters, expected in [
			({"warehouse": SOURCE}, [requested, None]),
			({"warehouse": TRANSIT}, [other]),
			({"project": "_Test Project"}, [requested]),
			({"company": "_Test Company 1"}, []),
			({"from_date": "2026-11-03"}, [None]),
			({"to_date": "2026-11-02"}, [requested, other]),
			({"material_request": other}, [other]),
		]:
			rows = run_report(execute, **filters)
			self.assertEqual([d.request_document for d in rows], expected, filters)

		self.assertEqual(run_report(execute, from_date="2026-11-03")[0].send_document, unrequested)

		fieldnames = [c["fieldname"] for c in execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]]
		for fieldname in ("from_warehouse", "project"):
			self.assertIn(fieldname, fieldnames)
		for fieldname in ("sales_order", "from_branch", "to_branch"):
			self.assertNotIn(fieldname, fieldnames)

	def test_branches(self):
		# A transfer belongs to the branches of both its warehouses
		for warehouse, branch in ((SOURCE, SOURCE_BRANCH), (WAREHOUSE, TARGET_BRANCH), (TRANSIT, OTHER_BRANCH)):
			if not frappe.db.exists("Branch", branch):
				frappe.get_doc({"doctype": "Branch", "branch": branch}).insert()
			frappe.db.set_value("Warehouse", warehouse, "branch", branch)

		sent_here = self.make_request("Material Transfer", 1, from_warehouse=SOURCE)
		sent_elsewhere = self.make_request("Material Transfer", 1, from_warehouse=TRANSIT)

		data = run_report(execute)
		self.assertEqual([(d.request_document, d.from_branch, d.to_branch) for d in data], [
			(sent_here, SOURCE_BRANCH, TARGET_BRANCH),
			(sent_elsewhere, OTHER_BRANCH, TARGET_BRANCH),
		])

		for branch, expected in [
			(SOURCE_BRANCH, [sent_here]),
			(OTHER_BRANCH, [sent_elsewhere]),
			(TARGET_BRANCH, [sent_here, sent_elsewhere]),
		]:
			self.assertEqual([d.request_document for d in run_report(execute, branch=branch)], expected, branch)

		columns = execute({"company": "_Test Company", **ALL_DATES, "item_code": ITEM})[0]
		branch_columns = [c for c in columns if c["fieldname"] in ("from_branch", "to_branch")]
		self.assertEqual([c.get("ignore_user_permissions") for c in branch_columns], [1, 1])

		# The sending branch's users see the requests they have to send
		make_restricted_user(self, ["Stock User"], "Branch", SOURCE_BRANCH)
		self.assertEqual([d.request_document for d in run_report(execute)], [sent_here])
		make_restricted_user(self, ["Stock User"], "Branch", TARGET_BRANCH)
		self.assertEqual([d.request_document for d in run_report(execute)], [sent_here, sent_elsewhere])


def get_request_item(request):
	return frappe.db.get_value("Material Request Item", {"parent": request})


def get_entry_item(stock_entry):
	return frappe.db.get_value("Stock Entry Detail", {"parent": stock_entry})


def run_report(execute, **filters):
	return execute({"company": "_Test Company", "item_code": ITEM, "qty_field": "Stock Qty", **ALL_DATES, **filters})[1]
