# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.utils import make_test_records
from frappe.utils import cstr, flt

from erpnext.manufacturing.doctype.bom.bom import (
	get_bom_additional_costs,
	get_bom_diff,
	get_bom_items,
	get_bom_items_as_dict,
	get_children,
	get_operating_cost_per_unit,
)
from erpnext.manufacturing.doctype.bom_update_tool.bom_update_tool import update_cost
from erpnext.manufacturing.doctype.workstation.test_workstation import make_workstation
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation import create_stock_reconciliation
from erpnext.tests.utils import get_user_without_roles

test_records = frappe.get_test_records("BOM")
# BOM links to Project, whose own links lead back to Work Order, whose test records need these BOMs
test_ignore = ["Project"]


FG_ITEM = "_Test BOM Finished Item"
SUB_ITEM = "_Test BOM Sub Assembly"
SUB_SUB_ITEM = "_Test BOM Sub Sub Assembly"
RM_ITEM = "_Test BOM Raw Material"
RM_ITEM_2 = "_Test BOM Raw Material 2"
RM_ITEM_3 = "_Test BOM Raw Material 3"
PACKING_MATERIAL = "_Test BOM Packing Material"
CUSTOMER_PROVIDED_ITEM = "_Test BOM Customer Provided Item"
CARTON_TYPE = "_Test BOM Carton"
WORKSTATION = "_Test BOM Workstation"
OPERATION = "_Test BOM Operation"
OPERATION_2 = "_Test BOM Operation 2"
COMPANY = "_Test Company"


