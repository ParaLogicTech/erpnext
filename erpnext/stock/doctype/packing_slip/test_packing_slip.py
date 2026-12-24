# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import flt

from erpnext.buying.doctype.purchase_order.purchase_order import (
	make_packing_slip as make_packing_slip_from_purchase_order,
)
from erpnext.buying.doctype.purchase_order.purchase_order import make_rm_stock_entry
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
from erpnext.selling.doctype.sales_order.sales_order import make_packing_slip as make_packing_slip_from_sales_order
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.packing_slip.packing_slip import (
	_get_packing_slips_for_reassignment,
	_get_sales_orders_for_reassignment,
	make_delivery_note,
	make_pallet_packing_slip,
	make_sales_invoice,
	make_target_packing_slip,
	make_unpack_packing_slip,
	reassign_sales_order,
)
from erpnext.stock.doctype.packing_slip.packing_slip import (
	make_stock_entry as make_stock_entry_from_packing_slip,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.utils import assert_raises_and_rollback

test_dependencies = ["Item", "Warehouse", "Customer"]

COMPANY = "_Test Company"
SOURCE_WAREHOUSE = "_Test Warehouse - _TC"
PACKED_WAREHOUSE = "_Test Warehouse 1 - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 2 - _TC"
REJECTED_WAREHOUSE = "_Test Rejected Warehouse - _TC"

PACKED_ITEM = "_Test Packing Slip Item"
EXPENSIVE_ITEM = "_Test Packing Slip Item 2"
PACKING_MATERIAL = "_Test Packing Slip Carton"
PACKAGE_TYPE = "_Test Packing Slip Box"
PALLET_TYPE = "_Test Packing Slip Pallet"


class TestPackingSlip(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_test_packing_items()

	def setUp(self):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)
		make_stock_entry(item_code=PACKED_ITEM, target=SOURCE_WAREHOUSE, qty=100, basic_rate=100)
		make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=100, basic_rate=10)

	def test_in_transit_warehouse_refused(self):
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
		from erpnext.stock.utils import InvalidWarehouseStockType

		if not frappe.db.exists("Warehouse Type", "_Test In Transit"):
			frappe.get_doc({"doctype": "Warehouse Type", "name": "_Test In Transit", "stock_type": "In Transit"}).insert()
		transit = create_warehouse("_Test Packing Slip Transit Warehouse", {"warehouse_type": "_Test In Transit"})

		ps = create_packing_slip(do_not_save=True)
		ps.items[0].source_warehouse = transit
		self.assertRaises(InvalidWarehouseStockType, ps.validate_warehouse)

		ps = create_packing_slip(target_warehouse=transit, do_not_save=True)
		self.assertRaises(InvalidWarehouseStockType, ps.validate_warehouse)

	def test_packing_from_stock(self):
		source_qty = get_bin_qty(PACKED_ITEM, SOURCE_WAREHOUSE)
		packed_qty = get_bin_qty(PACKED_ITEM, PACKED_WAREHOUSE)
		material_qty = get_bin_qty(PACKING_MATERIAL, SOURCE_WAREHOUSE)

		ps = create_packing_slip(qty=10)

		self.assertEqual(ps.status, "In Stock")
		self.assertEqual(ps.warehouse, PACKED_WAREHOUSE)
		self.assertEqual(ps.title, PACKAGE_TYPE)
		self.assertEqual(ps.packed_items, PACKED_ITEM)
		self.assertEqual(ps.can_reassign, 1)

		# Packaging material comes from the Package Type
		self.assertEqual(len(ps.packaging_items), 1)
		self.assertEqual(ps.packaging_items[0].item_code, PACKING_MATERIAL)
		self.assertEqual(ps.packaging_items[0].qty, 1)

		# Weights: 10 x 2 kg net, 10 x 0.1 kg item tare, 1 x 0.5 kg carton tare
		self.assertEqual(ps.total_qty, 10)
		self.assertEqual(ps.total_net_weight, 20)
		self.assertEqual(ps.total_tare_weight, 1.5)
		self.assertEqual(ps.total_gross_weight, 21.5)
		self.assertEqual(ps.weight_uom, "Kg")

		self.assertEqual(get_bin_qty(PACKED_ITEM, SOURCE_WAREHOUSE), source_qty - 10)
		self.assertEqual(get_bin_qty(PACKED_ITEM, PACKED_WAREHOUSE), packed_qty + 10)
		self.assertEqual(get_bin_qty(PACKING_MATERIAL, SOURCE_WAREHOUSE), material_qty - 1)

		# The packed item's valuation includes the consumed packaging material
		self.assertEqual(ps.items[0].cost_percentage, 100)
		packed_sle = frappe.get_all("Stock Ledger Entry", filters={
			"voucher_type": "Packing Slip", "voucher_no": ps.name, "warehouse": PACKED_WAREHOUSE,
		}, fields=["actual_qty", "stock_value_difference", "packing_slip"])
		self.assertEqual(len(packed_sle), 1)
		self.assertEqual(packed_sle[0].packing_slip, ps.name)
		self.assertEqual(flt(packed_sle[0].stock_value_difference), 10 * 100 + 10)

		ps.cancel()
		self.assertEqual(ps.status, "Cancelled")
		self.assertFalse(ps.warehouse)
		self.assertEqual(get_bin_qty(PACKED_ITEM, SOURCE_WAREHOUSE), source_qty)
		self.assertEqual(get_bin_qty(PACKED_ITEM, PACKED_WAREHOUSE), packed_qty)
		self.assertEqual(get_bin_qty(PACKING_MATERIAL, SOURCE_WAREHOUSE), material_qty)

	def test_cost_percentage_split_by_valuation(self):
		make_stock_entry(item_code=EXPENSIVE_ITEM, target=SOURCE_WAREHOUSE, qty=10, basic_rate=300)

		ps = create_packing_slip(items=[
			{"item_code": PACKED_ITEM, "qty": 1},
			{"item_code": EXPENSIVE_ITEM, "qty": 1},
		], do_not_submit=True)

		self.assertEqual(ps.items[0].cost_percentage, 25)
		self.assertEqual(ps.items[1].cost_percentage, 75)

	def test_qty_and_weight_validations(self):
		ps = create_packing_slip(qty=0, do_not_save=True)
		self.assertRaises(frappe.ValidationError, ps.insert)

		ps = create_packing_slip(qty=-1, do_not_save=True)
		self.assertRaises(frappe.ValidationError, ps.insert)

		ps = create_packing_slip(qty=1, do_not_save=True)
		ps.items[0].net_weight_per_unit = -1
		self.assertRaises(frappe.ValidationError, ps.insert)

		non_stock_item = make_item("_Test Packing Slip Non Stock Item", {"is_stock_item": 0})
		ps = create_packing_slip(items=[{"item_code": non_stock_item.name, "qty": 1}], do_not_save=True)
		self.assertRaises(frappe.ValidationError, ps.insert)

	def test_insufficient_stock(self):
		ps = create_packing_slip(qty=get_bin_qty(PACKED_ITEM, SOURCE_WAREHOUSE) + 1, do_not_submit=True)
		assert_raises_and_rollback(self, frappe.ValidationError, ps.submit)

	def test_packing_against_sales_order(self):
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)

		ps = make_packing_slip_from_sales_order(so.name, warehouse=PACKED_WAREHOUSE)
		self.assertEqual(ps.customer, so.customer)
		self.assertEqual(ps.target_warehouse, PACKED_WAREHOUSE)
		self.assertEqual(ps.items[0].qty, 10)
		self.assertEqual(ps.items[0].sales_order_item, so.items[0].name)
		self.assertEqual(ps.items[0].source_warehouse, SOURCE_WAREHOUSE)
		self.assertEqual(ps.package_type, None)

		ps.package_type = PACKAGE_TYPE
		ps.items[0].qty = 6
		ps.insert()
		ps.submit()

		self.assertEqual(ps.title, f"{PACKAGE_TYPE} for {so.customer_name}")
		self.assertEqual(ps.can_reassign, 0)
		so.reload()
		self.assertEqual(so.items[0].packed_qty, 6)

		# Only the unpacked qty can be packed next
		ps2 = make_packing_slip_from_sales_order(so.name, warehouse=PACKED_WAREHOUSE)
		self.assertEqual(ps2.items[0].qty, 4)

		# Over-packing
		ps2.package_type = PACKAGE_TYPE
		ps2.items[0].qty = 5
		ps2.insert()
		assert_raises_and_rollback(self, frappe.ValidationError, ps2.submit)

		ps.cancel()
		so.reload()
		self.assertEqual(so.items[0].packed_qty, 0)

	def test_sales_order_validations(self):
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE, do_not_submit=True)
		ps = create_packing_slip(qty=1, do_not_save=True)
		ps.items[0].sales_order = so.name
		ps.items[0].sales_order_item = so.items[0].name
		self.assertRaises(frappe.ValidationError, ps.insert)

		so.submit()
		so.update_status("On Hold")
		self.assertRaises(frappe.ValidationError, ps.insert)

		so.update_status("Draft")
		ps.insert()
		self.assertEqual(ps.customer, so.customer)

	def test_deliver_packing_slip(self):
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		ps = create_packing_slip_from_sales_order(so)

		dn = make_delivery_note(ps.name)
		self.assertEqual(dn.customer, so.customer)
		self.assertEqual(len(dn.items), 1)
		self.assertEqual(dn.items[0].packing_slip, ps.name)
		self.assertEqual(dn.items[0].packing_slip_item, ps.items[0].name)
		self.assertEqual(dn.items[0].sales_order_item, so.items[0].name)
		self.assertEqual(dn.items[0].warehouse, PACKED_WAREHOUSE)
		self.assertEqual(dn.items[0].qty, 10)
		self.assertEqual(dn.items[0].rate, so.items[0].rate)
		dn.insert()
		dn.submit()

		ps.reload()
		self.assertEqual(ps.status, "Delivered")
		self.assertFalse(ps.warehouse)

		# A delivered package cannot be delivered again
		self.assertRaises(frappe.ValidationError, make_delivery_note(ps.name).insert)

		dn.cancel()
		ps.reload()
		self.assertEqual(ps.status, "In Stock")
		self.assertEqual(ps.warehouse, PACKED_WAREHOUSE)

	def test_delivery_return(self):
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		ps = create_packing_slip_from_sales_order(so)
		dn = make_delivery_note(ps.name)
		dn.insert()
		dn.submit()

		# The whole package comes back into stock
		full_return = make_sales_return(dn.name)
		self.assertEqual(full_return.items[0].packing_slip, ps.name)
		full_return.insert()
		full_return.submit()

		ps.reload()
		self.assertEqual(ps.status, "In Stock")
		self.assertEqual(ps.warehouse, PACKED_WAREHOUSE)

		full_return.cancel()
		ps.reload()
		self.assertEqual(ps.status, "Delivered")

		# Part of a package comes back loose, outside the package
		partial_return = make_sales_return(dn.name)
		partial_return.items[0].qty = -4
		partial_return.reopen_order = 1
		partial_return.insert()
		partial_return.submit()
		self.assertFalse(partial_return.items[0].packing_slip)

		ps.reload()
		self.assertEqual(ps.status, "Delivered")
		self.assertEqual(ps.items[0].unpacked_return_qty, 4)
		so.reload()
		self.assertEqual(so.items[0].packed_qty, 6)

		partial_return.cancel()
		ps.reload()
		self.assertEqual(ps.items[0].unpacked_return_qty, 0)
		so.reload()
		self.assertEqual(so.items[0].packed_qty, 10)

	def test_delivery_return_from_pallet(self):
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		cartons = [create_packing_slip_from_sales_order(so, qty=5) for i in range(2)]
		pallet = make_pallet([d.name for d in cartons])
		pallet.insert()
		pallet.submit()

		dn = make_delivery_note(pallet.name)
		dn.insert()
		dn.submit()

		partial_return = make_sales_return(dn.name)
		partial_return.items[0].qty = -3
		partial_return.remove(partial_return.items[1])
		partial_return.reopen_order = 1
		partial_return.insert()
		partial_return.submit()

		# The loose qty is out of the pallet and out of the carton it was in
		pallet.reload()
		cartons[0].reload()
		cartons[1].reload()
		self.assertEqual([d.unpacked_return_qty for d in pallet.items], [3, 0])
		self.assertEqual(cartons[0].items[0].unpacked_return_qty, 3)
		self.assertEqual(cartons[1].items[0].unpacked_return_qty, 0)
		so.reload()
		self.assertEqual(so.items[0].packed_qty, 7)

	def test_partial_delivery_not_allowed(self):
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		ps = create_packing_slip_from_sales_order(so)

		dn = make_delivery_note(ps.name)
		dn.items[0].qty = 5
		self.assertRaises(frappe.ValidationError, dn.insert)

	def test_invoice_packing_slip_with_stock_update(self):
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		ps = create_packing_slip_from_sales_order(so)

		si = make_sales_invoice(ps.name)
		self.assertEqual(si.update_stock, 1)
		self.assertEqual(si.items[0].packing_slip, ps.name)
		self.assertEqual(si.items[0].warehouse, PACKED_WAREHOUSE)
		si.insert()
		si.submit()

		ps.reload()
		self.assertEqual(ps.status, "Delivered")

		si.cancel()
		ps.reload()
		self.assertEqual(ps.status, "In Stock")

	def test_nesting_packing_slips(self):
		ps1 = create_packing_slip(qty=5)
		ps2 = create_packing_slip(qty=3)

		pallet = make_pallet([ps1.name, ps2.name])
		self.assertEqual(pallet.company, COMPANY)
		self.assertEqual(len(pallet.items), 2)
		self.assertEqual(pallet.items[0].source_packing_slip, ps1.name)
		self.assertEqual(pallet.items[0].packing_slip_item, ps1.items[0].name)
		self.assertEqual(pallet.items[0].source_warehouse, PACKED_WAREHOUSE)
		self.assertEqual(pallet.target_warehouse, PACKED_WAREHOUSE)
		self.assertEqual([d.source_packing_slip for d in pallet.packing_slips], [ps1.name, ps2.name])

		pallet.insert()

		# Nested totals: source packages' weights plus the pallet's own packaging
		self.assertEqual(pallet.total_qty, 8)
		self.assertEqual(pallet.total_net_weight, ps1.total_net_weight + ps2.total_net_weight)
		self.assertEqual(pallet.total_tare_weight, ps1.total_tare_weight + ps2.total_tare_weight + 5)

		pallet.submit()
		for ps in (ps1, ps2):
			ps.reload()
			self.assertEqual(ps.status, "Nested")
			self.assertFalse(ps.warehouse)

		# A nested package cannot be delivered on its own
		self.assertRaises(frappe.ValidationError, make_delivery_note(ps1.name).insert)

		pallet.cancel()
		for ps in (ps1, ps2):
			ps.reload()
			self.assertEqual(ps.status, "In Stock")
			self.assertEqual(ps.warehouse, PACKED_WAREHOUSE)

	def test_nesting_validations(self):
		draft_ps = create_packing_slip(qty=1, do_not_submit=True)
		pallet = make_pallet(draft_ps.name)
		self.assertRaises(frappe.ValidationError, pallet.insert)

		ps = create_packing_slip(qty=1)
		pallet = make_pallet(ps.name)
		pallet.items[0].qty = 2
		self.assertRaises(frappe.ValidationError, pallet.insert)

		customer_ps = create_packing_slip(qty=1, customer="_Test Customer")
		pallet = make_pallet(customer_ps.name)
		pallet.customer = "_Test Customer 1"
		self.assertRaises(frappe.ValidationError, pallet.insert)

		pallet = make_pallet(ps.name)
		pallet.insert()
		pallet.items[0].source_packing_slip = pallet.name
		self.assertRaisesRegex(frappe.ValidationError, "Row #1: Source Packing Slip cannot be the same", pallet.save)

		# Nested rows keep the source row's orders
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		pallet = make_pallet(create_packing_slip_from_sales_order(so, qty=2).name)
		pallet.items[0].sales_order = None
		pallet.items[0].sales_order_item = None
		self.assertRaisesRegex(frappe.ValidationError, "Sales Order does not match with Source", pallet.insert)

	def test_source_stock_qty(self):
		from erpnext.stock.doctype.batch.test_batch import make_new_batch
		from erpnext.stock.doctype.packing_slip.packing_slip import get_source_stock_qty

		# Packages in the source warehouse are left out
		create_packing_slip(qty=3, target_warehouse=SOURCE_WAREHOUSE)
		in_stock = get_bin_qty(PACKED_ITEM, SOURCE_WAREHOUSE)
		unpacked_qty = in_stock - flt(frappe.db.get_value("Bin", {"item_code": PACKED_ITEM, "warehouse": SOURCE_WAREHOUSE},
			"packed_qty"))
		self.assertLessEqual(unpacked_qty, in_stock - 3)

		ps = create_packing_slip(qty=1, do_not_save=True)
		self.assertEqual(ps.items[0].unpacked_qty, unpacked_qty)
		self.assertEqual(ps.packaging_items[0].actual_qty, get_bin_qty(PACKING_MATERIAL, SOURCE_WAREHOUSE))

		# Per batch
		batch_item = make_item("_Test Packing Slip Batch Item", {"is_stock_item": 1, "has_batch_no": 1}).name
		batch_no = make_new_batch(item_code=batch_item, batch_id="_TPS Loose Qty Batch").name
		other_batch_no = make_new_batch(item_code=batch_item, batch_id="_TPS Loose Qty Other Batch").name
		for d in (batch_no, other_batch_no):
			make_stock_entry(item_code=batch_item, target=SOURCE_WAREHOUSE, qty=5, basic_rate=10, batch_no=d)
		batch_unpacked_qty = get_source_stock_qty(frappe._dict({
			"item_code": batch_item,
			"source_warehouse": SOURCE_WAREHOUSE,
			"batch_no": batch_no,
			"child_doctype": "Packing Slip Item",
		})).unpacked_qty

		create_packing_slip(items=[{"item_code": batch_item, "qty": 2, "batch_no": batch_no}],
			target_warehouse=SOURCE_WAREHOUSE)
		ps = create_packing_slip(items=[{"item_code": batch_item, "qty": 1, "batch_no": batch_no}], do_not_save=True)
		self.assertEqual(ps.items[0].unpacked_qty, batch_unpacked_qty - 2)

		# Rows taken from a package and unpacking rows take no unpacked stock
		pallet = make_pallet([create_packing_slip(qty=1).name])
		self.assertEqual(pallet.items[0].unpacked_qty, 0)

		unpack = make_unpack_packing_slip(create_packing_slip(qty=1).name)
		self.assertEqual(unpack.items[0].unpacked_qty, 0)

	def test_unpack_packing_slip(self):
		packed_qty = get_bin_qty(PACKED_ITEM, PACKED_WAREHOUSE)
		material_qty = get_bin_qty(PACKING_MATERIAL, SOURCE_WAREHOUSE)

		ps = create_packing_slip(qty=10)

		unpack = make_unpack_packing_slip(ps.name)
		self.assertEqual(unpack.is_unpack, 1)
		self.assertEqual(unpack.unpack_against, ps.name)
		self.assertEqual(unpack.target_warehouse, PACKED_WAREHOUSE)
		self.assertEqual(unpack.items[0].qty, -10)
		self.assertEqual(unpack.items[0].unpack_against_row, ps.items[0].name)
		self.assertEqual(unpack.packaging_items[0].qty, -1)

		unpack.insert()
		self.assertEqual(unpack.total_qty, -10)
		self.assertLess(unpack.total_gross_weight, 0)
		unpack.submit()
		self.assertEqual(unpack.status, "Unpacked")

		ps.reload()
		self.assertEqual(ps.status, "Unpacked")
		self.assertFalse(ps.warehouse)

		# Contents stay in the warehouse, out of the package. Packaging material goes back.
		self.assertEqual(get_bin_qty(PACKED_ITEM, PACKED_WAREHOUSE), packed_qty + 10)
		self.assertEqual(get_bin_qty(PACKING_MATERIAL, SOURCE_WAREHOUSE), material_qty)
		self.assertEqual(get_packed_qty_in_warehouse(ps.name, PACKED_WAREHOUSE), 0)

		unpack.cancel()
		ps.reload()
		self.assertEqual(ps.status, "In Stock")

	def test_unpack_validations(self):
		ps = create_packing_slip(qty=10)

		unpack = make_unpack_packing_slip(ps.name)
		unpack.items[0].qty = 10
		self.assertRaises(frappe.ValidationError, unpack.insert)

		unpack = make_unpack_packing_slip(ps.name)
		unpack.items[0].qty = -5
		self.assertRaises(frappe.ValidationError, unpack.insert)

		unpack = make_unpack_packing_slip(ps.name)
		unpack.package_type = PALLET_TYPE
		self.assertRaises(frappe.ValidationError, unpack.insert)

		# Unpacked rows keep the packed row's orders, or they'd take packed qty off another order
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		unpack = make_unpack_packing_slip(ps.name)
		unpack.items[0].sales_order = so.name
		unpack.items[0].sales_order_item = so.items[0].name
		self.assertRaisesRegex(frappe.ValidationError, "Sales Order does not match with Unpack Against", unpack.insert)

	def test_transfer_and_issue_packing_slip(self):
		ps = create_packing_slip(qty=5)

		ste = make_stock_entry_from_packing_slip(ps.name, frappe.get_doc({
			"doctype": "Stock Entry",
			"company": COMPANY,
			"purpose": "Material Transfer",
			"stock_entry_type": "Material Transfer",
			"to_warehouse": OTHER_WAREHOUSE,
		}))
		self.assertEqual(ste.items[0].packing_slip, ps.name)
		self.assertEqual(ste.items[0].s_warehouse, PACKED_WAREHOUSE)
		self.assertEqual(ste.items[0].t_warehouse, OTHER_WAREHOUSE)
		ste.insert()
		ste.submit()

		# The package moves with its contents
		ps.reload()
		self.assertEqual(ps.status, "In Stock")
		self.assertEqual(ps.warehouse, OTHER_WAREHOUSE)
		self.assertEqual(get_packed_qty_in_warehouse(ps.name, OTHER_WAREHOUSE), 5)

		issue = make_stock_entry_from_packing_slip(ps.name, frappe.get_doc({
			"doctype": "Stock Entry",
			"company": COMPANY,
			"purpose": "Material Issue",
			"stock_entry_type": "Material Issue",
		}))
		self.assertEqual(issue.items[0].s_warehouse, OTHER_WAREHOUSE)
		issue.insert()
		issue.submit()

		ps.reload()
		self.assertEqual(ps.status, "Unpacked")
		self.assertFalse(ps.warehouse)

		issue.cancel()
		ste.cancel()
		ps.reload()
		self.assertEqual(ps.warehouse, PACKED_WAREHOUSE)

	def test_packing_with_rejected_qty(self):
		source_qty = get_bin_qty(PACKED_ITEM, SOURCE_WAREHOUSE)
		rejected_qty = get_bin_qty(PACKED_ITEM, REJECTED_WAREHOUSE)

		ps = create_packing_slip(items=[{"item_code": PACKED_ITEM, "qty": 8, "rejected_qty": 2}], do_not_submit=True)
		self.assertEqual(ps.total_qty, 8)
		self.assertEqual(ps.total_rejected_qty, 2)

		ps.items[0].rejected_warehouse = None
		assert_raises_and_rollback(self, frappe.ValidationError, ps.submit)

		ps.reload()
		ps.items[0].rejected_warehouse = REJECTED_WAREHOUSE
		ps.save()
		ps.submit()

		self.assertEqual(get_bin_qty(PACKED_ITEM, SOURCE_WAREHOUSE), source_qty - 10)
		self.assertEqual(get_bin_qty(PACKED_ITEM, REJECTED_WAREHOUSE), rejected_qty + 2)
		self.assertEqual(get_packed_qty_in_warehouse(ps.name, PACKED_WAREHOUSE), 8)

	def test_packing_for_subcontracting(self):
		po = create_purchase_order(item_code="_Test FG Item", qty=2, is_subcontracted=1,
			supplier_warehouse=OTHER_WAREHOUSE)
		for d in po.supplied_items:
			make_stock_entry(item_code=d.rm_item_code, target=SOURCE_WAREHOUSE, qty=d.required_qty, basic_rate=100)

		ps = make_packing_slip_from_purchase_order(po.name)
		self.assertEqual(ps.purchase_order, po.name)
		self.assertEqual(ps.supplier, po.supplier)
		self.assertEqual(
			[(d.item_code, d.qty, d.subcontracted_item, d.purchase_order_item) for d in ps.items],
			[(d.rm_item_code, d.required_qty, d.main_item_code, d.name) for d in po.supplied_items],
		)
		ps.package_type = PACKAGE_TYPE
		ps.target_warehouse = PACKED_WAREHOUSE
		ps.insert()
		ps.submit()
		self.assertEqual(ps.title, f"{PACKAGE_TYPE} for {po.supplier_name}")

		po.reload()
		self.assertEqual([d.packed_qty for d in po.supplied_items], [d.required_qty for d in po.supplied_items])
		self.assertEqual([d.qty for d in make_packing_slip_from_purchase_order(po.name).items], [0, 0])

		# Sending the raw materials to the subcontractor delivers the package
		ste = frappe.get_doc(make_rm_stock_entry(po.name))
		self.assertEqual([d.packing_slip for d in ste.items], [ps.name, ps.name])
		self.assertEqual({d.s_warehouse for d in ste.items}, {PACKED_WAREHOUSE})
		ste.insert()
		ste.submit()

		ps.reload()
		self.assertEqual(ps.status, "Delivered")
		self.assertFalse(ps.warehouse)

		ste.cancel()
		ps.reload()
		self.assertEqual(ps.status, "In Stock")

		ps.cancel()
		po.reload()
		self.assertEqual([d.packed_qty for d in po.supplied_items], [0, 0])

	def test_subcontracting_validations(self):
		po = create_purchase_order(item_code="_Test FG Item", qty=2, is_subcontracted=1,
			supplier_warehouse=OTHER_WAREHOUSE)
		ps = make_packing_slip_from_purchase_order(po.name)
		ps.package_type = PACKAGE_TYPE
		ps.target_warehouse = PACKED_WAREHOUSE

		ps.supplier = "_Test Supplier 1"
		self.assertRaises(frappe.ValidationError, ps.insert)
		ps.supplier = po.supplier

		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		ps.items[0].sales_order = so.name
		self.assertRaises(frappe.ValidationError, ps.insert)
		ps.items[0].sales_order = None

		po.update_status("On Hold")
		self.assertRaises(frappe.ValidationError, ps.insert)
		po.update_status("Submitted")

		ps.purchase_order = create_purchase_order(do_not_submit=True).name
		self.assertRaises(frappe.ValidationError, ps.insert)

		ps.purchase_order = create_purchase_order().name
		self.assertRaises(frappe.ValidationError, ps.insert)

		# Without a Purchase Order the subcontracting details are cleared
		ps.purchase_order = None
		ps.insert()
		self.assertFalse(ps.supplier)
		self.assertFalse(ps.items[0].subcontracted_item)
		self.assertFalse(ps.items[0].purchase_order_item)

	def test_reassign_sales_order(self):
		ps = create_packing_slip(qty=4)
		self.assertEqual(ps.can_reassign, 1)
		self.assertFalse(ps.customer)

		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		reassign_sales_order([ps.name], so.name)

		ps.reload()
		self.assertEqual(ps.customer, so.customer)
		self.assertEqual(ps.is_reassigned, 1)
		self.assertEqual(ps.items[0].sales_order, so.name)
		self.assertEqual(ps.items[0].sales_order_item, so.items[0].name)
		so.reload()
		self.assertEqual(so.items[0].packed_qty, 4)

		# The same Sales Order again
		self.assertRaises(frappe.ValidationError, reassign_sales_order, [ps.name], so.name)

		# Unassign
		reassign_sales_order([ps.name])
		ps.reload()
		self.assertFalse(ps.customer)
		self.assertEqual(ps.is_reassigned, 0)
		self.assertFalse(ps.items[0].sales_order)
		so.reload()
		self.assertEqual(so.items[0].packed_qty, 0)

	def test_reassign_validations(self):
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		ps_for_order = create_packing_slip_from_sales_order(so, qty=2)
		self.assertRaises(frappe.ValidationError, reassign_sales_order, [ps_for_order.name])

		ps = create_packing_slip(qty=20)
		self.assertRaises(frappe.ValidationError, reassign_sales_order, [ps.name], so.name)

		other_item_so = make_sales_order(item_code="_Test Item", qty=50, warehouse=SOURCE_WAREHOUSE)
		self.assertRaises(frappe.ValidationError, reassign_sales_order, [ps.name], other_item_so.name)

	def test_sales_orders_for_reassignment(self):
		ps = create_packing_slip(qty=4)
		large_order = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		small_order = make_sales_order(item_code=PACKED_ITEM, qty=2, warehouse=SOURCE_WAREHOUSE)
		make_sales_order(item_code="_Test Item", qty=10, warehouse=SOURCE_WAREHOUSE)
		closed_order = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		closed_order.update_status("Closed")

		def get_orders(**filters):
			# Earlier tests' orders are still there
			orders = _get_sales_orders_for_reassignment(filters={"packing_slip": ps.name, **filters})
			return [d.name for d in orders if d.name in (large_order.name, small_order.name, closed_order.name)]

		# Open orders for the same item and UOM
		self.assertEqual(get_orders(), [large_order.name, small_order.name])
		# Only orders with enough left to pack the slip
		self.assertEqual(get_orders(hide_invalid_qty=1), [large_order.name])

		# Orders already packed count what's packed
		create_packing_slip_from_sales_order(large_order, qty=7)
		self.assertEqual(get_orders(hide_invalid_qty=1), [])

		# A packing slip made for an order can't be reassigned
		ps_for_order = create_packing_slip_from_sales_order(small_order, qty=2)
		self.assertEqual(_get_sales_orders_for_reassignment(filters={"packing_slip": ps_for_order.name}), [])
		self.assertRaises(frappe.ValidationError, _get_sales_orders_for_reassignment, filters={})

	def test_packing_slips_for_reassignment(self):
		small_ps = create_packing_slip(qty=2)
		large_ps = create_packing_slip(qty=5)
		customer_ps = create_packing_slip(qty=2, customer="_Test Customer")
		other_item_ps = create_packing_slip(items=[{"item_code": PACKING_MATERIAL, "qty": 2}])

		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		reassigned_ps = create_packing_slip(qty=1)
		reassign_sales_order([reassigned_ps.name], so.name)

		# The Sales Order rows the user selected: 10 ordered, 6 already packed leaves 4
		selected_items = [{
			"item_code": PACKED_ITEM, "uom": "Nos", "qty": 10, "delivered_qty": 0, "packed_qty": 6, "work_order_qty": 0,
		}]

		def get_slips(**filters):
			# Earlier tests' packing slips are still there
			slips = _get_packing_slips_for_reassignment(filters={"selected_items": selected_items, **filters})
			return [d.name for d in slips if d.name in (small_ps.name, large_ps.name, customer_ps.name, reassigned_ps.name)]

		self.assertEqual(get_slips(), [small_ps.name, large_ps.name, customer_ps.name])
		self.assertNotIn(other_item_ps.name, [d.name for d in _get_packing_slips_for_reassignment(
			filters={"selected_items": selected_items})])
		self.assertEqual(get_slips(hide_invalid_qty=1), [small_ps.name, customer_ps.name])
		self.assertEqual(get_slips(no_customer=1), [small_ps.name, large_ps.name])
		self.assertEqual(get_slips(show_reassigned=1), [small_ps.name, large_ps.name, customer_ps.name, reassigned_ps.name])
		self.assertEqual(_get_packing_slips_for_reassignment(filters={}), [])

	def test_other_customers_packages_for_reassignment(self):
		internal_customer = get_internal_customer()
		unreserved_ps = create_packing_slip(qty=1)
		internal_ps = create_packing_slip(qty=1, customer=internal_customer)
		own_ps = create_packing_slip(qty=1, customer="_Test Customer")
		other_ps = create_packing_slip(qty=1, customer="_Test Customer 1")

		selected_items = [{
			"item_code": PACKED_ITEM, "uom": "Nos", "qty": 10, "delivered_qty": 0, "packed_qty": 0, "work_order_qty": 0,
		}]

		def get_slips(**filters):
			slips = _get_packing_slips_for_reassignment(filters={"selected_items": selected_items, **filters})
			return [d.name for d in slips if d.name in (unreserved_ps.name, internal_ps.name, own_ps.name, other_ps.name)]

		# Another customer's package only when asked for
		self.assertEqual(get_slips(for_customer="_Test Customer"), [unreserved_ps.name, internal_ps.name, own_ps.name])
		self.assertEqual(get_slips(for_customer="_Test Customer", show_other_customers=1),
			[unreserved_ps.name, internal_ps.name, own_ps.name, other_ps.name])

		# Orders for the package
		order = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		other_order = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE, customer="_Test Customer 1")

		def get_orders(packing_slip, **filters):
			orders = _get_sales_orders_for_reassignment(filters={"packing_slip": packing_slip.name, **filters})
			return [d.name for d in orders if d.name in (order.name, other_order.name)]

		self.assertEqual(get_orders(internal_ps), [order.name, other_order.name])
		self.assertEqual(get_orders(own_ps), [order.name])
		self.assertEqual(get_orders(own_ps, show_other_customers=1), [order.name, other_order.name])

		# Reassigning another customer's package stays allowed
		reassign_sales_order([other_ps.name], order.name)
		self.assertEqual(frappe.db.get_value("Packing Slip", other_ps.name, "customer"), "_Test Customer")

	def test_reassign_closed_order_packages(self):
		closed_order = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		ps = create_packing_slip_from_sales_order(closed_order, qty=4)
		self.assertEqual(ps.can_reassign, 0)

		# Closing the order releases its packages
		closed_order.reload()
		closed_order.update_status("Closed")
		self.assertEqual(frappe.db.get_value("Packing Slip", ps.name, "can_reassign"), 1)

		# Reopening ties them to the order again
		closed_order.reload()
		closed_order.update_status("Draft")
		self.assertEqual(frappe.db.get_value("Packing Slip", ps.name, "can_reassign"), 0)
		self.assertRaises(frappe.ValidationError, reassign_sales_order, [ps.name])

		closed_order.reload()
		closed_order.update_status("Closed")
		new_order = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		reassign_sales_order([ps.name], new_order.name)

		ps.reload()
		self.assertEqual(ps.items[0].sales_order, new_order.name)
		self.assertEqual(ps.is_reassigned, 1)
		self.assertEqual(frappe.db.get_value("Sales Order Item", closed_order.items[0].name, "packed_qty"), 0)
		self.assertEqual(frappe.db.get_value("Sales Order Item", new_order.items[0].name, "packed_qty"), 4)

		# Reopening the old order doesn't take it back
		closed_order.reload()
		closed_order.update_status("Draft")
		self.assertEqual(frappe.db.get_value("Packing Slip", ps.name, "can_reassign"), 1)

	def test_reassign_delivered_order_packages(self):
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		delivered_ps = create_packing_slip_from_sales_order(so, qty=9)
		leftover_ps = create_packing_slip_from_sales_order(so, qty=1)
		self.assertEqual(leftover_ps.can_reassign, 0)

		# Delivered within the under-delivery allowance: the leftover package is released
		with change_settings("Stock Settings", {"under_delivery_allowance": 20}):
			dn = make_delivery_note(delivered_ps.name)
			dn.insert()
			dn.submit()
			self.assertEqual(frappe.db.get_value("Sales Order", so.name, "delivery_status"), "Delivered")
			self.assertEqual(frappe.db.get_value("Packing Slip", leftover_ps.name, "can_reassign"), 1)

			# Cancelling the delivery ties it to the order again
			dn.cancel()
			self.assertEqual(frappe.db.get_value("Sales Order", so.name, "delivery_status"), "To Deliver")
			self.assertEqual(frappe.db.get_value("Packing Slip", leftover_ps.name, "can_reassign"), 0)

	def test_packed_qty_for_customers(self):
		from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse

		if not frappe.db.exists("Warehouse Type", "_Test Rejected"):
			frappe.get_doc({"doctype": "Warehouse Type", "name": "_Test Rejected", "stock_type": "Rejected"}).insert()
		rejected_warehouse = create_warehouse("_Test Packing Slip Rejected Warehouse", {"warehouse_type": "_Test Rejected"})

		packed_qty = get_bin_packed_qty_for_customers(PACKED_WAREHOUSE)
		projected_qty = get_bin_projected_qty(PACKED_WAREHOUSE)

		# Unreserved and internal customers' packages
		create_packing_slip(qty=1)
		create_packing_slip(qty=2, customer=get_internal_customer())
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty)
		self.assertEqual(get_bin_projected_qty(PACKED_WAREHOUSE), projected_qty + 3)

		# Customer without an order
		ps = create_packing_slip(qty=4, customer="_Test Customer")
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty + 4)
		self.assertEqual(get_bin_projected_qty(PACKED_WAREHOUSE), projected_qty + 3)

		# Moves with the package, also into a rejected warehouse
		other_packed_qty = get_bin_packed_qty_for_customers(rejected_warehouse)
		ste = make_stock_entry_from_packing_slip(ps.name, frappe.get_doc({
			"doctype": "Stock Entry",
			"company": COMPANY,
			"purpose": "Material Transfer",
			"stock_entry_type": "Material Transfer",
			"to_warehouse": rejected_warehouse,
		}))
		ste.insert()
		ste.submit()
		self.assertEqual(frappe.db.get_value("Packing Slip", ps.name, "status"), "Rejected")
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty)
		self.assertEqual(get_bin_packed_qty_for_customers(rejected_warehouse), other_packed_qty + 4)

		ste.cancel()
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty + 4)
		self.assertEqual(get_bin_packed_qty_for_customers(rejected_warehouse), other_packed_qty)

		# Reassigned to an open order: reserved instead
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		reassign_sales_order([ps.name], so.name)
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty)

		# Unassigned
		reassign_sales_order([ps.name])
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty + 4)

		# Unpacked contents are loose stock
		unpack = make_unpack_packing_slip(ps.name)
		unpack.insert()
		unpack.submit()
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty)

		unpack.cancel()
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty + 4)

		frappe.get_doc("Packing Slip", ps.name).cancel()
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty)

	def test_packed_qty_for_customers_of_closed_and_delivered_orders(self):
		packed_qty = get_bin_packed_qty_for_customers(PACKED_WAREHOUSE)

		so = make_sales_order(item_code=PACKED_ITEM, qty=4, warehouse=SOURCE_WAREHOUSE)
		create_packing_slip_from_sales_order(so)
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty)
		projected_qty = get_bin_projected_qty(SOURCE_WAREHOUSE) + get_bin_projected_qty(PACKED_WAREHOUSE)

		# Closed order
		so.reload()
		so.update_status("Closed")
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty + 4)
		self.assertEqual(get_bin_projected_qty(SOURCE_WAREHOUSE) + get_bin_projected_qty(PACKED_WAREHOUSE), projected_qty)

		so.reload()
		so.update_status("Draft")
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty)

		# Delivered within the under-delivery allowance
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		delivered_ps = create_packing_slip_from_sales_order(so, qty=9)
		create_packing_slip_from_sales_order(so, qty=1)

		with change_settings("Stock Settings", {"under_delivery_allowance": 20}):
			dn = make_delivery_note(delivered_ps.name)
			dn.insert()
			dn.submit()
			self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty + 1)

			dn.cancel()
			self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty)

	def test_packed_qty_for_customers_on_internal_customer_change(self):
		from erpnext.selling.doctype.customer.test_customer import make_customer

		customer = make_customer()
		packed_qty = get_bin_packed_qty_for_customers(PACKED_WAREHOUSE)
		create_packing_slip(qty=4, customer=customer.name)
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty + 4)

		customer.is_internal_customer = 1
		customer.save()
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty)

		customer.is_internal_customer = 0
		customer.save()
		self.assertEqual(get_bin_packed_qty_for_customers(PACKED_WAREHOUSE), packed_qty + 4)

	def test_pallet_packing_from_sales_order(self):
		so = make_sales_order(item_code=PACKED_ITEM, qty=10, warehouse=SOURCE_WAREHOUSE)
		cartons = [create_packing_slip_from_sales_order(so, qty=2) for i in range(3)]

		def make_pallet_for_order(carton_type=PACKAGE_TYPE, **args):
			return make_pallet_packing_slip(sales_order_items=[so.items[0].name], carton_type=carton_type,
				pallet_type=PALLET_TYPE, **args)

		# The oldest cartons, as many as fit on a pallet
		pallet = make_pallet_for_order(carton_per_pallet=2)
		self.assertEqual(pallet.package_type, PALLET_TYPE)
		self.assertEqual([d.source_packing_slip for d in pallet.packing_slips], [cartons[0].name, cartons[1].name])
		self.assertEqual(sum(d.qty for d in pallet.items), 4)
		pallet.insert()
		pallet.submit()

		# Cartons already on a pallet, and the pallet itself, aren't packed again
		pallet = make_pallet_for_order(carton_per_pallet=2)
		self.assertEqual([d.source_packing_slip for d in pallet.packing_slips], [cartons[2].name])

		# Nothing for another carton type
		self.assertEqual(make_pallet_for_order(carton_type=PALLET_TYPE).get("packing_slips"), [])
		self.assertRaises(frappe.ValidationError, make_pallet_packing_slip, carton_type=PACKAGE_TYPE)


