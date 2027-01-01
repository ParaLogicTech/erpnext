# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from erpnext.controllers.stock_controller import (
	WarehouseRequired,
	compare_existing_and_expected_gle,
	get_future_stock_vouchers,
	update_gl_entries_after,
	update_item_qty_from_availability,
)
from erpnext.stock.doctype.batch.test_batch import make_batch_with_stock, make_transaction_type
from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.packing_slip.packing_slip import make_delivery_note as make_delivery_note_from_packing_slip
from erpnext.stock.doctype.packing_slip.test_packing_slip import (
	PACKED_ITEM,
	PACKING_MATERIAL,
	create_packing_slip,
	make_test_packing_items,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

test_dependencies = ["Project"]

WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"
ITEM = "_Test Stock Controller Item"
SERIAL_BATCH_ITEM = "_Test Stock Controller Serial Batch Item"


class TestStockController(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(ITEM, {"is_stock_item": 1, "valuation_method": "FIFO"})
		make_item(SERIAL_BATCH_ITEM, {"is_stock_item": 1, "has_serial_no": 1, "has_batch_no": 1})
		make_test_packing_items()

	def setUp(self):
		frappe.db.savepoint("before_test_stock_controller")
		self.addCleanup(frappe.db.rollback, save_point="before_test_stock_controller")
		self.addCleanup(frappe.clear_document_cache, "Company", "_Test Company")

		# Stock posts GL Entries only with perpetual inventory. Other tests turn it off, and their rollback leaves
		# the cached value behind
		frappe.db.set_value("Company", "_Test Company", "enable_perpetual_inventory", 1)
		frappe.clear_document_cache("Company", "_Test Company")
		frappe.local.enable_perpetual_inventory = {}
		self.addCleanup(setattr, frappe.local, "enable_perpetual_inventory", {})

	def test_item_qty_from_availability(self):
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=10, basic_rate=100)

		# Rows of the same item and warehouse share what's in stock, in order
		out = update_item_qty_from_availability(frappe.as_json([
			{"name": "row1", "item_code": ITEM, "warehouse": WAREHOUSE, "stock_qty": 4, "conversion_factor": 1},
			{"name": "row2", "item_code": ITEM, "warehouse": WAREHOUSE, "stock_qty": 12, "conversion_factor": 2},
			{"name": "row3", "item_code": ITEM, "warehouse": WAREHOUSE, "stock_qty": 1, "conversion_factor": 1},
			{"name": "row4", "item_code": ITEM, "warehouse": OTHER_WAREHOUSE, "stock_qty": 1, "conversion_factor": 1},
			{"name": "row5", "item_code": ITEM},
			# A conversion factor of 0 counts as 1
			{"name": "row6", "item_code": ITEM, "warehouse": OTHER_WAREHOUSE, "stock_qty": 1, "conversion_factor": 0},
		]))
		self.assertEqual(out, {
			"row1": {"actual_qty": 10},
			"row2": {"actual_qty": 10, "qty": 3},
			"row3": {"actual_qty": 10, "qty": 0},
			"row4": {"actual_qty": 0, "qty": 0},
			"row6": {"actual_qty": 0, "qty": 0},
		})

	def test_item_qty_from_availability_with_packages(self):
		make_stock_entry(item_code=ITEM, target=OTHER_WAREHOUSE, qty=10, basic_rate=100)
		make_stock_entry(item_code=PACKING_MATERIAL, target=WAREHOUSE, qty=1, basic_rate=10)
		ps = create_packing_slip(items=[{"item_code": ITEM, "qty": 6, "source_warehouse": OTHER_WAREHOUSE}])

		# Packed stock is left to the rows delivering the packages
		out = update_item_qty_from_availability(frappe.as_json([
			{"name": "row1", "item_code": ITEM, "warehouse": OTHER_WAREHOUSE, "packing_slip": ps.name, "stock_qty": 6},
			{"name": "row2", "item_code": ITEM, "warehouse": OTHER_WAREHOUSE, "stock_qty": 3, "conversion_factor": 1},
			{"name": "row3", "item_code": ITEM, "warehouse": OTHER_WAREHOUSE, "stock_qty": 5, "conversion_factor": 1},
		]))
		self.assertEqual(out, {
			"row1": {"actual_qty": 10},
			"row2": {"actual_qty": 10},
			"row3": {"actual_qty": 10, "qty": 1},
		})

	def test_item_qty_from_availability_with_expired_stock(self):
		item = make_item("_Test Stock Controller Expiry Item", {"is_stock_item": 1, "has_batch_no": 1}).name
		make_batch_with_stock(item, "_Test Stock Controller Usable", qty=4)
		make_batch_with_stock(item, "_Test Stock Controller Expired", qty=6, expiry_date=add_days(today(), -1), days_ago=5)
		make_transaction_type("_Test Stock Controller Expired Sales", allow_expired_stock=1)

		rows = frappe.as_json([
			{"name": "row1", "item_code": item, "warehouse": WAREHOUSE, "stock_qty": 20, "conversion_factor": 1},
		])
		self.assertEqual(update_item_qty_from_availability(rows), {"row1": {"actual_qty": 10, "qty": 4}})
		self.assertEqual(update_item_qty_from_availability(rows, "_Test Stock Controller Expired Sales"),
			{"row1": {"actual_qty": 10, "qty": 10}})

	def test_gl_entries_reposted(self):
		se = make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=1, basic_rate=100, posting_date="2025-01-10")
		later = make_stock_entry(item_code=ITEM, target=OTHER_WAREHOUSE, qty=1, basic_rate=100, posting_date="2025-01-20")

		self.assertEqual(get_future_stock_vouchers("2025-01-10", "00:00:00", for_items=[ITEM]), [
			("Stock Entry", se.name), ("Stock Entry", later.name),
		])
		self.assertEqual(get_future_stock_vouchers("2025-01-10", "00:00:00", for_warehouses=[OTHER_WAREHOUSE], for_items=[ITEM]), [
			("Stock Entry", later.name),
		])
		self.assertEqual(get_future_stock_vouchers("2025-01-15", "00:00:00", item_warehouse_list=[(ITEM, WAREHOUSE)]), [])

		# Missing GL Entries are made again, others are left as they are
		frappe.db.delete("GL Entry", {"voucher_no": se.name})
		later_gle = frappe.get_all("GL Entry", {"voucher_no": later.name}, pluck="name")
		update_gl_entries_after("2025-01-10", "00:00:00", for_items=[ITEM])
		self.assertEqual(frappe.db.count("GL Entry", {"voucher_no": se.name}), 2)
		self.assertEqual(frappe.get_all("GL Entry", {"voucher_no": later.name}, pluck="name"), later_gle)

	def test_compare_gl_entries(self):
		existing = [
			frappe._dict(account="A", cost_center="C", debit=100, credit=0),
			frappe._dict(account="A", cost_center="C", debit=0, credit=40),
			frappe._dict(account="B", debit=0, credit=60),
		]
		self.assertTrue(compare_existing_and_expected_gle(existing, [
			frappe._dict(account="A", cost_center="C", debit=60.001), frappe._dict(account="B", party_type="", credit=60),
		]))
		self.assertFalse(compare_existing_and_expected_gle(existing, [
			frappe._dict(account="A", debit=60), frappe._dict(account="B", credit=60),
		]))

		# split differently by project
		existing[0].project = "P1"
		existing[1].project = "P2"
		expected = [frappe._dict(account="A", cost_center="C", project="P1", debit=60), frappe._dict(account="B", credit=60)]
		self.assertTrue(compare_existing_and_expected_gle(existing, expected))
		self.assertFalse(compare_existing_and_expected_gle(existing, expected, all_dimensions=True))

		# an account that nets to zero
		expected.append(frappe._dict(account="D", debit=0, credit=0))
		self.assertFalse(compare_existing_and_expected_gle(existing, expected))
		self.assertTrue(compare_existing_and_expected_gle(existing, expected, ignore_zero_balances=True))

	def test_expense_account_and_warehouse_checks(self):
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=5, basic_rate=100)

		# A balance sheet expense account: allowed only by a Transaction Type that allows it
		dn = create_delivery_note(item_code=ITEM, qty=1, do_not_save=True)
		dn.items[0].expense_account = "_Test Bank - _TC"
		self.assertRaisesRegex(frappe.ValidationError, "must be a 'Profit or Loss' account", dn.check_expense_account, dn.items[0])
		for name, allow in [("_Test Stock Controller Type", 0), ("_Test Stock Controller Type 2", 1)]:
			frappe.get_doc({
				"doctype": "Transaction Type", "transaction_type_name": name, "selling": 1, "allow_non_profit_and_loss_expense_account": allow,
			}).insert()
		dn.transaction_type = "_Test Stock Controller Type"
		self.assertRaisesRegex(frappe.ValidationError, "must be a 'Profit or Loss' account", dn.check_expense_account, dn.items[0])
		dn.transaction_type = "_Test Stock Controller Type 2"
		dn.check_expense_account(dn.items[0])

		dn = create_delivery_note(item_code=ITEM, qty=1, do_not_save=True)
		dn.items[0].cost_center = None
		dn.cost_center = None
		self.assertRaisesRegex(frappe.ValidationError, "Cost Center is mandatory", dn.check_expense_account, dn.items[0])
		dn.items[0].expense_account = None
		self.assertRaisesRegex(frappe.ValidationError, "Expense Account not set", dn.check_expense_account, dn.items[0])

		dn = create_delivery_note(item_code=ITEM, qty=1, do_not_save=True)
		dn.items[0].warehouse = None
		self.assertRaises(WarehouseRequired, dn.validate_warehouse_mandatory)
		dn.items[0].item_code = "_Test Non Stock Item"
		dn.validate_warehouse_mandatory()

	def test_warehouse_stock_types_for_sales_and_purchases(self):
		from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
		from erpnext.stock.utils import InvalidWarehouseStockType

		warehouses = {}
		for stock_type in ("In Transit", "In Progress"):
			warehouse_type = f"_Test {stock_type}"
			if not frappe.db.exists("Warehouse Type", warehouse_type):
				frappe.get_doc({"doctype": "Warehouse Type", "name": warehouse_type, "stock_type": stock_type}).insert()
			warehouses[stock_type] = create_warehouse(f"_Test Stock Controller {stock_type} Warehouse", {"warehouse_type": warehouse_type})
			make_stock_entry(item_code=ITEM, target=warehouses[stock_type], qty=1, basic_rate=100)

		for warehouse in warehouses.values():
			dn = create_delivery_note(item_code=ITEM, qty=1, warehouse=warehouse, do_not_save=True)
			self.assertRaises(InvalidWarehouseStockType, dn.validate_warehouse)

		po = create_purchase_order(item_code=ITEM, qty=1, warehouse=warehouses["In Transit"], do_not_save=True)
		self.assertRaises(InvalidWarehouseStockType, po.validate_warehouse)
		po = create_purchase_order(item_code=ITEM, qty=1, warehouse=warehouses["In Progress"], do_not_save=True)
		po.validate_warehouse()

	def test_serial_no_batch(self):
		batch = frappe.get_doc({"doctype": "Batch", "batch_id": "_TSC-B1", "item": SERIAL_BATCH_ITEM}).insert()
		other_batch = frappe.get_doc({"doctype": "Batch", "batch_id": "_TSC-B2", "item": SERIAL_BATCH_ITEM}).insert()
		make_stock_entry(item_code=SERIAL_BATCH_ITEM, target=WAREHOUSE, qty=1, basic_rate=100, serial_no="_TSC-SN-1", batch_no=batch.name)

		se = make_stock_entry(item_code=SERIAL_BATCH_ITEM, source=WAREHOUSE, qty=1, serial_no="_TSC-SN-1", batch_no=other_batch.name, do_not_save=True)
		self.assertRaisesRegex(frappe.ValidationError, "does not belong to Batch", se.insert)

	def test_batch_expiry_date_and_return_rate(self):
		make_item("_Test Stock Controller Batch Item", {"is_stock_item": 1, "has_batch_no": 1})
		batch = frappe.get_doc({"doctype": "Batch", "batch_id": "_TSC-B3", "item": "_Test Stock Controller Batch Item", "expiry_date": "2033-12-31"}).insert()

		se = make_stock_entry(item_code="_Test Stock Controller Batch Item", target=WAREHOUSE, qty=2, basic_rate=50, batch_no=batch.name, do_not_save=True)
		se.items[0].batch_expiry_date = "2034-06-30"
		se.auto_create_batches("t_warehouse")
		self.assertEqual(str(frappe.db.get_value("Batch", batch.name, "expiry_date")), "2034-06-30")

		se.insert()
		se.submit()
		rate = se.get_incoming_rate_for_sales_return(item_code="_Test Stock Controller Batch Item", against_document_type="Stock Entry", against_document=se.name)
		self.assertEqual(rate, 50)

	def test_vehicle_fields(self):
		se = make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=1, basic_rate=100, do_not_save=True)
		se.items[0].vehicle = "_Test Vehicle"
		se.validate_vehicle_item()
		self.assertIsNone(se.items[0].vehicle)

		dn = create_delivery_note(item_code=ITEM, qty=2, do_not_save=True)
		dn.items[0].is_vehicle = 1
		self.assertRaisesRegex(frappe.ValidationError, "Vehicle must be set", dn.validate_vehicle_item)
		dn.items[0].vehicle = "_Test Vehicle"
		self.assertRaisesRegex(frappe.ValidationError, "can not be greater than 1", dn.validate_vehicle_item)
		dn.items[0].qty = 1
		dn.validate_vehicle_item()
		self.assertEqual(dn.items[0].serial_no, "_Test Vehicle")

	def test_packing_slip_validations(self):
		make_stock_entry(item_code=PACKED_ITEM, target=WAREHOUSE, qty=10, basic_rate=100)
		make_stock_entry(item_code=PACKING_MATERIAL, target=WAREHOUSE, qty=10, basic_rate=10)
		ps = create_packing_slip(qty=2, customer="_Test Customer")

		def get_dn(**changes):
			dn = make_delivery_note_from_packing_slip(ps.name)
			for fieldname, value in changes.items():
				if fieldname.startswith("row_"):
					dn.items[0].set(fieldname[4:], value)
				else:
					dn.set(fieldname, value)
			return dn

		get_dn().validate_packing_slips()
		for changes, error in [
			({"row_packing_slip": "_Test No Packing Slip"}, "does not exist"),
			({"company": "_Test Company 1"}, "Company does not match"),
			({"project": "_Test Project"}, "Project does not match"),
			({"customer": "_Test Customer 1"}, "Customer does not match"),
			({"row_weight_uom": "Gram"}, "Weight UOM does not match"),
			({"row_warehouse": WAREHOUSE}, "Warehouse does not match"),
			({"row_packing_slip_item": None}, "Missing Packing Slip Row Reference"),
			({"row_qty": 1}, "Qty does not match"),
		]:
			with self.assertRaisesRegex(frappe.ValidationError, error, msg=str(changes)):
				get_dn(**changes).validate_packing_slips()

		# Returns take delivered packing slips only
		self.assertRaisesRegex(frappe.ValidationError, "because its status is", get_dn(is_return=1).validate_packing_slips)

		draft = create_packing_slip(qty=1, do_not_submit=True)
		self.assertRaisesRegex(frappe.ValidationError, "is in draft", get_dn(row_packing_slip=draft.name).validate_packing_slips)
		dn = get_dn()
		ps.cancel()
		self.assertRaisesRegex(frappe.ValidationError, "is cancelled", dn.validate_packing_slips)