class TestBOM(IntegrationTestCase):
	def setUp(self):
		if not frappe.get_value("Item", "_Test Item"):
			make_test_records("Item")

	def test_get_items(self):
		items_dict = get_bom_items_as_dict(bom=get_default_bom(),
			company="_Test Company", qty=1, fetch_exploded=0)
		self.assertTrue(test_records[2]["items"][0]["item_code"] in items_dict)
		self.assertTrue(test_records[2]["items"][1]["item_code"] in items_dict)
		self.assertEqual(len(items_dict.values()), 2)

	def test_get_items_exploded(self):
		items_dict = get_bom_items_as_dict(bom=get_default_bom(),
			company="_Test Company", qty=1, fetch_exploded=1)
		self.assertTrue(test_records[2]["items"][0]["item_code"] in items_dict)
		self.assertFalse(test_records[2]["items"][1]["item_code"] in items_dict)
		self.assertTrue(test_records[0]["items"][0]["item_code"] in items_dict)
		self.assertTrue(test_records[0]["items"][1]["item_code"] in items_dict)
		self.assertEqual(len(items_dict.values()), 3)

	def test_get_items_list(self):
		self.assertEqual(len(get_bom_items(bom=get_default_bom(), company="_Test Company")), 3)

	def test_default_bom(self):
		def _get_default_bom_in_item():
			return cstr(frappe.db.get_value("Item", "_Test FG Item 2", "default_bom"))

		bom = frappe.get_doc("BOM", {"item": "_Test FG Item 2", "is_default": 1})
		self.assertEqual(_get_default_bom_in_item(), bom.name)

		bom.is_active = 0
		bom.save()
		self.assertEqual(_get_default_bom_in_item(), "")

		bom.is_active = 1
		bom.is_default = 1
		bom.save()

		self.assertEqual(_get_default_bom_in_item(), bom.name)

	def test_update_bom_cost_in_all_boms(self):
		# get current rate for '_Test Item 2'
		rm_rate = frappe.db.sql("""select rate from `tabBOM Item`
			where parent='BOM-_Test Item Home Desktop Manufactured-001'
			and item_code='_Test Item 2' and docstatus=1 and parenttype='BOM'""")
		rm_rate = rm_rate[0][0] if rm_rate else 0

		# Reset item valuation rate
		reset_item_valuation_rate(item_code="_Test Item 2", qty=200, rate=rm_rate + 10)

		# update cost of all BOMs based on latest valuation rate
		update_cost()

		# check if new valuation rate updated in all BOMs
		for d in frappe.db.sql("""select rate from `tabBOM Item`
			where item_code='_Test Item 2' and docstatus=1 and parenttype='BOM'""", as_dict=1):
				self.assertEqual(d.rate, rm_rate + 10)

	def test_bom_cost(self):
		bom = frappe.copy_doc(test_records[2])
		bom.insert()

		# raw material rates come from valuation rates that other tests change, so the totals are checked against the rows
		raw_material_cost = sum(row.amount for row in bom.items)
		base_raw_material_cost = raw_material_cost * bom.conversion_rate

		# test amounts in selected currency
		self.assertEqual(bom.operating_cost, 100)
		self.assertAlmostEqual(bom.raw_material_cost, raw_material_cost)
		self.assertAlmostEqual(bom.total_cost, raw_material_cost + 100)

		# test amounts in company currency
		self.assertEqual(bom.base_operating_cost, 6000)
		self.assertAlmostEqual(bom.base_raw_material_cost, base_raw_material_cost)
		self.assertAlmostEqual(bom.base_total_cost, base_raw_material_cost + 6000)

	def test_bom_cost_multi_uom_multi_currency_based_on_price_list(self):
		for item_code, rate in (("_Test Item", 3600), ("_Test Item Home Desktop Manufactured", 3000)):
			frappe.db.sql("delete from `tabItem Price` where price_list='_Test Price List' and item_code=%s",
				item_code)
			item_price = frappe.new_doc("Item Price")
			item_price.price_list = "_Test Price List"
			item_price.item_code = item_code
			item_price.price_list_rate = rate
			item_price.insert()

		bom = frappe.copy_doc(test_records[2])
		bom.set_rate_of_sub_assembly_item_based_on_bom = 0
		bom.rm_cost_as_per = "Price List"
		bom.buying_price_list = "_Test Price List"
		# The conversion factor comes from the item: 1 _Test UOM 1 = 10 _Test UOM
		bom.items[0].uom = "_Test UOM 1"
		bom.insert()

		bom.update_cost()

		# test amounts in selected currency
		self.assertEqual(bom.items[0].conversion_factor, 10)
		self.assertEqual(bom.items[0].rate, 600)
		self.assertEqual(bom.items[1].rate, 50)
		self.assertEqual(bom.operating_cost, 100)
		self.assertEqual(bom.raw_material_cost, 750)
		self.assertEqual(bom.total_cost, 850)

		# test amounts in selected currency
		self.assertEqual(bom.items[0].base_rate, 36000)
		self.assertEqual(bom.items[1].base_rate, 3000)
		self.assertEqual(bom.base_operating_cost, 6000)
		self.assertEqual(bom.base_raw_material_cost, 45000)
		self.assertEqual(bom.base_total_cost, 51000)

	def test_bom_cost_multi_uom_based_on_valuation_rate(self):
		bom = frappe.copy_doc(test_records[2])
		bom.set_rate_of_sub_assembly_item_based_on_bom = 0
		bom.rm_cost_as_per = "Valuation Rate"
		# The conversion factor comes from the item: 1 _Test UOM 1 = 10 _Test UOM
		bom.items[0].uom = "_Test UOM 1"
		bom.insert()

		reset_item_valuation_rate(item_code="_Test Item", qty=200, rate=200)

		bom.update_cost()

		# Valuation rate 200 per stock UOM, in the BOM's currency (1 USD = 60)
		self.assertEqual(bom.items[0].conversion_factor, 10)
		self.assertEqual(flt(bom.items[0].rate, 9), flt(200 * 10 / 60, 9))