def make_test_packing_items():
	make_item(PACKED_ITEM, {
		"is_stock_item": 1,
		"stock_uom": "Nos",
		"net_weight_per_unit": 2,
		"tare_weight_per_unit": 0.1,
		"weight_uom": "Kg",
	})
	make_item(EXPENSIVE_ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})
	make_item(PACKING_MATERIAL, {
		"is_stock_item": 1,
		"is_packaging_material": 1,
		"stock_uom": "Nos",
		"tare_weight_per_unit": 0.5,
		"weight_uom": "Kg",
	})

	make_package_type(PACKAGE_TYPE, material_qty=1)
	make_package_type(PALLET_TYPE, material_qty=10)


def get_internal_customer():
	from erpnext.selling.doctype.customer.test_customer import make_customer

	customer = frappe.db.get_value("Customer", {"represents_company": "_Test Company 1"})
	if not customer:
		customer = make_customer(is_internal_customer=1, represents_company="_Test Company 1",
			companies=[{"company": COMPANY}]).name

	frappe.db.set_value("Customer", customer, "is_internal_customer", 1)
	return customer


def make_package_type(name, material_qty):
	if frappe.db.exists("Package Type", name):
		return frappe.get_doc("Package Type", name)

	return frappe.get_doc({
		"doctype": "Package Type",
		"package_type_name": name,
		"package_uom": "Nos",
		"weight_uom": "Kg",
		"packaging_items": [{
			"item_code": PACKING_MATERIAL,
			"qty": material_qty,
			"uom": "Nos",
			"source_warehouse": SOURCE_WAREHOUSE,
		}],
	}).insert()


