import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_to_date, now_datetime

from erpnext.buying.report.requested_items_to_be_ordered.requested_items_to_be_ordered import execute
from erpnext.stock.stock_balance import get_indented_qty
from erpnext.tests.utils import insert_record, make_restricted_user

test_dependencies = ["Project"]

ITEM = "_Test Requested Report Item"
WAREHOUSE = "_Test Warehouse - _TC"
SOURCE = "_Test Warehouse 1 - _TC"


class TestRequestedItemsToBeOrdered(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item

		make_item(ITEM, {"is_stock_item": 1})

	def setUp(self):
		frappe.db.savepoint("before_test_requested_items")
		self.addCleanup(frappe.db.rollback, save_point="before_test_requested_items")
		self.creation = now_datetime()

	@change_settings("Stock Settings", {"no_partial_indent": 0})
	def test_requested_qty_per_warehouse(self):
		purchase = self.make_request("Purchase", stock_qty=10, ordered_qty=4)
		transfer = self.make_request("Material Transfer", stock_qty=5, from_warehouse=SOURCE)
		issue = self.make_request("Material Issue", stock_qty=2, warehouse=SOURCE)
		self.make_request("Purchase", stock_qty=3, ordered_qty=3)
		self.make_request("Purchase", stock_qty=3, status="Stopped")
		self.make_request("Purchase", stock_qty=3, docstatus=0)

		data = run_report()
		self.assertEqual([(d.material_request, d.warehouse, d.qty, d.ordered_qty, d.remaining_qty) for d in data], [
			(purchase, WAREHOUSE, 10, 4, 6),
			(transfer, WAREHOUSE, 5, 0, 5),
			(transfer, SOURCE, 5, 0, -5),
			(issue, SOURCE, 2, 0, -2),
		])

		for warehouse in (WAREHOUSE, SOURCE):
			rows = run_report(warehouse=warehouse)
			self.assertEqual({d.warehouse for d in rows}, {warehouse})
			self.assertEqual(sum(d.remaining_qty for d in rows), get_indented_qty(ITEM, warehouse))

	@change_settings("Stock Settings", {"no_partial_indent": 1})
	def test_no_partial_indent(self):
		partly_ordered = self.make_request("Purchase", stock_qty=10, ordered_qty=4)
		frappe.db.set_value("Material Request", partly_ordered, "per_ordered", 40)
		unordered = self.make_request("Purchase", stock_qty=10)

		self.assertEqual([d.material_request for d in run_report()], [unordered])
		self.assertEqual(get_indented_qty(ITEM, WAREHOUSE), 10)

	@change_settings("Stock Settings", {"no_partial_indent": 0})
	def test_qty_types(self):
		self.make_request("Purchase", **{
			"qty": 5, "stock_qty": 10, "ordered_qty": 4, "alt_uom_qty": 30,
			"uom": "Box", "conversion_factor": 2, "alt_uom": "Kg", "alt_uom_size": 3,
		})

		for qty_field, expected in [
			("Transaction Qty", ("Box", 5, 2, 3)),
			("Stock Qty", ("Nos", 10, 4, 6)),
			("Contents Qty", ("Kg", 30, 12, 18)),
		]:
			row = run_report(qty_field=qty_field)[0]
			self.assertEqual((row.uom, row.qty, row.ordered_qty, row.remaining_qty), expected, qty_field)

	def test_filters(self):
		purchase = self.make_request("Purchase", stock_qty=1, project="_Test Project", branch="_Test Branch")
		transfer = self.make_request("Material Transfer", stock_qty=1, from_warehouse=SOURCE)

		for filters, expected in [
			({"name": purchase}, [purchase]),
			({"material_request_type": "Material Transfer"}, [transfer, transfer]),
			({"company": "_Test Company 1"}, []),
			({"project": "_Test Project"}, [purchase]),
			({"branch": "_Test Branch"}, [purchase]),
			({"warehouse": SOURCE}, [transfer]),
		]:
			self.assertEqual([d.material_request for d in run_report(**filters)], expected, filters)

		fieldnames = [c["fieldname"] for c in execute({"item_code": ITEM})[0]]
		self.assertIn("project", fieldnames)
		self.assertIn("branch", fieldnames)

	def test_user_permissions(self):
		self.make_request("Purchase", stock_qty=1, set_warehouse=SOURCE)
		allowed = self.make_request("Purchase", stock_qty=1, set_warehouse=WAREHOUSE)
		self.assertEqual(len(run_report()), 2)

		make_restricted_user(self, ["Purchase User"], "Warehouse", WAREHOUSE)
		self.assertEqual([d.material_request for d in run_report()], [allowed])

	def test_cost_center_needs_the_field(self):
		# Standard orders, requests and Work Orders have no cost center: some sites add one as a custom field
		self.assertRaises(frappe.ValidationError, run_report, cost_center="_Test Cost Center - _TC")

	def make_request(
		self,
		request_type,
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
		stock_qty = item.get("stock_qty", 1)
		insert_record("Material Request Item", **{
			"parent": name, "parenttype": "Material Request", "parentfield": "items", "idx": 1, "docstatus": docstatus,
			"item_code": ITEM, "item_name": ITEM, "warehouse": WAREHOUSE, "uom": "Nos", "stock_uom": "Nos",
			"conversion_factor": 1, "qty": stock_qty, "alt_uom_qty": stock_qty, "alt_uom_size": 1, "ordered_qty": 0,
			"received_qty": 0, "schedule_date": "2026-11-05",
			**item,
		})
		return name


def run_report(**filters):
	return execute({"company": "_Test Company", "item_code": ITEM, "qty_field": "Stock Qty", **filters})[1]