class TestBOMActions(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for item_code, rate in ((RM_ITEM, 10), (RM_ITEM_2, 20), (RM_ITEM_3, 30), (SUB_ITEM, 0), (SUB_SUB_ITEM, 0)):
			make_item(item_code, {"is_stock_item": 1, "stock_uom": "Nos", "valuation_rate": rate})
		make_item(PACKING_MATERIAL, {"is_stock_item": 1, "stock_uom": "Nos", "valuation_rate": 2,
			"is_packaging_material": 1})
		make_item(CUSTOMER_PROVIDED_ITEM, {"is_stock_item": 1, "stock_uom": "Nos", "valuation_rate": 50,
			"is_customer_provided_item": 1})

		if not frappe.db.exists("Package Type", CARTON_TYPE):
			frappe.get_doc({
				"doctype": "Package Type",
				"package_type_name": CARTON_TYPE,
				"package_uom": "Nos",
				"packaging_items": [{"item_code": PACKING_MATERIAL, "qty": 2, "uom": "Nos"}],
			}).insert()
		make_item(FG_ITEM, {"is_stock_item": 1, "stock_uom": "Nos",
			"package_types": [{"carton_type": CARTON_TYPE, "qty_per_carton": 5}]})

		make_workstation(workstation_name=WORKSTATION)
		frappe.db.set_value("Workstation", WORKSTATION, "hour_rate", 120)
		for operation in (OPERATION, OPERATION_2):
			if not frappe.db.exists("Operation", operation):
				frappe.get_doc({"doctype": "Operation", "name": operation, "workstation": WORKSTATION}).insert()

	def setUp(self):
		frappe.db.savepoint("before_test_bom_actions")
		self.addCleanup(frappe.db.rollback, save_point="before_test_bom_actions")

	def test_bom_diff(self):
		bom1 = make_test_bom(FG_ITEM, [(RM_ITEM, 1), (RM_ITEM_2, 2)])
		bom2 = make_test_bom(FG_ITEM, [(RM_ITEM, 3), (RM_ITEM_3, 1)], quantity=2)

		diff = get_bom_diff(bom1.name, bom2.name)

		self.assertIn(("quantity", "1", "2"), [tuple(d) for d in diff.changed])

		changed_rows = {(table, identifier): changes for table, idx, identifier, changes in diff.row_changed}
		self.assertIn(["qty", "1", "3"], [list(d) for d in changed_rows["items", RM_ITEM]])
		self.assertIn(("exploded_items", RM_ITEM), changed_rows)

		self.assertEqual(
			sorted((table, row["item_code"]) for table, row in diff.added),
			[("exploded_items", RM_ITEM_3), ("items", RM_ITEM_3)],
		)
		self.assertEqual(
			sorted((table, row["item_code"]) for table, row in diff.removed),
			[("exploded_items", RM_ITEM_2), ("items", RM_ITEM_2)],
		)

		self.assertRaisesRegex(frappe.ValidationError, "should not be same", get_bom_diff, bom1.name, bom1.name)

	def test_package_type_items(self):
		bom = make_test_bom(FG_ITEM, [(RM_ITEM, 4)], quantity=20, submit=False,
			packing_slip_required=1, carton_type=CARTON_TYPE)
		self.assertEqual(bom.qty_per_carton, 5)
		self.assertEqual(bom.carton_qty, 4)

		bom.update_package_type_items(CARTON_TYPE)
		bom.save()

		packing_rows = [d for d in bom.items if d.for_packing_slip]
		self.assertEqual(len(packing_rows), 1)
		self.assertEqual(packing_rows[0].item_code, PACKING_MATERIAL)
		self.assertEqual(packing_rows[0].qty, 8)
		self.assertTrue(packing_rows[0].package_type_row)
		self.assertEqual(bom.packaging_material_cost, 16)
		self.assertEqual(bom.raw_material_cost, 40)
		self.assertEqual(bom.total_cost, 56)

		# packing material is issued by the Packing Slip, not the Work Order
		self.assertEqual([d.item_code for d in bom.exploded_items], [RM_ITEM])
		self.assertEqual(list(get_bom_items_as_dict(bom.name, COMPANY, fetch_exploded=0)), [RM_ITEM])

		# the existing row is updated for the new carton qty, not added again
		bom.quantity = 40
		bom.save()
		bom.update_package_type_items(CARTON_TYPE)
		packing_rows = [d for d in bom.items if d.for_packing_slip]
		self.assertEqual(len(packing_rows), 1)
		self.assertEqual(packing_rows[0].qty, 16)

		bom.update_package_type_items(None)
		self.assertEqual([d.item_code for d in bom.items], [RM_ITEM])

		bom.packing_slip_required = 0
		bom.save()
		self.assertFalse(bom.carton_type)
		self.assertEqual(bom.qty_per_carton, 0)
		self.assertEqual(bom.carton_qty, 0)

	def test_routing(self):
		routing = frappe.get_doc({
			"doctype": "Routing",
			"routing_name": "_Test BOM Routing " + frappe.generate_hash(length=6),
			"operations": [
				{"operation": OPERATION, "workstation": WORKSTATION, "time_in_mins": 30, "hour_rate": 60,
					"condition": "bom.quantity > 5 and item.stock_uom == 'Nos'"},
				{"operation": OPERATION_2, "workstation": WORKSTATION, "time_in_mins": 60, "batch_size": 4, "optional": 1},
			],
		}).insert()

		bom = make_test_bom(FG_ITEM, [(RM_ITEM, 1)], quantity=10, do_not_save=True, with_operations=1,
			routing=routing.name)
		bom.get_routing()
		self.assertEqual([d.operation for d in bom.operations], [OPERATION, OPERATION_2])
		self.assertEqual(bom.operations[0].hour_rate, 60)
		self.assertEqual(bom.operations[1].batch_size, 4)
		self.assertEqual([d.optional for d in bom.operations], [0, 1])

		bom.quantity = 1
		bom.get_routing()
		self.assertEqual([d.operation for d in bom.operations], [OPERATION_2])

		# workstation's hour rate when the routing has none
		bom.insert()
		self.assertEqual(bom.operations[0].hour_rate, 120)
		self.assertEqual(bom.operating_cost, 120)

		bom.routing = None
		bom.get_routing()
		self.assertEqual([d.operation for d in bom.operations], [OPERATION_2])

		bom.routing = routing.name
		routing.operations[0].condition = "undefined_name > 5"
		routing.save()
		self.assertRaisesRegex(frappe.ValidationError, "Error evaluating condition", bom.get_routing)

	def test_multi_level_additional_costs(self):
		expense_account = frappe.get_cached_value("Company", COMPANY, "default_expense_account")
		other_account = "_Test Account Cost for Goods Sold - _TC"

		# 1 FG needs 2 sub assemblies (4 per BOM of 2), each needing 3 sub sub assemblies
		sub_sub_bom = make_test_bom(SUB_SUB_ITEM, [(RM_ITEM, 1)],
			additional_costs=[{"description": "Dyeing", "expense_account": other_account, "rate": 10, "qty": 1}])
		sub_bom = make_test_bom(SUB_ITEM, [(SUB_SUB_ITEM, 3, sub_sub_bom.name)],
			additional_costs=[{"description": "Stitching", "expense_account": expense_account, "rate": 5, "qty": 1}])
		bom = make_test_bom(FG_ITEM, [(SUB_ITEM, 4, sub_bom.name)], quantity=2, with_operations=1,
			operations=[{"operation": OPERATION, "workstation": WORKSTATION, "time_in_mins": 60, "hour_rate": 60}],
			additional_costs=[{"description": "Packing", "expense_account": expense_account, "rate": 10, "qty": 2}])

		def get_costs(use_multi_level_bom):
			return {d.description: d.rate for d in get_bom_additional_costs(bom.name, use_multi_level_bom)}

		self.assertEqual(get_costs(0), {"Packing": 10})
		self.assertEqual(get_costs(1), {"Dyeing": 60, "Stitching": 10, "Packing": 10})

		self.assertEqual(get_operating_cost_per_unit(bom.name, default_expense_account=expense_account), {
			expense_account: 30 + 10,
		})
		self.assertEqual(get_operating_cost_per_unit(bom.name, default_expense_account=expense_account,
			use_multi_level_bom=1), {
			expense_account: 30 + 10 + 10,
			other_account: 60,
		})

		# from a Work Order: actual cost per completed qty, else planned cost per qty
		work_order = frappe._dict({
			"qty": 4,
			"operations": [
				frappe._dict({"completed_qty": 2, "actual_operating_cost": 50, "planned_operating_cost": 80}),
				frappe._dict({"completed_qty": 0, "actual_operating_cost": 0, "planned_operating_cost": 80}),
			],
			"additional_costs": [frappe._dict({"expense_account": other_account, "rate": 7})],
		})
		self.assertEqual(get_operating_cost_per_unit(bom.name, work_order, expense_account), {
			expense_account: 25 + 20,
			other_account: 7,
		})

	def test_validations(self):
		self.assertRaisesRegex(frappe.ValidationError, "Quantity should be greater than 0",
			make_test_bom, FG_ITEM, [(RM_ITEM, 1)], quantity=0)
		self.assertRaisesRegex(frappe.ValidationError, "Raw Materials cannot be blank",
			make_test_bom, FG_ITEM, [])
		self.assertRaisesRegex(frappe.ValidationError, "Quantity required for Item",
			make_test_bom, FG_ITEM, [(RM_ITEM, -1)])
		self.assertRaisesRegex(frappe.ValidationError, "cannot be same as main Item",
			make_test_bom, FG_ITEM, [(FG_ITEM, 1)])

		self.assertRaisesRegex(frappe.ValidationError, "Operations cannot be left blank",
			make_test_bom, FG_ITEM, [(RM_ITEM, 1)], with_operations=1)
		bom = make_test_bom(FG_ITEM, [(RM_ITEM, 1)], do_not_save=True, with_operations=1,
			operations=[{"operation": OPERATION, "workstation": WORKSTATION, "time_in_mins": 60}])
		bom.items[0].operation = OPERATION_2
		self.assertRaisesRegex(frappe.ValidationError, "not in BOM Operations", bom.insert)

		# without operations, rows lose theirs
		bom = make_test_bom(FG_ITEM, [(RM_ITEM, 1)], do_not_save=True,
			operations=[{"operation": OPERATION, "workstation": WORKSTATION, "time_in_mins": 60}])
		bom.items[0].operation = OPERATION
		bom.insert()
		self.assertFalse(bom.operations)
		self.assertFalse(bom.items[0].operation)

		sub_bom = make_test_bom(SUB_ITEM, [(RM_ITEM, 1)])
		self.assertRaisesRegex(frappe.ValidationError, "does not belong to Item",
			make_test_bom, FG_ITEM, [(RM_ITEM_2, 1, sub_bom.name)])

		# a sub assembly BOM from another currency
		usd_bom = make_test_bom(SUB_ITEM, [(RM_ITEM, 1)], currency="USD", conversion_rate=60)
		self.assertRaisesRegex(frappe.ValidationError, "Currency of the BOM",
			make_test_bom, FG_ITEM, [(SUB_ITEM, 1, usd_bom.name)])

		price_list = make_price_list("_Test BOM Price List EUR", "EUR")
		self.assertRaisesRegex(frappe.ValidationError, "Currency of the price list",
			make_test_bom, FG_ITEM, [(RM_ITEM, 1)], rm_cost_as_per="Price List", buying_price_list=price_list)

		frappe.db.set_value("BOM", sub_bom.name, "is_active", 0)
		self.assertRaisesRegex(frappe.ValidationError, "must be active",
			make_test_bom, FG_ITEM, [(SUB_ITEM, 1, sub_bom.name)])

	def test_recursion(self):
		bom = make_test_bom(FG_ITEM, [(RM_ITEM, 1)], submit=False)
		make_test_bom(SUB_ITEM, [(FG_ITEM, 1, bom.name)], submit=False)
		sub_bom = frappe.db.get_value("BOM", {"item": SUB_ITEM, "docstatus": 0}, "name", order_by="creation desc")

		bom.append("items", {"item_code": SUB_ITEM, "qty": 1, "bom_no": sub_bom})
		self.assertRaisesRegex(frappe.ValidationError, "BOM recursion", bom.save)

	def test_cancel_or_deactivate_linked_bom(self):
		sub_bom = make_test_bom(SUB_ITEM, [(RM_ITEM, 1)])
		bom = make_test_bom(FG_ITEM, [(SUB_ITEM, 1, sub_bom.name)])

		def assert_linked_error(method):
			frappe.db.savepoint("before_linked_bom_error")
			self.assertRaisesRegex(frappe.ValidationError, "linked with other BOMs", method)
			frappe.db.rollback(save_point="before_linked_bom_error")
			sub_bom.reload()

		assert_linked_error(sub_bom.cancel)
		sub_bom.is_active = 0
		assert_linked_error(sub_bom.save)

		# once the parent is inactive, the sub assembly BOM can be deactivated and stops being the default
		bom.reload()
		bom.is_active = 0
		bom.save()
		sub_bom.is_active = 0
		sub_bom.save()
		self.assertFalse(sub_bom.is_default)
		self.assertFalse(frappe.db.get_value("Item", SUB_ITEM, "default_bom"))

		bom.cancel()
		sub_bom.reload()
		sub_bom.is_active = 1
		sub_bom.save()
		sub_bom.cancel()
		self.assertFalse(frappe.db.get_value("BOM", sub_bom.name, "is_active"))
		self.assertFalse(frappe.db.get_value("BOM", sub_bom.name, "is_default"))

	def test_raw_material_rates(self):
		frappe.db.set_value("Item", RM_ITEM_2, "last_purchase_rate", 25)

		bom = make_test_bom(FG_ITEM, [(RM_ITEM, 1, None, 7), (RM_ITEM_2, 2), (RM_ITEM_3, 1), (CUSTOMER_PROVIDED_ITEM, 1)],
			rm_cost_as_per="Last Purchase Rate")
		rates = {d.item_code: d.rate for d in bom.items}
		self.assertEqual(rates[RM_ITEM_2], 25)
		self.assertEqual(rates[CUSTOMER_PROVIDED_ITEM], 0)
		# no last purchase rate: the rate given is kept, else none
		self.assertEqual(rates[RM_ITEM], 7)
		self.assertEqual(rates[RM_ITEM_3], 0)

		# sub assemblies at their BOM's unit cost, or at their own rate
		sub_bom = make_test_bom(SUB_ITEM, [(RM_ITEM, 2), (RM_ITEM_2, 1)], quantity=2)
		self.assertEqual(sub_bom.unit_cost, 20)
		bom = make_test_bom(FG_ITEM, [(SUB_ITEM, 3, sub_bom.name)])
		self.assertEqual(bom.items[0].rate, 20)
		self.assertEqual(bom.raw_material_cost, 60)

		bom = make_test_bom(FG_ITEM, [(SUB_ITEM, 3, sub_bom.name, 4)], set_rate_of_sub_assembly_item_based_on_bom=0)
		self.assertEqual(bom.items[0].rate, 4)

		price_list = make_price_list("_Test BOM Price List INR", "INR")
		for item_code in (RM_ITEM, CUSTOMER_PROVIDED_ITEM):
			frappe.get_doc({"doctype": "Item Price", "price_list": price_list, "item_code": item_code,
				"price_list_rate": 15}).insert()
		bom = make_test_bom(FG_ITEM, [(RM_ITEM, 1), (RM_ITEM_3, 1, None, 3), (CUSTOMER_PROVIDED_ITEM, 1)],
			rm_cost_as_per="Price List", buying_price_list=price_list)
		rates = {d.item_code: d.rate for d in bom.items}
		self.assertEqual(rates[RM_ITEM], 15)
		self.assertEqual(rates[RM_ITEM_3], 3)
		self.assertEqual(rates[CUSTOMER_PROVIDED_ITEM], 0)

	def test_bom_material_detail(self):
		uom_item = make_item("_Test BOM Raw Material Box", {"is_stock_item": 1, "stock_uom": "_Test UOM",
			"valuation_rate": 3, "manufacture_uom": "_Test UOM 1",
			"uom_conversion_graph": [{"from_uom": "_Test UOM 1", "from_qty": 1, "to_uom": "_Test UOM", "to_qty": 10}]})
		bom = make_test_bom(FG_ITEM, [(RM_ITEM, 1)], do_not_save=True)

		details = bom.get_bom_material_detail(frappe.as_json({"item_code": uom_item.name, "qty": 2}))
		self.assertEqual(details["uom"], "_Test UOM 1")
		self.assertEqual(details["conversion_factor"], 10)
		self.assertEqual(details["stock_qty"], 20)
		self.assertEqual(details["rate"], 30)

		# do not explode drops the item's default BOM
		sub_bom = make_test_bom(SUB_ITEM, [(RM_ITEM, 1)])
		details = bom.get_bom_material_detail({"item_code": SUB_ITEM, "qty": 1})
		self.assertEqual(details["bom_no"], sub_bom.name)
		details = bom.get_bom_material_detail({"item_code": SUB_ITEM, "qty": 1, "do_not_explode": 1})
		self.assertFalse(details["bom_no"])

	def test_get_children(self):
		sub_bom = make_test_bom(SUB_ITEM, [(RM_ITEM, 2)])
		bom = make_test_bom(FG_ITEM, [(SUB_ITEM, 3, sub_bom.name), (RM_ITEM_2, 1)], quantity=2)

		self.assertEqual(get_children("BOM"), [])

		root = get_children("BOM", bom.name, is_root=True)
		self.assertEqual([(d.item_code, d.value, d.qty, d.expandable) for d in root], [(FG_ITEM, bom.name, 2, 1)])

		children = get_children("BOM", bom.name)
		self.assertEqual([(d.item_code, d.value or None, d.qty, d.parent_bom_qty, d.expandable) for d in children], [
			(SUB_ITEM, sub_bom.name, 3, 2, 1),
			(RM_ITEM_2, None, 1, 2, 0),
		])
		self.assertEqual(children[0].item_name, SUB_ITEM)


def make_test_bom(item, raw_materials, quantity=1, submit=True, do_not_save=False, **fields):
	bom = frappe.get_doc({
		"doctype": "BOM",
		"item": item,
		"company": COMPANY,
		"currency": "INR",
		"quantity": quantity,
		"is_default": 1,
	})
	bom.update(fields)
	for raw_material in raw_materials:
		item_code, qty, bom_no, rate = (*raw_material, None, None)[:4]
		bom.append("items", {"item_code": item_code, "qty": qty, "bom_no": bom_no, "rate": rate})

	if do_not_save:
		return bom

	bom.insert()
	if submit:
		bom.submit()
	return bom


def make_price_list(name, currency):
	if not frappe.db.exists("Price List", name):
		frappe.get_doc({"doctype": "Price List", "price_list_name": name, "currency": currency, "buying": 1}).insert()
	return name


def get_default_bom(item_code="_Test FG Item 2"):
	return frappe.db.get_value("BOM", {"item": item_code, "is_active": 1, "is_default": 1})


def reset_item_valuation_rate(item_code, warehouse_list=None, qty=None, rate=None):
	if warehouse_list and isinstance(warehouse_list, str):
		warehouse_list = [warehouse_list]

	if not warehouse_list:
		warehouse_list = frappe.db.sql_list("""
			select warehouse from `tabBin`
			where item_code=%s and actual_qty > 0
		""", item_code)

		if not warehouse_list:
			warehouse_list.append("_Test Warehouse - _TC")

	for warehouse in warehouse_list:
		# Earlier tests may leave stock in another test company's warehouse, reconcile it in that company
		company = frappe.get_cached_value("Warehouse", warehouse, "company")
		create_stock_reconciliation(item_code=item_code, warehouse=warehouse, qty=qty, rate=rate, company=company,
			expense_account=frappe.get_cached_value("Company", company, "stock_adjustment_account"))