def create_packing_slip(qty=1, items=None, **args):
	args = frappe._dict(args)
	ps = frappe.new_doc("Packing Slip")
	ps.company = args.company or COMPANY
	ps.package_type = args.package_type or PACKAGE_TYPE
	ps.target_warehouse = args.target_warehouse or PACKED_WAREHOUSE
	if args.customer:
		ps.customer = args.customer

	for d in items or [{"item_code": PACKED_ITEM, "qty": qty}]:
		row = ps.append("items", d)
		row.source_warehouse = row.source_warehouse or SOURCE_WAREHOUSE

	if args.do_not_save:
		ps.run_method("set_missing_values")
		return ps

	ps.insert()
	if not args.do_not_submit:
		ps.submit()

	return ps


def create_packing_slip_from_sales_order(so, qty=None):
	ps = make_packing_slip_from_sales_order(so.name, warehouse=PACKED_WAREHOUSE)
	ps.package_type = PACKAGE_TYPE
	if qty is not None:
		ps.items[0].qty = qty

	ps.insert()
	ps.submit()
	return ps


def make_pallet(packing_slips):
	pallet = make_target_packing_slip(packing_slips)
	pallet.package_type = PALLET_TYPE
	pallet.run_method("set_missing_values")
	return pallet


def get_bin_qty(item_code, warehouse):
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty"))


def get_bin_packed_qty_for_customers(warehouse):
	return flt(frappe.db.get_value("Bin", {"item_code": PACKED_ITEM, "warehouse": warehouse}, "packed_qty_for_customers"))


def get_bin_projected_qty(warehouse):
	return flt(frappe.db.get_value("Bin", {"item_code": PACKED_ITEM, "warehouse": warehouse}, "projected_qty"))


def get_packed_qty_in_warehouse(packing_slip, warehouse):
	return flt(frappe.db.sql("""
		select sum(actual_qty) from `tabStock Ledger Entry`
		where packing_slip = %s and warehouse = %s and is_cancelled = 0
	""", (packing_slip, warehouse))[0][0])
