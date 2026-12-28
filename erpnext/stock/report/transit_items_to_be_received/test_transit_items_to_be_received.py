import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from erpnext.stock.report.transit_items_to_be_received.transit_items_to_be_received import execute
from erpnext.tests.utils import insert_record, make_restricted_user

test_dependencies = ["Project", "Cost Center"]

ITEM = "_Test Transit Report Item"
SOURCE = "_Test Warehouse - _TC"
DESTINATION = "_Test Warehouse 1 - _TC"
OTHER_DESTINATION = "_Test Warehouse 2 - _TC"
COST_CENTER = "_Test Cost Center - _TC"
OTHER_COST_CENTER = "_Test Cost Center 2 - _TC"


def get_rows(**filters):
	return execute({"company": "_Test Company", "qty_field": "Stock Qty", **filters})[1]


class TestTransitItemsToBeReceived(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry import make_stock_in_entry
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse

		frappe.db.set_value("Company", "_Test Company", "material_transfer_transit_warehouse",
			create_warehouse("_Test Transit Warehouse"))
		make_item(ITEM, {"is_stock_item": 1, "stock_uom": "_Test UOM", "alt_uom": "_Test UOM 1", "alt_uom_size": 5})
		make_stock_entry(item_code=ITEM, target=SOURCE, qty=20, rate=100, posting_date=add_days(nowdate(), -5))

		def send(qty, target, extra_qty=None, **kwargs):
			se = make_stock_entry(item_code=ITEM, purpose="Send to Warehouse", source=SOURCE, target=target, qty=qty,
				do_not_save=True, **kwargs)
			se.to_warehouse = target
			if extra_qty:
				se.append("items", {**se.items[0].as_dict(), "name": None, "idx": None, "qty": extra_qty})
			se.insert()
			se.submit()
			return se

		def receive(outgoing, *qtys):
			se = make_stock_in_entry(outgoing.name)
			for row, qty in zip(se.items, qtys, strict=True):
				row.t_warehouse = outgoing.to_warehouse
				row.qty = qty
			se.insert()
			se.submit()

		# its second row is received in full
		cls.partly_received = send(10, DESTINATION, extra_qty=1, posting_date=add_days(nowdate(), -3))
		frappe.db.set_value("Stock Entry", cls.partly_received.name, "project", "_Test Project")
		receive(cls.partly_received, 4, 1)

		cls.not_received = send(2, OTHER_DESTINATION, posting_date=add_days(nowdate(), -1))
		receive(send(3, DESTINATION), 3)

	def setUp(self):
		frappe.db.savepoint("before_test_transit_items")
		self.addCleanup(frappe.db.rollback, save_point="before_test_transit_items")

	def test_items_in_transit(self):
		columns, data = execute({"company": "_Test Company", "qty_field": "Stock Qty", "item_code": ITEM})
		self.assertEqual(
			[(d.stock_entry, d.from_warehouse, d.to_warehouse, d.uom, d.qty, d.transferred_qty, d.remaining_qty, d.delay_days)
				for d in data],
			[
				(self.partly_received.name, SOURCE, DESTINATION, "_Test UOM", 10, 4, 6, 3),
				(self.not_received.name, SOURCE, OTHER_DESTINATION, "_Test UOM", 2, 0, 2, 1),
			],
		)
		self.assertEqual(data[0].project, "_Test Project")
		self.assertIn("project", [c["fieldname"] for c in columns])
		self.assertNotIn("branch", [c["fieldname"] for c in columns])

	def test_contents_qty(self):
		data = get_rows(item_code=ITEM, qty_field="Contents Qty")
		self.assertEqual([(d.uom, d.qty, d.transferred_qty, d.remaining_qty) for d in data],
			[("_Test UOM 1", 50, 20, 30), ("_Test UOM 1", 10, 0, 10)])

	def test_filters(self):
		def entries(**filters):
			return [d.stock_entry for d in get_rows(item_code=ITEM, **filters)]

		self.assertEqual(entries(to_warehouse=OTHER_DESTINATION), [self.not_received.name])
		self.assertEqual(entries(to_warehouse="_Test Warehouse Group - _TC"), [])
		self.assertEqual(entries(from_warehouse=SOURCE), [self.partly_received.name, self.not_received.name])
		self.assertEqual(entries(project="_Test Project"), [self.partly_received.name])
		self.assertEqual(entries(item_group="All Item Groups", company="_Test Company 1"), [])

	def test_cost_centers(self):
		# A line's own cost center over its entry's
		for entry, item_cost_center in ((self.partly_received.name, OTHER_COST_CENTER), (self.not_received.name, "")):
			frappe.db.set_value("Stock Entry", entry, "cost_center", COST_CENTER)
			frappe.db.sql("update `tabStock Entry Detail` set cost_center = %s where parent = %s", (item_cost_center, entry))

		self.assertEqual([(d.stock_entry, d.cost_center) for d in get_rows(item_code=ITEM)], [
			(self.partly_received.name, OTHER_COST_CENTER),
			(self.not_received.name, COST_CENTER),
		])
		for cost_center, expected in [
			(COST_CENTER, [self.not_received.name]),
			(OTHER_COST_CENTER, [self.partly_received.name]),
			("_Test Company - _TC", [self.partly_received.name, self.not_received.name]),
		]:
			self.assertEqual([d.stock_entry for d in get_rows(item_code=ITEM, cost_center=cost_center)], expected, cost_center)
		self.assertIn("cost_center", [c["fieldname"] for c in execute({"company": "_Test Company", "item_code": ITEM})[0]])

	def test_user_permissions(self):
		make_transfer("_Test Warehouse - _TC")
		other = make_transfer("_Test Warehouse 1 - _TC")
		self.assertEqual(len(run_report()), 2)

		# Transfers go by the Stock Entry's User Permissions
		make_restricted_user(self, ["Stock User"], "Warehouse", "_Test Warehouse 1 - _TC")
		self.assertEqual([d.stock_entry for d in run_report()], [other])


def make_transfer(to_warehouse):
	entry = insert_record(
		"Stock Entry",
		company="_Test Company",
		purpose="Send to Warehouse",
		transfer_status="In Transit",
		docstatus=1,
		posting_date="2045-06-15",
		to_warehouse=to_warehouse,
	)
	insert_record(
		"Stock Entry Detail",
		parent=entry,
		parenttype="Stock Entry",
		parentfield="items",
		docstatus=1,
		item_code="_Test Item",
		s_warehouse="_Test Warehouse 2 - _TC",
		qty=1,
		stock_qty=1,
		transferred_qty=0,
		uom="_Test UOM",
		stock_uom="_Test UOM",
		conversion_factor=1,
	)
	return entry


def run_report():
	return execute({"company": "_Test Company", "item_code": "_Test Item"})[1]
