import frappe
from frappe.desk.query_report import run
from frappe.tests import IntegrationTestCase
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


def flatten(rows):
	out = []
	for row in rows:
		if row.get("_isGroup"):
			out += flatten(row.rows)
		else:
			out.append(row)
	return out


def get_group_headers(rows):
	headers = []
	for row in rows:
		if row.get("_isGroup"):
			headers += get_group_headers(row.rows)
		elif row.get("_isGroupTotal"):
			headers.append(row)
	return headers


class TestStockLedgerReport(IntegrationTestCase):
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
		columns, data, *_rest, skip_total_row = run_report(warehouse=WAREHOUSE)
		self.assertEqual(
			[(d.voucher_no, d.warehouse, d.actual_qty, d.qty_after_transaction, d.transaction_rate, d.stock_value) for d in data[1:]],
			[
				(self.receipt.name, WAREHOUSE, 5, 15, 60, 800),
				(self.issue.name, WAREHOUSE, -3, 12, 50, 650),
				(self.transfer.name, WAREHOUSE, -2, 10, 50, 550),
			],
		)
		self.assertEqual((data[1].party_type, data[1].party, data[1].uom), ("Supplier", "_Test Supplier", "_Test UOM"))
		self.assertEqual(skip_total_row, True)

		fieldnames = [c["fieldname"] for c in columns]
		self.assertIn("stock_value", fieldnames)
		for fieldname in ("batch_no", "packing_slip", "serial_no"):
			self.assertNotIn(fieldname, fieldnames)

		# a voucher's rows get a total
		data, *_rest, skip_total_row = run_report(voucher_no=self.transfer.name)[1:]
		self.assertEqual(([d.actual_qty for d in data], skip_total_row), ([-2, 2], False))

	def test_serial_no_column(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		item_code = "_Test Serialized Item With Series"
		make_stock_entry(item_code=item_code, target=WAREHOUSE, qty=1, rate=10, posting_date="2026-09-03")
		columns, data = run_report(item_code=item_code)[:2]
		self.assertIn("serial_no", [c["fieldname"] for c in columns])
		self.assertTrue(data[-1].serial_no)

	def test_accounts_user_can_open_serial_nos_and_batches(self):
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		batch_item = make_item("_Test Stock Ledger Batch Item", {
			"is_stock_item": 1, "has_batch_no": 1, "create_new_batch": 1, "batch_number_series": "TSLB.#####",
		}).name
		items = {"_Test Serialized Item With Series": "serial_no", batch_item: "batch_no"}
		for item_code in items:
			make_stock_entry(item_code=item_code, target=WAREHOUSE, qty=1, rate=10, posting_date="2026-09-03")

		make_restricted_user(self, ["Accounts User"])
		for item_code, fieldname in items.items():
			result = run("Stock Ledger", {
				"company": "_Test Company", "from_date": FROM_DATE, "to_date": TO_DATE, "item_code": item_code,
			})["result"]
			self.assertTrue(result[-1].get(fieldname))

	def test_without_valuation_role(self):
		frappe.db.set_single_value("Stock Settings", "restrict_stock_valuation_to_role", "System Manager")
		make_restricted_user(self, ["Stock User"])

		columns, data = run_report()[:2]
		self.assertNotIn("stock_value", [c["fieldname"] for c in columns])
		for row in data[:2]:
			self.assertNotIn("stock_value", row)
			self.assertNotIn("valuation_rate", row)
		self.assertNotIn("transaction_rate", data[1])

		header = get_group_headers(get_rows(group_by="Group by Item-Warehouse"))[0]
		self.assertNotIn("stock_value", header)

	def test_user_permissions(self):
		make_restricted_user(self, ["Stock User"], "Warehouse", OTHER_WAREHOUSE)
		data = get_rows()
		self.assertEqual([(d.warehouse, d.actual_qty) for d in data[1:]], [(OTHER_WAREHOUSE, 2)])
		# the opening is of the warehouses the user may see
		self.assertEqual((data[0].voucher_type, data[0].qty_after_transaction), ("Opening", 4))

	def test_opening_balance(self):
		opening = get_rows(warehouse=WAREHOUSE)[0]
		self.assertEqual((opening.voucher_type, opening.warehouse, opening.qty_after_transaction, opening.stock_value,
			opening.valuation_rate), ("Opening", WAREHOUSE, 10, 500, 50))
		# with the item's details, as on its entries
		self.assertEqual((opening.item_name, opening.item_group, opening.uom), (ITEM, "Products", "_Test UOM"))

		# none without an item
		self.assertNotEqual(get_rows(item_code=None, warehouse=WAREHOUSE)[0].voucher_type, "Opening")

	def test_opening_of_the_company(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_stock_entry(item_code=ITEM, target="_Test Warehouse 2 - _TC1", qty=7, rate=10, posting_date="2026-08-15")

		# stock of another company stays out
		opening = get_rows()[0]
		self.assertEqual((opening.voucher_type, opening.qty_after_transaction), ("Opening", 14))

	def test_entry_at_start_of_period(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		entry = make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=1, rate=50, posting_date=FROM_DATE,
			posting_time="00:00:00")

		# the opening is before the entry, which is the first row
		data = get_rows(warehouse=WAREHOUSE)
		self.assertEqual([(d.voucher_no, d.qty_after_transaction) for d in data[:2]], [(None, 10), (entry.name, 11)])

	def test_running_balance_across_warehouses(self):
		# one item in a group warehouse, or in all warehouses, shows the total balance of its warehouses
		for warehouse in (GROUP, None):
			with self.subTest(warehouse=warehouse):
				data = get_rows(warehouse=warehouse)
				self.assertEqual(
					[(d.voucher_type, d.warehouse, d.qty_after_transaction, d.stock_value, flt(d.valuation_rate, 6)) for d in data],
					[
						("Opening", None, 14, 820, flt(820 / 14, 6)),
						("Purchase Receipt", WAREHOUSE, 19, 1120, flt(1120 / 19, 6)),
						("Stock Entry", WAREHOUSE, 16, 970, flt(970 / 16, 6)),
						# a transfer's out row comes before its in row
						("Stock Entry", WAREHOUSE, 14, 870, flt(870 / 14, 6)),
						("Stock Entry", OTHER_WAREHOUSE, 16, 970, flt(970 / 16, 6)),
					],
				)

		data = get_rows(warehouse=GROUP, qty_field="Contents Qty")
		self.assertEqual((data[1].qty_after_transaction, flt(data[1].valuation_rate, 6)), (95, flt(1120 / 95, 6)))

		# grouping by item keeps each item's whole sequence, with the opening in the header, also for several items
		for item_code in (ITEM, None):
			with self.subTest(item_code=item_code):
				group = next(d for d in get_rows(item_code=item_code, warehouse=GROUP, group_by="Group by Item")
					if d.group_value == ITEM)
				header, *rows = group.rows
				self.assertEqual((header.voucher_type, header.qty_after_transaction, header.item_name, header.uom),
					("Opening", 14, ITEM, "_Test UOM"))
				self.assertEqual([d.qty_after_transaction for d in rows], [19, 16, 14, 16])

	def test_rate_without_stock(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_stock_entry(item_code=ITEM, source=WAREHOUSE, qty=10, posting_date="2026-09-20")
		last_issue = make_stock_entry(item_code=ITEM, source=OTHER_WAREHOUSE, qty=6, posting_date="2026-09-20")
		own_rate = frappe.db.get_value("Stock Ledger Entry", {"voucher_no": last_issue.name}, "valuation_rate")
		self.assertTrue(own_rate)

		# the total reaches 0 and keeps the rate of the latest entry, in the rows and in the next opening
		row = get_rows(warehouse=GROUP)[-1]
		self.assertEqual((row.qty_after_transaction, row.valuation_rate), (0, own_rate))
		opening = get_rows(warehouse=GROUP, from_date="2026-09-21", to_date="2026-10-31")[0]
		self.assertEqual((opening.voucher_type, opening.qty_after_transaction, opening.valuation_rate), ("Opening", 0, own_rate))

	def test_balance_of_each_warehouse(self):
		per_warehouse = [15, 12, 10, 6]

		# several items, groups of one warehouse or part of a sequence, and filters that leave out entries
		for filters in (
			{"item_code": None, "warehouse": GROUP},
			{"warehouse": GROUP, "group_by": "Group by Warehouse"},
			{"warehouse": GROUP, "group_by": "Group by Voucher"},
			{"warehouse": GROUP, "group_by": "Group by Party"},
			{"warehouse": GROUP, "party_type": "Supplier", "party": "_Test Supplier"},
			{"item_code": None, "warehouse": GROUP, "group_by": "Group by Item", "party_type": "Supplier", "party": "_Test Supplier"},
		):
			with self.subTest(filters=filters):
				data = flatten(get_rows(**filters))
				balances = [d.qty_after_transaction for d in data if d.get("item_code") == ITEM and d.voucher_no]
				expected = per_warehouse[:1] if filters.get("party") else per_warehouse
				self.assertEqual(sorted(balances), sorted(expected))
				self.assertNotIn("Opening", [d.voucher_type for d in data if not d.get("_isGroupTotal")])

	def test_group_by_item_warehouse(self):
		headers = get_group_headers(get_rows(group_by="Group by Item-Warehouse"))
		self.assertEqual([(d.warehouse, d.qty_after_transaction, d.stock_value) for d in headers], [(WAREHOUSE, 10, 500), (OTHER_WAREHOUSE, 4, 320)])

		header = get_group_headers(get_rows(group_by="Group by Item-Warehouse", qty_field="Contents Qty"))[0]
		self.assertEqual((header.qty_after_transaction, header.valuation_rate), (50, 10))
		header = get_group_headers(get_rows(group_by="Group by Item-Warehouse", include_uom="_Test UOM 1"))[0]
		self.assertEqual((header.qty_after_transaction_alt, header.valuation_rate_alt), (50, 10))

		# with one warehouse, the group's own opening replaces the one above the rows
		data = get_rows(warehouse=WAREHOUSE, group_by="Group by Item-Warehouse")
		self.assertEqual([(d.warehouse, d.qty_after_transaction, d.item_name) for d in get_group_headers(data)], [(WAREHOUSE, 10, ITEM)])
		self.assertNotIn("Opening", [d.voucher_type for d in flatten(data) if not d.get("_isGroupTotal")])

	def test_group_by_warehouse(self):
		# one item's warehouse groups open with the warehouse's balance
		headers = get_group_headers(get_rows(group_by="Group by Warehouse"))
		self.assertEqual([(d.warehouse, d.voucher_type, d.qty_after_transaction, d.stock_value) for d in headers],
			[(WAREHOUSE, "Opening", 10, 500), (OTHER_WAREHOUSE, "Opening", 4, 320)])

		# several items have no opening
		headers = get_group_headers(get_rows(item_code=None, warehouse=GROUP, group_by="Group by Warehouse"))
		self.assertEqual({d.qty_after_transaction for d in headers}, {None})

	def test_no_opening(self):
		party = {"party_type": "Supplier", "party": "_Test Supplier"}
		for filters in (
			# an opening without a party or voucher would be a group of its own
			{"group_by": "Group by Party"},
			{"group_by": "Group by Voucher"},
			# with entries left out, the opening and the balances after it wouldn't add up, even in one warehouse
			*({"group_by": group_by, **party} for group_by in (None, "Group by Item", "Group by Item-Warehouse", "Group by Warehouse")),
		):
			with self.subTest(filters=filters):
				data = get_rows(warehouse=WAREHOUSE, **filters)
				self.assertNotIn("Opening", [d.voucher_type for d in flatten(data)])

	def test_items_without_entries(self):
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		still = make_item("_Test Stock Ledger Still Item", {"is_stock_item": 1}).name
		emptied = make_item("_Test Stock Ledger Emptied Item", {"is_stock_item": 1}).name
		make_stock_entry(item_code=still, target=WAREHOUSE, qty=6, rate=10, posting_date="2026-08-20")
		make_stock_entry(item_code=emptied, target=WAREHOUSE, qty=2, rate=10, posting_date="2026-08-20")
		make_stock_entry(item_code=emptied, source=WAREHOUSE, qty=2, posting_date="2026-08-21")
		make_stock_entry(item_code=ITEM, target="_Test Warehouse - _TC", qty=1, rate=50, posting_date="2026-08-20")

		# items with a balance get a group of only their opening, and items without stock none
		data = get_rows(item_code=None, warehouse=WAREHOUSE, group_by="Group by Item", show_items_without_entries=1)
		groups = {d.group_value: d.rows for d in data}
		self.assertEqual([(d.voucher_type, d.qty_after_transaction, d.item_name) for d in groups[still]], [("Opening", 6, still)])
		self.assertIn(ITEM, groups)
		self.assertNotIn(emptied, groups)

		headers = get_group_headers(get_rows(item_code=None, warehouse=WAREHOUSE, group_by="Group by Item-Warehouse",
			show_items_without_entries=1))
		self.assertIn((still, WAREHOUSE, 6), [(d.item_code, d.warehouse, d.qty_after_transaction) for d in headers])

		# off by default
		data = get_rows(item_code=None, warehouse=WAREHOUSE, group_by="Group by Item")
		self.assertNotIn(still, [d.group_value for d in data])

		# one item shows all its openings without the option, also at 0, grouped or not
		self.assertEqual([(d.voucher_type, d.qty_after_transaction) for d in get_rows(item_code=emptied)], [("Opening", 0)])
		for group_by in ("Group by Item", "Group by Item-Warehouse", "Group by Warehouse"):
			with self.subTest(group_by=group_by):
				for item_code, qty in ((still, 6), (emptied, 0)):
					headers = get_group_headers(get_rows(item_code=item_code, group_by=group_by))
					self.assertEqual([(d.voucher_type, d.qty_after_transaction) for d in headers], [("Opening", qty)])

		# including warehouses without entries
		headers = get_group_headers(get_rows(group_by="Group by Warehouse"))
		self.assertIn(("_Test Warehouse - _TC", 1), [(d.warehouse, d.qty_after_transaction) for d in headers])

	def test_template_item(self):
		from erpnext.controllers.item_variant import create_variant
		from erpnext.stock.doctype.item.test_item import make_item
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		template = make_item("_Test Stock Ledger Template", {
			"is_stock_item": 1, "has_variants": 1, "attributes": [{"attribute": "Test Size"}],
		}).name
		small = create_variant(template, {"Test Size": "Small"}).insert().name
		make_stock_entry(item_code=small, target=WAREHOUSE, qty=3, rate=10, posting_date="2026-08-20")
		make_stock_entry(item_code=small, target=OTHER_WAREHOUSE, qty=2, rate=10, posting_date="2026-09-03")

		# one variant is one item, with its opening and running total
		data = get_rows(item_code=template, warehouse=GROUP)
		self.assertEqual([(d.voucher_type, d.qty_after_transaction) for d in data], [("Opening", 3), ("Stock Entry", 5)])

		medium = create_variant(template, {"Test Size": "Medium"}).insert().name
		make_stock_entry(item_code=medium, target=OTHER_WAREHOUSE, qty=7, rate=10, posting_date="2026-09-04")

		# several variants are several items: each row keeps its own balance, and there is no opening
		data = get_rows(item_code=template, warehouse=GROUP)
		self.assertEqual([(d.voucher_type, d.qty_after_transaction) for d in data], [("Stock Entry", 2), ("Stock Entry", 7)])

	def test_group_by(self):
		def groups(group_by, key):
			return [d.get(key) for d in get_group_headers(get_rows(group_by=group_by))]

		self.assertEqual(groups("Group by Warehouse", "warehouse"), [WAREHOUSE, OTHER_WAREHOUSE])
		self.assertEqual(groups("Group by Voucher", "voucher_no"), [self.receipt.name, self.issue.name, self.transfer.name])
		# stock entries have no party
		self.assertEqual(groups("Group by Party", "party"), ["_Test Supplier", None])

		self.assertEqual([(d.item_code, d.voucher_type) for d in get_group_headers(get_rows(group_by="Group by Item"))],
			[(ITEM, "Opening")])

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
		self.assertEqual((data[0].qty_after_transaction, data[0].valuation_rate, data[0].uom), (50, 10, "_Test UOM 1"))

	def test_filters(self):
		def vouchers(**filters):
			return [d.voucher_no for d in get_rows(**filters) if d.voucher_type != "Opening"]

		self.assertEqual(vouchers(party_type="Supplier", party="_Test Supplier"), [self.receipt.name])
		self.assertEqual(vouchers(to_date="2026-09-04"), [self.receipt.name])
		self.assertEqual(vouchers(item_code=None, item_group="Products", voucher_no=self.issue.name), [self.issue.name])

		if not frappe.db.exists("Brand", "_Test Stock Ledger Brand"):
			frappe.get_doc({"doctype": "Brand", "brand": "_Test Stock Ledger Brand"}).insert()
		# no item has the brand, so no entries
		self.assertEqual(vouchers(item_code=None, brand="_Test Stock Ledger Brand"), [])
