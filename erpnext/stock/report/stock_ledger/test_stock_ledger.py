import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from erpnext.stock.report.stock_ledger.stock_ledger import execute
from erpnext.tests.utils import make_restricted_user

ITEM = "_Test Stock Ledger Item"
GROUP = "_Test Warehouse Group - _TC"
WAREHOUSE = "_Test Warehouse Group-C1 - _TC"
OTHER_WAREHOUSE = "_Test Warehouse Group-C2 - _TC"
FROM_DATE = "2026-09-01"
TO_DATE = "2026-09-30"


def run_report(**filters):
	return execute(frappe._dict({
		"company": "_Test Company",
		"from_date": FROM_DATE,
		"to_date": TO_DATE,
		"item_code": ITEM,
		**filters,
	}))


def get_rows(**filters):
	return run_report(**filters)[1]


def get_group_headers(rows):
	headers = []
	for row in rows:
		if row.get("_isGroup"):
			headers += get_group_headers(row.rows)
		elif row.get("_isGroupTotal"):
			headers.append(row)
	return headers


class TestStockLedgerReport(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_item(ITEM, {
			"is_stock_item": 1, "stock_uom": "_Test UOM", "alt_uom": "_Test UOM 1", "alt_uom_size": 5,
			"valuation_method": "FIFO",
		})

		# Before the period
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=10, rate=50, posting_date="2026-08-10")
		make_stock_entry(item_code=ITEM, target=OTHER_WAREHOUSE, qty=4, rate=80, posting_date="2026-08-12")

		cls.receipt = make_purchase_receipt(item_code=ITEM, warehouse=WAREHOUSE, qty=5, rate=60, posting_date="2026-09-02")
		cls.issue = make_stock_entry(item_code=ITEM, source=WAREHOUSE, qty=3, posting_date="2026-09-05")
		cls.transfer = make_stock_entry(item_code=ITEM, source=WAREHOUSE, target=OTHER_WAREHOUSE, qty=2,
			posting_date="2026-09-08")
		# After the period
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=100, rate=50, posting_date="2026-10-05")

	def setUp(self):
		frappe.db.savepoint("before_test_stock_ledger_report")
		self.addCleanup(frappe.db.rollback, save_point="before_test_stock_ledger_report")

	def test_entries(self):
		columns, data, *_rest, skip_total_row = run_report()
		self.assertEqual(
			[(d.voucher_no, d.warehouse, d.actual_qty, d.qty_after_transaction, d.transaction_rate, d.stock_value) for d in data],
			[
				(self.receipt.name, WAREHOUSE, 5, 15, 60, 800),
				(self.issue.name, WAREHOUSE, -3, 12, 50, 650),
				(self.transfer.name, WAREHOUSE, -2, 10, 50, 550),
				(self.transfer.name, OTHER_WAREHOUSE, 2, 6, 50, 420),
			],
		)
		self.assertEqual((data[0].party_type, data[0].party, data[0].uom), ("Supplier", "_Test Supplier", "_Test UOM"))
		self.assertEqual(skip_total_row, True)

		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("stock_value", fieldnames)
		for fieldname in ("batch_no", "packing_slip"):
			self.assertNotIn(fieldname, fieldnames)

		# a voucher's rows get a total
		data, *_rest, skip_total_row = run_report(voucher_no=self.transfer.name)[1:]
		self.assertEqual(([d.actual_qty for d in data], skip_total_row), ([-2, 2], False))

	def test_without_valuation_role(self):
		frappe.db.set_single_value("Stock Settings", "restrict_stock_valuation_to_role", "System Manager")
		make_restricted_user(self, ["Stock User"])

		columns, data = run_report()[:2]
		self.assertNotIn("stock_value", [c["fieldname"] for c in columns])
		self.assertNotIn("stock_value", data[0])
		self.assertNotIn("transaction_rate", data[0])

	def test_user_permissions(self):
		make_restricted_user(self, ["Stock User"], "Warehouse", OTHER_WAREHOUSE)
		self.assertEqual([(d.warehouse, d.actual_qty) for d in get_rows()], [(OTHER_WAREHOUSE, 2)])

	def test_opening_balance(self):
		opening = get_rows(warehouse=WAREHOUSE)[0]
		self.assertEqual((opening.voucher_type, opening.qty_after_transaction, opening.stock_value, opening.valuation_rate),
			("Opening", 10, 500, 50))

		# a group warehouse opens with its warehouses' total
		data = get_rows(warehouse=GROUP)
		self.assertEqual((data[0].qty_after_transaction, data[0].stock_value, data[0].valuation_rate), (14, 820, 820 / 14))
		self.assertEqual(len(data), 5)

		# none without an item and a warehouse
		self.assertNotEqual(get_rows()[0].voucher_type, "Opening")

	def test_group_by_item_warehouse(self):
		headers = get_group_headers(get_rows(group_by="Group by Item-Warehouse"))
		self.assertEqual([(d.warehouse, d.qty_after_transaction, d.stock_value) for d in headers], [(WAREHOUSE, 10, 500), (OTHER_WAREHOUSE, 4, 320)])

		header = get_group_headers(get_rows(group_by="Group by Item-Warehouse", qty_field="Contents Qty"))[0]
		self.assertEqual((header.qty_after_transaction, header.valuation_rate), (50, 10))
		header = get_group_headers(get_rows(group_by="Group by Item-Warehouse", include_uom="_Test UOM 1"))[0]
		self.assertEqual((header.qty_after_transaction_alt, header.valuation_rate_alt), (50, 10))

	def test_group_by(self):
		def groups(group_by, key):
			return [d.get(key) for d in get_group_headers(get_rows(group_by=group_by))]

		self.assertEqual(groups("Group by Warehouse", "warehouse"), [WAREHOUSE, OTHER_WAREHOUSE])
		self.assertEqual(groups("Group by Voucher", "voucher_no"), [self.receipt.name, self.issue.name, self.transfer.name])
		# stock entries have no party
		self.assertEqual(groups("Group by Party", "party"), ["_Test Supplier", None])

		self.assertEqual([(d.item_code, d.voucher_type) for d in get_group_headers(get_rows(group_by="Group by Item"))],
			[(ITEM, None)])

	def test_include_uom(self):
		# 5 of the alternate UOM to a stock unit
		data = get_rows(warehouse=WAREHOUSE, include_uom="_Test UOM 1")
		self.assertEqual([(flt(d.qty_after_transaction_alt, 6), flt(d.valuation_rate_alt, 6)) for d in data],
			[(50, 10), (75, flt(800 / 75, 6)), (60, flt(650 / 60, 6)), (50, 11)])

	def test_contents_qty(self):
		data = get_rows(warehouse=WAREHOUSE, qty_field="Contents Qty")
		self.assertEqual([(d.uom, d.actual_qty, d.qty_after_transaction) for d in data[1:]],
			[("_Test UOM 1", 25, 75), ("_Test UOM 1", -15, 60), ("_Test UOM 1", -10, 50)])
		self.assertEqual((data[1].transaction_rate, data[2].transaction_rate), (12, 10))
		self.assertEqual((data[0].qty_after_transaction, data[0].valuation_rate), (50, 10))

	def test_filters(self):
		def vouchers(**filters):
			return [d.voucher_no for d in get_rows(**filters)]

		self.assertEqual(vouchers(party_type="Supplier", party="_Test Supplier"), [self.receipt.name])
		self.assertEqual(vouchers(to_date="2026-09-04"), [self.receipt.name])
		self.assertEqual(vouchers(item_code=None, item_group="Products", voucher_no=self.issue.name), [self.issue.name])

		if not frappe.db.exists("Brand", "_Test Stock Ledger Brand"):
			frappe.get_doc({"doctype": "Brand", "brand": "_Test Stock Ledger Brand"}).insert()
		# no item has the brand, so no entries
		self.assertEqual(vouchers(item_code=None, brand="_Test Stock Ledger Brand"), [])
