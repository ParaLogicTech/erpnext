import frappe
from frappe.tests import IntegrationTestCase

from erpnext.stock.report.product_bundle_balance.product_bundle_balance import execute
from erpnext.tests.utils import insert_record, make_restricted_user

BUNDLE = "_Test Balance Bundle"
PART_A = "_Test Balance Bundle Part A"
PART_B = "_Test Balance Bundle Part B"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"
DATE = "2026-06-10"
PERMISSION_BUNDLE = "_Test Bundle Balance Bundle"
PERMISSION_ITEM = "_Test Bundle Balance Item"


def get_rows(**filters):
	return execute(frappe._dict({"date": DATE, "item_code": BUNDLE, **filters}))[1]


def summarize(data):
	return [(d.get("indent"), d["item_code"], d["warehouse"], d["bundle_qty"], d.get("actual_qty"), d.get("minimum_qty"))
		for d in data]


class TestProductBundleBalance(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_item(BUNDLE, {"is_stock_item": 0})
		make_item(PART_A, {"is_stock_item": 1})
		make_item(PART_B, {"is_stock_item": 1})
		bundle = make_product_bundle(BUNDLE, [PART_A, PART_B])
		bundle.items[0].qty = 2
		bundle.items[1].qty = 3
		bundle.save()

		make_stock_entry(item_code=PART_A, target=WAREHOUSE, qty=10, rate=10, posting_date="2026-06-01")
		make_stock_entry(item_code=PART_B, target=WAREHOUSE, qty=7, rate=10, posting_date="2026-06-02")
		make_stock_entry(item_code=PART_A, target=OTHER_WAREHOUSE, qty=4, rate=10, posting_date="2026-06-03")
		# after the date
		make_stock_entry(item_code=PART_A, source=WAREHOUSE, qty=10, posting_date="2026-06-20")
		make_stock_entry(item_code=PART_B, source=WAREHOUSE, qty=7, posting_date="2026-06-21")

	def setUp(self):
		frappe.db.savepoint("before_test_product_bundle_balance")
		self.addCleanup(frappe.db.rollback, save_point="before_test_product_bundle_balance")

	def test_balance_on_date(self):
		self.assertEqual(summarize(get_rows()), [
			(0, BUNDLE, WAREHOUSE, 2, None, None),
			(1, PART_A, WAREHOUSE, 5, 10, 2),
			(1, PART_B, WAREHOUSE, 2, 7, 3),
			(0, BUNDLE, OTHER_WAREHOUSE, 0, None, None),
			(1, PART_A, OTHER_WAREHOUSE, 2, 4, 2),
			(1, PART_B, OTHER_WAREHOUSE, 0, 0, 3),
		])

	def test_balance_later(self):
		self.assertEqual([(d["warehouse"], d["bundle_qty"]) for d in get_rows(date="2026-06-20") if not d["indent"]],
			[(WAREHOUSE, 0), (OTHER_WAREHOUSE, 0)])
		# no part is left in the first warehouse
		self.assertEqual({d["warehouse"] for d in get_rows(date="2026-06-25")}, {OTHER_WAREHOUSE})

	def test_filters(self):
		self.assertEqual({d["warehouse"] for d in get_rows(warehouse=OTHER_WAREHOUSE)}, {OTHER_WAREHOUSE})
		self.assertEqual(get_rows(date="2026-05-31"), [])
		self.assertEqual(get_rows(item_code=None, item_group="_Test Item Group Desktops"), [])
		self.assertTrue(get_rows(item_code=None, item_group="All Item Groups"))
		self.assertRaisesRegex(frappe.ValidationError, "'Date' is required", get_rows, date=None)

	def test_user_permissions(self):
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_item(PERMISSION_BUNDLE, {"is_stock_item": 0})
		make_item(PERMISSION_ITEM, {"is_stock_item": 1})
		bundle = insert_record("Product Bundle", new_item_code=PERMISSION_BUNDLE)
		insert_record(
			"Product Bundle Item",
			parent=bundle,
			parenttype="Product Bundle",
			parentfield="items",
			item_code=PERMISSION_ITEM,
			qty=1,
		)
		make_stock_entry(item_code=PERMISSION_ITEM, target="_Test Warehouse - _TC", qty=5, basic_rate=10)
		make_stock_entry(item_code=PERMISSION_ITEM, target="_Test Warehouse 1 - _TC", qty=7, basic_rate=10)
		self.assertEqual(get_bundles(), {"_Test Warehouse - _TC": 5, "_Test Warehouse 1 - _TC": 7})

		make_restricted_user(self, ["Stock User"], "Warehouse", "_Test Warehouse 1 - _TC")
		self.assertEqual(get_bundles(), {"_Test Warehouse 1 - _TC": 7})


def get_bundles():
	data = execute(frappe._dict({"date": frappe.utils.today(), "item_code": PERMISSION_BUNDLE}))[1]
	return {d["warehouse"]: d["bundle_qty"] for d in data if d["indent"] == 0}
