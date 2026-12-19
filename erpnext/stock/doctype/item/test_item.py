# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json
from unittest.mock import patch

import frappe
from frappe.model.rename_doc import rename_doc
from frappe.test_runner import make_test_objects
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from erpnext.controllers.item_variant import (
	InvalidItemAttributeValueError,
	ItemVariantExistsError,
	create_variant,
	create_variant_doc_for_quick_entry,
	create_variant_for_form,
	enqueue_multiple_variant_creation,
	get_variant,
	get_variant_for_form,
)
from erpnext.stock.doctype.item.item import (
	InvalidBarcode,
	StockExistsForTemplate,
	change_uom,
	convert_item_uom_for,
	get_convertible_item_uoms,
	get_item_attribute,
	get_item_override_values,
	get_timeline_data,
	get_uom_conv_factor,
	validate_end_of_life,
	validate_is_not_template_item,
	validate_is_stock_item,
	validate_item_carton_type,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.get_item_details import get_item_details
from erpnext.stock.utils import get_bin
from erpnext.tests.utils import get_user_without_roles

test_ignore = ["BOM"]
test_dependencies = ["Warehouse", "Item Group", "Item Tax Template", "Brand"]


def make_item(item_code, properties=None):
	if frappe.db.exists("Item", item_code):
		return frappe.get_doc("Item", item_code)

	properties = dict(properties or {})
	item_defaults = properties.pop("item_defaults", None) or []

	item = frappe.get_doc({
		"doctype": "Item",
		"item_code": item_code,
		"item_name": item_code,
		"description": item_code,
		"item_group": "Products",
	})
	item.update(properties)
	item.insert()

	if item.is_stock_item:
		item_defaults = item_defaults or [{"company": "_Test Company"}]
		for item_default in item_defaults:
			if not item_default.get("default_warehouse"):
				item_default.update({"company": "_Test Company", "default_warehouse": "_Test Warehouse - _TC"})

	create_item_default_rules(item.name, item_defaults)

	return item


def _make_test_records(verbose=None):
	records = frappe.get_test_records("Item")
	test_objects = make_test_objects("Item", records, verbose)

	for record in records:
		create_item_default_rules(record["item_code"], record.get("item_defaults"), record.get("taxes"))

	# the test runner commits the records it makes, but not those made here
	frappe.db.commit()

	return test_objects


def create_item_default_rules(item_code, item_defaults, taxes=None):
	"""Items keep their defaults and taxes in Item Default Rules in this fork, not in item_defaults and taxes tables"""
	defaults_by_company = {}
	for item_default in item_defaults or []:
		defaults_by_company[item_default["company"]] = {
			key: value for key, value in item_default.items() if key not in ("company", "doctype", "parentfield")
		}

	# the test Item Tax Templates belong to _Test Company
	if taxes:
		defaults_by_company.setdefault("_Test Company", {})["taxes"] = get_item_tax_rows(taxes)

	for company, defaults in defaults_by_company.items():
		create_item_default_rule(item_code, company, **defaults)


def get_item_tax_rows(taxes):
	return [{key: value for key, value in d.items() if key not in ("doctype", "parentfield")} for d in taxes]


class TestItem(FrappeTestCase):
	def setUp(self):
		frappe.flags.attribute_values = None

	def get_item(self, idx):
		item_code = test_records[idx].get("item_code")
		if not frappe.db.exists("Item", item_code):
			item = frappe.copy_doc(test_records[idx])
			item.insert()
		else:
			item = frappe.get_doc("Item", item_code)
		return item

	def test_get_item_details(self):
		# delete modified item price record and make as per test_records
		frappe.db.sql("""delete from `tabItem Price`""")

		to_check = {
			"item_code": "_Test Item",
			"item_name": "_Test Item",
			"description": "_Test Item 1",
			"warehouse": "_Test Warehouse - _TC",
			"income_account": "Sales - _TC",
			"expense_account": "_Test Account Cost for Goods Sold - _TC",
			"cost_center": "_Test Cost Center - _TC",
			"qty": 1.0,
			"price_list_rate": 100.0,
			"base_price_list_rate": 0.0,
			"discount_percentage": 0.0,
			"rate": 0.0,
			"base_rate": 0.0,
			"amount": 0.0,
			"base_amount": 0.0,
			"batch_no": "",
			"uom": "_Test UOM",
			"conversion_factor": 1.0,
			"alt_uom": None,
			"alt_uom_size": 1,
			"alt_uom_qty": 1,
		}

		make_test_objects("Item Price")

		details = get_item_details({
			"item_code": "_Test Item",
			"company": "_Test Company",
			"transaction_date": "2017-04-20",  # within the test Item Price's validity
			"price_list": "_Test Price List",
			"currency": "_Test Currency",
			"doctype": "Sales Order",
			"conversion_rate": 1,
			"price_list_currency": "_Test Currency",
			"plc_conversion_rate": 1,
			"order_type": "Sales",
			"customer": "_Test Customer",
			"conversion_factor": 1,
			"price_list_uom_dependant": 1,
			"ignore_pricing_rule": 1,
		})

		for key, value in to_check.items():
			self.assertEqual(value, details.get(key))

	def test_item_changes_update_reorder_plans(self):
		from erpnext.stock.doctype.item_reorder_plan.test_reorder_planning import (
			AREA,
			FAST_ITEM,
			POLICY,
			make_reorder_setup,
		)

		make_reorder_setup()
		frappe.db.savepoint("before_test_item_reorder_plan")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_reorder_plan")
		frappe.get_doc({"doctype": "Item Reorder Plan", "item_code": FAST_ITEM, "reorder_area": AREA,
			"reorder_policy": POLICY}).insert()

		# Name, group and brand follow the item between monthly calculations, as on Item Prices
		item = frappe.get_doc("Item", FAST_ITEM)
		item.item_name = "_Test Reorder Item Fast Renamed"
		item.brand = "_Test Brand"
		item.save()

		plan = frappe.db.get_value("Item Reorder Plan", {"item_code": FAST_ITEM, "reorder_area": AREA},
			["item_name", "item_group", "brand"], as_dict=1)
		self.assertEqual((plan.item_name, plan.item_group, plan.brand),
			("_Test Reorder Item Fast Renamed", item.item_group, "_Test Brand"))

	def test_item_deletion_and_merging_with_reorder_plans(self):
		from erpnext.stock.doctype.item_reorder_plan.test_reorder_planning import AREA, POLICY, make_reorder_setup

		make_reorder_setup()
		frappe.db.savepoint("before_test_item_reorder_plan_cleanup")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_reorder_plan_cleanup")

		for item_code in ("_Test Reorder Merge 1", "_Test Reorder Merge 2"):
			create_item(item_code)
		# Without the default rule create_item adds, which would itself block deleting the item
		frappe.get_doc({"doctype": "Item", "item_code": "_Test Reorder Delete", "item_group": "_Test Item Group",
			"stock_uom": "Nos"}).insert()
		for item_code in ("_Test Reorder Merge 1", "_Test Reorder Merge 2", "_Test Reorder Delete"):
			frappe.get_doc({"doctype": "Item Reorder Plan", "item_code": item_code, "reorder_area": AREA,
				"reorder_policy": POLICY}).insert()

		other_area = frappe.copy_doc(frappe.get_doc("Reorder Area", AREA))
		other_area.area_name = "_Test Reorder Merge Area"
		other_area.insert()
		other_plan = frappe.get_doc({"doctype": "Item Reorder Plan", "item_code": "_Test Reorder Merge 1",
			"reorder_area": other_area.name, "reorder_policy": POLICY}).insert()

		# Both items have a plan in the area: the merged item keeps its own, to be recalculated
		rename_doc("Item", "_Test Reorder Merge 1", "_Test Reorder Merge 2", merge=True)
		self.assertEqual(frappe.get_all("Item Reorder Plan", filters={"reorder_area": AREA,
			"item_code": ["in", ["_Test Reorder Merge 1", "_Test Reorder Merge 2"]]}, pluck="item_code"),
			["_Test Reorder Merge 2"])
		# Only the old item has a plan in the other area: it carries over
		self.assertEqual(frappe.db.get_value("Item Reorder Plan", other_plan.name, "item_code"), "_Test Reorder Merge 2")

		frappe.delete_doc("Item", "_Test Reorder Delete")
		self.assertFalse(frappe.db.exists("Item Reorder Plan", {"item_code": "_Test Reorder Delete"}))

	def test_item_tax_template(self):
		expected_item_tax_template = [
			{"item_code": "_Test Item With Item Tax Template", "tax_category": "",
				"item_tax_template": "_Test Account Excise Duty @ 10"},
			{"item_code": "_Test Item With Item Tax Template", "tax_category": "_Test Tax Category 1",
				"item_tax_template": "_Test Account Excise Duty @ 12"},
			{"item_code": "_Test Item With Item Tax Template", "tax_category": "_Test Tax Category 2",
				"item_tax_template": None},

			{"item_code": "_Test Item Inherit Group Item Tax Template 1", "tax_category": "",
				"item_tax_template": "_Test Account Excise Duty @ 10"},
			{"item_code": "_Test Item Inherit Group Item Tax Template 1", "tax_category": "_Test Tax Category 1",
				"item_tax_template": "_Test Account Excise Duty @ 12"},
			{"item_code": "_Test Item Inherit Group Item Tax Template 1", "tax_category": "_Test Tax Category 2",
				"item_tax_template": None},

			{"item_code": "_Test Item Inherit Group Item Tax Template 2", "tax_category": "",
				"item_tax_template": "_Test Account Excise Duty @ 15"},
			{"item_code": "_Test Item Inherit Group Item Tax Template 2", "tax_category": "_Test Tax Category 1",
				"item_tax_template": "_Test Account Excise Duty @ 12"},
			{"item_code": "_Test Item Inherit Group Item Tax Template 2", "tax_category": "_Test Tax Category 2",
				"item_tax_template": None},

			{"item_code": "_Test Item Override Group Item Tax Template", "tax_category": "",
				"item_tax_template": "_Test Account Excise Duty @ 20"},
			{"item_code": "_Test Item Override Group Item Tax Template", "tax_category": "_Test Tax Category 1",
				"item_tax_template": "_Test Item Tax Template 1"},
			{"item_code": "_Test Item Override Group Item Tax Template", "tax_category": "_Test Tax Category 2",
				"item_tax_template": None},
		]

		expected_item_tax_map = {
			None: {},
			"_Test Account Excise Duty @ 10": {"_Test Account Excise Duty - _TC": 10},
			"_Test Account Excise Duty @ 12": {"_Test Account Excise Duty - _TC": 12},
			"_Test Account Excise Duty @ 15": {"_Test Account Excise Duty - _TC": 15},
			"_Test Account Excise Duty @ 20": {"_Test Account Excise Duty - _TC": 20},
			"_Test Item Tax Template 1": {"_Test Account Excise Duty - _TC": 5, "_Test Account Education Cess - _TC": 10,
				"_Test Account S&H Education Cess - _TC": 15},
		}

		for data in expected_item_tax_template:
			details = get_item_details({
				"item_code": data["item_code"],
				"tax_category": data["tax_category"],
				"company": "_Test Company",
				"price_list": "_Test Price List",
				"currency": "_Test Currency",
				"doctype": "Sales Order",
				"conversion_rate": 1,
				"price_list_currency": "_Test Currency",
				"plc_conversion_rate": 1,
				"order_type": "Sales",
				"customer": "_Test Customer",
				"conversion_factor": 1,
				"price_list_uom_dependant": 1,
				"ignore_pricing_rule": 1,
			})

			self.assertEqual(details.item_tax_template, data["item_tax_template"])
			self.assertEqual(json.loads(details.item_tax_rate), expected_item_tax_map[details.item_tax_template])

	def test_item_defaults(self):
		frappe.delete_doc_if_exists("Item", "Test Item With Defaults", force=1)
		frappe.delete_doc_if_exists("Item Default Rule", "Test Item With Defaults - _Test Company", force=1)

		# The item group's cost centers come from its test record. Brand rules take precedence over item group rules,
		# so the brand's rule sets only accounts.
		if not frappe.db.exists("Item Default Rule", "_Test Brand With Item Defaults - _Test Company"):
			frappe.get_doc({
				"doctype": "Item Default Rule",
				"item_default_rule_name": "_Test Brand With Item Defaults - _Test Company",
				"brand": "_Test Brand With Item Defaults",
				"company": "_Test Company",
				"expense_account": "_Test Account Cost for Goods Sold - _TC",
				"income_account": "_Test Account Sales - _TC",
			}).insert()

		make_item("Test Item With Defaults", {
			"item_group": "_Test Item Group",
			"brand": "_Test Brand With Item Defaults",
			"item_defaults": [{
				"company": "_Test Company",
				"default_warehouse": "_Test Warehouse 2 - _TC",  # no override
				"expense_account": "_Test Account Stock Expenses - _TC",  # override brand default
				"buying_cost_center": "_Test Write Off Cost Center - _TC",  # override item group default
			}],
		})

		sales_item_check = {
			"item_code": "Test Item With Defaults",
			"warehouse": "_Test Warehouse 2 - _TC",  # from item
			"income_account": "_Test Account Sales - _TC",  # from brand
			"expense_account": "_Test Account Stock Expenses - _TC",  # from item
			"cost_center": "_Test Cost Center 2 - _TC",  # from item group
		}
		sales_item_details = get_item_details({
			"item_code": "Test Item With Defaults",
			"company": "_Test Company",
			"price_list": "_Test Price List",
			"currency": "_Test Currency",
			"doctype": "Sales Invoice",
			"conversion_rate": 1,
			"price_list_currency": "_Test Currency",
			"plc_conversion_rate": 1,
			"customer": "_Test Customer",
		})
		for key, value in sales_item_check.items():
			self.assertEqual(value, sales_item_details.get(key))

		purchase_item_check = {
			"item_code": "Test Item With Defaults",
			"warehouse": "_Test Warehouse 2 - _TC",  # from item
			"expense_account": "_Test Account Stock Expenses - _TC",  # from item
			"income_account": "_Test Account Sales - _TC",  # from brand
			"cost_center": "_Test Write Off Cost Center - _TC",  # from item
		}
		purchase_item_details = get_item_details({
			"item_code": "Test Item With Defaults",
			"company": "_Test Company",
			"price_list": "_Test Price List",
			"currency": "_Test Currency",
			"doctype": "Purchase Invoice",
			"conversion_rate": 1,
			"price_list_currency": "_Test Currency",
			"plc_conversion_rate": 1,
			"supplier": "_Test Supplier",
		})
		for key, value in purchase_item_check.items():
			self.assertEqual(value, purchase_item_details.get(key))

	def test_get_item_details_alt_uom(self):
		to_check = {
			"item_code": "_Test Item With Contents UOM",
			"qty": 1.0,
			"alt_uom": "_Test UOM 1",
			"alt_uom_size": 5,
			"alt_uom_qty": 5,
		}

		details = get_item_details({
			"item_code": "_Test Item With Contents UOM",
			"company": "_Test Company",
			"price_list": "_Test Price List",
			"currency": "_Test Currency",
			"doctype": "Sales Order",
			"conversion_rate": 1,
			"price_list_currency": "_Test Currency",
			"plc_conversion_rate": 1,
			"order_type": "Sales",
			"customer": "_Test Customer",
			"conversion_factor": 1,
			"price_list_uom_dependant": 1,
			"ignore_pricing_rule": 1,
		})

		for key, value in to_check.items():
			self.assertEqual(value, details.get(key))

	def test_item_attribute_change_after_variant(self):
		frappe.delete_doc_if_exists("Item", "_Test Variant Item-L", force=1)

		variant = create_variant("_Test Variant Item", {"Test Size": "Large"})
		variant.save()

		attribute = frappe.get_doc("Item Attribute", "Test Size")
		attribute.item_attribute_values = []

		# reset flags
		frappe.flags.attribute_values = None

		self.assertRaises(InvalidItemAttributeValueError, attribute.save)
		frappe.db.rollback()

	def test_make_item_variant(self):
		frappe.delete_doc_if_exists("Item", "_Test Variant Item-L", force=1)

		variant = create_variant("_Test Variant Item", {"Test Size": "Large"})
		variant.save()

		# doing it again should raise error
		variant = create_variant("_Test Variant Item", {"Test Size": "Large"})
		variant.item_code = "_Test Variant Item-L-duplicate"
		self.assertRaises(ItemVariantExistsError, variant.save)

	def test_copy_fields_from_template_to_variants(self):
		frappe.delete_doc_if_exists("Item", "_Test Variant Item-XL", force=1)

		fields = [{"field_name": "item_group"}, {"field_name": "is_stock_item"}]
		allow_fields = [d.get("field_name") for d in fields]
		set_item_variant_settings(fields)

		if not frappe.db.get_value("Item Attribute Value",
			{"parent": "Test Size", "attribute_value": "Extra Large"}, "name"):
			item_attribute = frappe.get_doc("Item Attribute", "Test Size")
			item_attribute.append("item_attribute_values", {
				"attribute_value": "Extra Large",
				"abbr": "XL",
			})
			item_attribute.save()

		template = frappe.get_doc("Item", "_Test Variant Item")
		template.item_group = "_Test Item Group D"
		template.save()

		variant = create_variant("_Test Variant Item", {"Test Size": "Extra Large"})
		variant.item_code = "_Test Variant Item-XL"
		variant.item_name = "_Test Variant Item-XL"
		variant.save()

		variant = frappe.get_doc("Item", "_Test Variant Item-XL")
		for fieldname in allow_fields:
			self.assertEqual(template.get(fieldname), variant.get(fieldname))

		template = frappe.get_doc("Item", "_Test Variant Item")
		template.item_group = "_Test Item Group Desktops"
		template.save()

	def test_variant_permissions(self):
		mfg_template = "_Test Variant Mfg Permissions"
		if not frappe.db.exists("Item", mfg_template):
			frappe.get_doc({
				"doctype": "Item",
				"item_code": mfg_template,
				"item_group": "Products",
				"has_variants": 1,
				"variant_based_on": "Manufacturer",
			}).insert()

		args = frappe.as_json({"Test Size": "Large"})
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, create_variant_for_form, "_Test Variant Item", args)
		self.assertRaises(frappe.PermissionError, get_variant_for_form, "_Test Variant Item", args)
		self.assertRaises(frappe.PermissionError, enqueue_multiple_variant_creation, "_Test Variant Item", args)
		args = frappe.as_json({"manufacturer": "_Test Manufacturer"})
		self.assertRaises(frappe.PermissionError, create_variant_doc_for_quick_entry, mfg_template, args)

	def test_make_item_variant_with_numeric_values(self):
		# cleanup
		for d in frappe.db.get_all("Item", filters={"variant_of":
				"_Test Numeric Template Item"}):
			frappe.delete_doc_if_exists("Item", d.name)

		frappe.delete_doc_if_exists("Item", "_Test Numeric Template Item", force=1)
		frappe.delete_doc_if_exists("Item Attribute", "Test Item Length")

		frappe.db.sql('''delete from `tabItem Variant Attribute`
			where attribute="Test Item Length"''')

		frappe.flags.attribute_values = None

		# make item attribute
		frappe.get_doc({
			"doctype": "Item Attribute",
			"attribute_name": "Test Item Length",
			"numeric_values": 1,
			"from_range": 0.0,
			"to_range": 100.0,
			"increment": 0.5,
		}).insert()

		# make template item
		make_item("_Test Numeric Template Item", {
			"attributes": [
				{
					"attribute": "Test Size",
				},
				{
					"attribute": "Test Item Length",
					"numeric_values": 1,
					"from_range": 0.0,
					"to_range": 100.0,
					"increment": 0.5,
				},
			],
			"item_defaults": [
				{
					"default_warehouse": "_Test Warehouse - _TC",
					"company": "_Test Company",
				},
			],
			"has_variants": 1,
		})

		variant = create_variant("_Test Numeric Template Item",
			{"Test Size": "Large", "Test Item Length": 1.1})
		self.assertEqual(variant.item_code, "_Test Numeric Template Item-L-1.1")
		variant.item_code = "_Test Numeric Variant-L-1.1"
		variant.item_name = "_Test Numeric Variant Large 1.1m"
		self.assertRaises(InvalidItemAttributeValueError, variant.save)

		variant = create_variant("_Test Numeric Template Item",
			{"Test Size": "Large", "Test Item Length": 1.5})
		self.assertEqual(variant.item_code, "_Test Numeric Template Item-L-1.5")
		variant.item_code = "_Test Numeric Variant-L-1.5"
		variant.item_name = "_Test Numeric Variant Large 1.5m"
		variant.save()

	def test_item_merging(self):
		create_item("Test Item for Merging 1")
		create_item("Test Item for Merging 2")

		make_stock_entry(item_code="Test Item for Merging 1", target="_Test Warehouse - _TC",
			qty=1, rate=100)
		make_stock_entry(item_code="Test Item for Merging 2", target="_Test Warehouse 1 - _TC",
			qty=1, rate=100)
		make_stock_entry(item_code="Test Item for Merging 2", target="_Test Warehouse - _TC",
			qty=2, rate=100)

		rename_doc("Item", "Test Item for Merging 1", "Test Item for Merging 2", merge=True)

		self.assertFalse(frappe.db.exists("Item", "Test Item for Merging 1"))

		self.assertEqual(frappe.db.get_value("Bin",
			{"item_code": "Test Item for Merging 2", "warehouse": "_Test Warehouse - _TC"}, "actual_qty"), 3)

		self.assertTrue(frappe.db.get_value("Bin",
			{"item_code": "Test Item for Merging 2", "warehouse": "_Test Warehouse 1 - _TC"}))

	def test_uom_conversion_factor(self):
		if frappe.db.exists("Item", "Test Item UOM"):
			frappe.delete_doc("Item", "Test Item UOM", force=1)

		item_doc = make_item("Test Item UOM", {
			"stock_uom": "Gram",
			"uom_conversion_graph": [
				dict(from_qty=1, from_uom="Carat", to_uom="Gram", to_qty=get_uom_conv_factor("Carat", "Gram")),
				dict(from_qty=1, from_uom="Kg", to_uom="Gram", to_qty=get_uom_conv_factor("Kg", "Gram")),
			],
		})

		carat = [d for d in item_doc.uoms if d.uom == "Carat"]
		self.assertEqual(len(carat), 1)
		self.assertEqual(carat[0].conversion_factor, 0.2)

		kg = [d for d in item_doc.uoms if d.uom == "Kg"]
		self.assertEqual(len(kg), 1)
		self.assertEqual(kg[0].conversion_factor, 1000)

	def test_uom_conversion_graph(self):
		# Scenario 1
		#   Litre (5)
		#   (1)      \
		#    |        \
		#    |        (1)
		#    |    '_Test UOM (10)------(1) Box
		#    |
		#    |
		# (1000)
		#  Gram
		item_doc = make_item("Test Item UOM 2.1", {
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [
				dict(from_qty=1, from_uom="_Test UOM", to_uom="Litre", to_qty=5),
				dict(from_qty=1, from_uom="Litre", to_uom="Gram", to_qty=1000),
				dict(from_qty=1, from_uom="Box", to_uom="_Test UOM", to_qty=10),
			],
		})
		litre = [d for d in item_doc.uoms if d.uom == "Litre"]
		self.assertEqual(len(litre), 1)
		self.assertEqual(litre[0].conversion_factor, 0.2)
		gram = [d for d in item_doc.uoms if d.uom == "Gram"]
		self.assertEqual(len(gram), 1)
		self.assertEqual(gram[0].conversion_factor, 0.0002)
		box = [d for d in item_doc.uoms if d.uom == "Box"]
		self.assertEqual(len(box), 1)
		self.assertEqual(box[0].conversion_factor, 10)
		stock_uom = [d for d in item_doc.uoms if d.uom == "_Test UOM"]
		self.assertEqual(len(stock_uom), 1)
		self.assertEqual(stock_uom[0].conversion_factor, 1)

		# Scenario 2
		#   Litre (5)
		#   (2)      \
		#    |        \
		#    |        (2)
		#    |    '_Test UOM (10)------(4) Box
		#    |
		#    |
		# (1000)
		#  Gram
		item_doc = make_item("Test Item UOM 2.2", {
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [
				dict(from_qty=2, from_uom="_Test UOM", to_uom="Litre", to_qty=5),
				dict(from_qty=2, from_uom="Litre", to_uom="Gram", to_qty=1000),
				dict(from_qty=4, from_uom="Box", to_uom="_Test UOM", to_qty=10),
			],
		})
		litre = [d for d in item_doc.uoms if d.uom == "Litre"]
		self.assertEqual(len(litre), 1)
		self.assertEqual(litre[0].conversion_factor, 0.4)
		gram = [d for d in item_doc.uoms if d.uom == "Gram"]
		self.assertEqual(len(gram), 1)
		self.assertEqual(gram[0].conversion_factor, 0.0008)
		box = [d for d in item_doc.uoms if d.uom == "Box"]
		self.assertEqual(len(box), 1)
		self.assertEqual(box[0].conversion_factor, 2.5)
		stock_uom = [d for d in item_doc.uoms if d.uom == "_Test UOM"]
		self.assertEqual(len(stock_uom), 1)
		self.assertEqual(stock_uom[0].conversion_factor, 1)

		# From UOM and To UOM must not be the same
		self.assertRaises(frappe.ValidationError, make_item, item_code="Test Item UOM 3", properties={
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [
				dict(from_qty=1, from_uom="_Test UOM", to_uom="_Test UOM", to_qty=5),
			],
		})

		# From Qty and To Qty must not be 0
		self.assertRaises(frappe.ValidationError, make_item, item_code="Test Item UOM 4", properties={
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [
				dict(from_qty=1, from_uom="_Test UOM", to_uom="_Test UOM", to_qty=0),
			],
		})
		self.assertRaises(frappe.ValidationError, make_item, item_code="Test Item UOM 5", properties={
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [
				dict(from_qty=0, from_uom="_Test UOM", to_uom="_Test UOM", to_qty=1),
			],
		})

		# Override conversion factor it is already defined in UOM Conversion Factor DocType
		item_doc = make_item("Test Item UOM 6", {
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [
				dict(from_qty=1, from_uom="_Test UOM", to_uom="Gram", to_qty=1000),
				dict(from_qty=1, from_uom="Gram", to_uom="Kg", to_qty=333),  # this should be overriden
			],
		})
		gram = [d for d in item_doc.uoms if d.uom == "Gram"]
		self.assertEqual(len(gram), 1)
		self.assertEqual(gram[0].conversion_factor, 0.001)
		kg = [d for d in item_doc.uoms if d.uom == "Kg"]
		self.assertEqual(len(kg), 1)
		self.assertEqual(kg[0].conversion_factor, 1)

		# Do not allow conflicting conversion factors
		self.assertRaises(frappe.ValidationError, make_item, item_code="Test Item UOM 7", properties={
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [
				dict(from_qty=1, from_uom="_Test UOM", to_uom="Litre", to_qty=5),
				dict(from_qty=1, from_uom="_Test UOM", to_uom="Litre", to_qty=4),
			],
		})
		self.assertRaises(frappe.ValidationError, make_item, item_code="Test Item UOM 8", properties={
			"stock_uom": "_Test UOM",
			"uom_conversion_graph": [
				dict(from_qty=1, from_uom="_Test UOM", to_uom="Litre", to_qty=5),
				dict(from_qty=1, from_uom="Litre", to_uom="Millilitre", to_qty=1000),
				dict(from_qty=1, from_uom="_Test UOM", to_uom="Millilitre", to_qty=4000),
			],
		})

	def test_item_with_alt_uom(self):
		item = frappe.get_doc("Item", "_Test Item With Contents UOM")
		self.assertEqual(item.stock_uom, "_Test UOM")
		self.assertEqual(item.alt_uom, "_Test UOM 1")
		self.assertEqual(item.alt_uom_size, 5)

		alt_uom_conv = [d for d in item.uoms if d.uom == "_Test UOM 1"]
		self.assertEqual(len(alt_uom_conv), 1)
		self.assertEqual(alt_uom_conv[0].conversion_factor, 0.2)

		frappe.delete_doc_if_exists("Item", "_Test Item With Contents UOM 2")
		item2 = frappe.copy_doc(item)
		item2.item_code = "_Test Item With Contents UOM 2"
		item2.item_name = "_Test Item With Contents UOM 2"

		item2.insert()
		conv_row = [d for d in item2.uom_conversion_graph if d.from_uom == "_Test UOM" and d.to_uom == "_Test UOM 1"]
		self.assertEqual(len(conv_row), 1)
		conv_row[0].from_qty = 1
		conv_row[0].to_qty = 2
		item2.save()
		self.assertEqual(item2.alt_uom_size, 2)

	def test_item_variant_by_manufacturer(self):
		fields = [{"field_name": "description"}, {"field_name": "variant_based_on"}]
		set_item_variant_settings(fields)

		if frappe.db.exists("Item", "_Test Variant Mfg"):
			frappe.delete_doc("Item", "_Test Variant Mfg")
		if frappe.db.exists("Item", "_Test Variant Mfg-1"):
			frappe.delete_doc("Item", "_Test Variant Mfg-1")
		if frappe.db.exists("Manufacturer", "MSG1"):
			frappe.delete_doc("Manufacturer", "MSG1")

		template = frappe.get_doc(dict(
			doctype="Item",
			item_code="_Test Variant Mfg",
			description="_Test Variant Mfg",
			has_variant=1,
			item_group="Products",
			variant_based_on="Manufacturer",
		)).insert()

		manufacturer = frappe.get_doc(dict(
			doctype="Manufacturer",
			short_name="MSG1",
		)).insert()

		variant = get_variant(template.name, manufacturer=manufacturer.name)
		self.assertEqual(variant.item_code, "_Test Variant Mfg-1")
		self.assertEqual(variant.description, "_Test Variant Mfg")
		self.assertEqual(variant.manufacturer, "MSG1")
		variant.insert()

		variant = get_variant(template.name, manufacturer=manufacturer.name,
			manufacturer_part_no="007")
		self.assertEqual(variant.item_code, "_Test Variant Mfg-2")
		self.assertEqual(variant.description, "_Test Variant Mfg")
		self.assertEqual(variant.manufacturer, "MSG1")
		self.assertEqual(variant.manufacturer_part_no, "007")

	def test_stock_exists_against_template_item(self):
		stock_item = frappe.get_all("Stock Ledger Entry", fields=["item_code"], limit=1)
		if stock_item:
			item_code = stock_item[0].item_code

			item_doc = frappe.get_doc("Item", item_code)
			item_doc.has_variants = 1
			self.assertRaises(StockExistsForTemplate, item_doc.save)

	def test_add_item_barcode(self):
		# Clean up
		frappe.db.sql("""delete from `tabItem Barcode`""")
		item_code = "Test Item Barcode"
		if frappe.db.exists("Item", item_code):
			frappe.delete_doc("Item", item_code)

		# Create new item and add barcodes
		barcode_properties_list = [
			{
				"barcode": "0012345678905",
				"barcode_type": "EAN",
			},
			{
				"barcode": "012345678905",
				"barcode_type": "UAN",
			},
			{
				"barcode": "ARBITRARY_TEXT",
			},
		]
		create_item(item_code)
		for barcode_properties in barcode_properties_list:
			item_doc = frappe.get_doc("Item", item_code)
			new_barcode = item_doc.append("barcodes")
			new_barcode.update(barcode_properties)
			item_doc.save()

		# Check values saved correctly
		barcodes = frappe.get_all(
			"Item Barcode",
			fields=["barcode", "barcode_type"],
			filters={"parent": item_code})

		for barcode_properties in barcode_properties_list:
			barcode_to_find = barcode_properties["barcode"]
			matching_barcodes = [
				x for x in barcodes
				if x["barcode"] == barcode_to_find
			]
		self.assertEqual(len(matching_barcodes), 1)
		details = matching_barcodes[0]

		for key, value in barcode_properties.items():
			self.assertEqual(value, details.get(key))

		# Add barcode again - should cause DuplicateEntryError
		item_doc = frappe.get_doc("Item", item_code)
		new_barcode = item_doc.append("barcodes")
		new_barcode.update(barcode_properties_list[0])
		self.assertRaises(frappe.DuplicateEntryError, item_doc.save)

		# Add invalid barcode - should cause InvalidBarcode
		item_doc = frappe.get_doc("Item", item_code)
		new_barcode = item_doc.append("barcodes")
		new_barcode.barcode = "9999999999999"
		new_barcode.barcode_type = "EAN"
		self.assertRaises(InvalidBarcode, item_doc.save)


def set_item_variant_settings(fields):
	doc = frappe.get_doc("Item Variant Settings")
	doc.set("fields", fields)
	doc.save()


def make_item_variant():
	if not frappe.db.exists("Item", "_Test Variant Item-S"):
		variant = create_variant("_Test Variant Item", """{"Test Size": "Small"}""")
		variant.item_code = "_Test Variant Item-S"
		variant.item_name = "_Test Variant Item-S"
		variant.save()


test_records = frappe.get_test_records("Item")


def create_item(item_code, is_stock_item=None, valuation_rate=0, warehouse=None, is_customer_provided_item=None, customer=None, is_purchase_item=None, opening_stock=None):
	if not frappe.db.exists("Item", item_code):
		item = frappe.new_doc("Item")
		item.item_code = item_code
		item.item_name = item_code
		item.description = item_code
		item.item_group = "All Item Groups"
		item.is_stock_item = 1 if is_stock_item is None else is_stock_item
		item.opening_stock = opening_stock or 0
		item.valuation_rate = valuation_rate or 0.0
		item.is_purchase_item = is_purchase_item
		item.is_customer_provided_item = is_customer_provided_item
		item.customer = customer or ""
		item.save()

		create_item_default_rule(item.name, "_Test Company", default_warehouse=warehouse or "_Test Warehouse - _TC")
	else:
		item = frappe.get_doc("Item", item_code)
	return item


def create_item_default_rule(item_code, company, **defaults):
	rule_name = f"{item_code} - {company}"
	if frappe.db.exists("Item Default Rule", rule_name):
		return frappe.get_doc("Item Default Rule", rule_name)

	rule = frappe.new_doc("Item Default Rule")
	rule.item_default_rule_name = rule_name
	rule.item_code = item_code
	rule.company = company
	rule.update(defaults)
	rule.insert()
	return rule


class TestItemValidationsAndUOM(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_item_validations")
		self.addCleanup(frappe.db.rollback, save_point="before_test_item_validations")

	def test_naming(self):
		self.assertRaises(frappe.ValidationError, new_item(item_code=None, item_naming_by="Item Code").insert)
		self.assertRaises(frappe.ValidationError, new_item(item_code=None, item_name=None, item_naming_by="Item Name").insert)

		item = new_item(item_code=None, item_name="  _Test Item   Named By Name ", item_naming_by="Item Name").insert()
		self.assertEqual((item.name, item.item_code, item.item_name), ("_Test Item Named By Name",) * 3)

		item = new_item(item_code=None, item_naming_by="Naming Series", naming_series="I-").insert()
		self.assertTrue(item.name.startswith("I-"))
		self.assertEqual(item.item_code, item.name)

		# Variants get their template's code with the attributes' abbreviations
		template = make_template()
		variant = create_variant(template.name, {"Test Size": "Small"})
		variant.item_code = None
		variant.item_naming_by = "Naming Series"
		variant.insert()
		self.assertEqual((variant.name, variant.item_code), (f"{template.name}-S",) * 2)

	def test_item_type_validations(self):
		for values in [
			{"is_fixed_asset": 1, "is_stock_item": 1},
			{"is_fixed_asset": 1, "is_stock_item": 0},
			{"retain_sample": 1, "has_batch_no": 1},
			{"is_vehicle": 1, "is_stock_item": 0},
			{"has_serial_no": 1, "is_stock_item": 0},
			{"batch_number_series": "BATCH-#####"},
			{"alt_uom": "_Test UOM 1", "alt_uom_size": 0},
			{"sales_uom": "Box"},
		]:
			self.assertRaises(frappe.ValidationError, new_item(**values).insert)

		frappe.db.set_single_value("Stock Settings", "sample_retention_warehouse", "_Test Warehouse - _TC")
		self.assertRaises(frappe.ValidationError, new_item(retain_sample=1).insert)
		new_item(retain_sample=1, has_batch_no=1).insert()

		if not frappe.db.exists("Asset Category", "Computers"):
			from erpnext.assets.doctype.asset.test_asset import create_asset_category

			create_asset_category()
		new_item(is_fixed_asset=1, is_stock_item=0, asset_category="Computers").insert()

		item = new_item(is_vehicle=1, has_serial_no=0).insert()
		self.assertEqual(item.has_serial_no, 1)

		item = new_item(has_serial_no=0, serial_no_series="SER-.#####").insert()
		self.assertIsNone(item.serial_no_series)

		# A customer provided item isn't purchased or valued
		item = new_item(is_customer_provided_item=1, customer="_Test Customer", valuation_rate=10).insert()
		self.assertEqual((item.is_purchase_item, item.valuation_rate), (0, 0))

	def test_uom_tables(self):
		item = new_item(alt_uom="_Test UOM 1", alt_uom_size=5).insert()
		self.assertEqual([(d.from_uom, d.from_qty, d.to_uom, d.to_qty) for d in item.uom_conversion_graph], [
			("_Test UOM", 1, "_Test UOM 1", 5),
		])
		self.assertEqual({d.uom: d.conversion_factor for d in item.uoms}, {"_Test UOM": 1, "_Test UOM 1": 0.2})

		# Duplicate and unused UOMs are removed
		item.append("uoms", {"uom": "_Test UOM 1", "conversion_factor": 0.2})
		item.append("uoms", {"uom": "Box", "conversion_factor": 3})
		item.save()
		self.assertEqual(sorted(d.uom for d in item.uoms), ["_Test UOM", "_Test UOM 1"])

		# An Alt UOM the same as the Stock UOM is cleared
		item = new_item(alt_uom="_Test UOM", alt_uom_size=5).insert()
		self.assertEqual((item.alt_uom, item.alt_uom_size), ("", 1))

		item = new_item(uom_conversion_graph=[{"from_uom": "_Test UOM", "from_qty": 1, "to_uom": "Box", "to_qty": 4}])
		item.insert()
		next(d for d in item.uoms if d.uom == item.stock_uom).conversion_factor = 2
		self.assertRaises(frappe.ValidationError, item.validate_conversion_factor)

	def test_weights(self):
		self.assertRaises(frappe.ValidationError, new_item(net_weight_per_unit=-1, weight_uom="Kg").insert)
		# New items get a default Weight UOM
		item = new_item(net_weight_per_unit=1)
		item.weight_uom = None
		self.assertRaises(frappe.ValidationError, item.validate_weight)

		item = new_item(net_weight_per_unit=10, gross_weight_per_unit=12, weight_uom="Kg").insert()
		self.assertEqual((item.net_weight_per_unit, item.tare_weight_per_unit, item.gross_weight_per_unit), (10, 2, 12))
		item = new_item(gross_weight_per_unit=12, tare_weight_per_unit=2, weight_uom="Kg").insert()
		self.assertEqual(item.net_weight_per_unit, 10)
		item = new_item(is_packaging_material=1, net_weight_per_unit=10, tare_weight_per_unit=2, weight_uom="Kg").insert()
		self.assertEqual((item.net_weight_per_unit, item.gross_weight_per_unit), (0, 2))

	def test_carton_types_and_applicable_items(self):
		carton_type = frappe.get_doc({"doctype": "Package Type", "package_type_name": "_Test Item Carton", "package_uom": "Box"}).insert().name
		item = new_item(package_types=[{"carton_type": carton_type}, {"carton_type": carton_type}])
		self.assertRaises(frappe.ValidationError, item.insert)

		item = new_item(package_types=[{"carton_type": carton_type, "qty_per_carton": 10}]).insert()
		validate_item_carton_type(item.name, carton_type)
		validate_item_carton_type(item.name, None)
		other = new_item().insert()
		self.assertRaises(frappe.ValidationError, validate_item_carton_type, other.name, carton_type)

		item.append("applicable_items", {"applicable_item_code": item.name})
		self.assertRaises(frappe.ValidationError, item.save)
		item.reload()
		item.append("applicable_items", {"applicable_item_code": other.name})
		item.append("applicable_items", {"applicable_item_code": other.name})
		self.assertRaises(frappe.ValidationError, item.save)

	def test_variants(self):
		self.assertRaises(frappe.ValidationError, new_item(has_variants=1).insert)
		duplicate_attributes = [{"attribute": "Test Size"}, {"attribute": "Test Size"}]
		with patch("erpnext.stock.doctype.item.item._", side_effect=lambda message, *args, **kwargs: message) as translate:
			self.assertRaises(frappe.ValidationError, new_item(has_variants=1, attributes=duplicate_attributes).insert)
		translate.assert_any_call("Attribute {0} selected multiple times in Attributes Table")

		set_item_variant_settings([{"field_name": "description"}])
		template = make_template()
		variant = create_variant(template.name, {"Test Size": "Small"})
		variant.insert()
		self.assertEqual(variant.attributes[0].variant_of, template.name)
		duplicate = create_variant(template.name, {"Test Size": "Small"})
		duplicate.item_code = f"{variant.name} Copy"
		self.assertRaises(ItemVariantExistsError, duplicate.insert)

		# The template's changes go to its variants
		template.reload()
		template.description = "Updated description"
		template.save()
		self.assertEqual(frappe.db.get_value("Item", variant.name, "description"), "Updated description <div>Test Size: Small</div>")

		variant.reload()
		variant.stock_uom = "Box"
		self.assertRaises(frappe.ValidationError, variant.save)

		template.reload()
		template.variant_based_on = "Manufacturer"
		self.assertRaises(frappe.ValidationError, template.save)
		template.reload()
		template.has_variants = 0
		self.assertRaises(frappe.ValidationError, template.save)

		self.assertRaises(frappe.ValidationError, validate_is_not_template_item, template.name)
		validate_is_not_template_item(variant.name)
		self.assertEqual(get_item_attribute("Test Size", "Large"), [{"attribute_value": "Large"}])

		# Deleting the template deletes its variants
		frappe.delete_doc("Item", template.name)
		self.assertFalse(frappe.db.exists("Item", variant.name))

	def test_item_override_values(self):
		group = frappe.get_doc({
			"doctype": "Item Group",
			"item_group_name": "_Test Item Override Group",
			"parent_item_group": "All Item Groups",
			"is_stock_item": "No",
			"has_serial_no": "No",
			"stock_uom": "Box",
		}).insert()
		self.addCleanup(frappe.clear_document_cache, "Item Group", group.name)

		self.assertEqual(get_item_override_values({"item_group": group.name})["values"], {
			"is_stock_item": 0, "has_serial_no": 0, "stock_uom": "Box",
		})
		item = new_item(item_group=group.name, is_stock_item=1, stock_uom=None).insert()
		self.assertEqual((item.is_stock_item, item.stock_uom), (0, "Box"))

		item.is_stock_item = 1
		with self.assertRaises(frappe.ValidationError) as error:
			item.save()
		self.assertIn("must have", str(error.exception))

	def test_stock_transactions(self):
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

		item = new_item().insert()
		make_sales_order(item_code=item.name, qty=1, rate=100)

		# The Stock UOM can't change once there are transactions
		item.run_method("onload")
		self.assertIn("stock_uom", item.get_onload().cant_change_fields)
		item.stock_uom = "Box"
		self.assertRaises(frappe.ValidationError, item.save)

		make_stock_entry(item_code=item.name, target="_Test Warehouse - _TC", qty=1, rate=100)
		item = frappe.get_doc("Item", item.name)
		item.run_method("onload")
		self.assertEqual(item.get_onload().stock_exists, 1)
		self.assertEqual(sum(get_timeline_data("Item", item.name).values()), 1)
		item.is_fixed_asset = 1
		item.is_stock_item = 0
		item.asset_category = "Computers"
		self.assertRaises(frappe.ValidationError, item.save)

		item.reload()
		item.has_variants = 1
		self.assertRaises(StockExistsForTemplate, item.save)

	def test_bin_stock_uom(self):
		item = new_item().insert()
		get_bin(item.name, "_Test Warehouse - _TC")

		# A Bin without quantities follows the new Stock UOM
		item.stock_uom = "Box"
		item.save()
		self.assertEqual(frappe.db.get_value("Bin", {"item_code": item.name}, "stock_uom"), "Box")

		frappe.db.set_value("Bin", {"item_code": item.name}, "ordered_qty", 1)
		item.reload()
		item.stock_uom = "_Test UOM"
		self.assertRaises(frappe.ValidationError, item.save)

	def test_change_uom(self):
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

		item = new_item().insert()
		so = make_sales_order(item_code=item.name, qty=2, rate=100)
		item_price = frappe.get_doc({
			"doctype": "Item Price", "item_code": item.name, "price_list": "_Test Price List", "price_list_rate": 100, "uom": "_Test UOM",
		}).insert()

		self.assertRaises(frappe.ValidationError, change_uom, item.name, stock_uom="_Test UOM")

		change_uom(item.name, stock_uom="Box")
		self.assertEqual(frappe.db.get_value("Item", item.name, "stock_uom"), "Box")
		self.assertEqual(frappe.db.get_value("Sales Order Item", so.items[0].name, ["stock_uom", "uom"]), ("Box", "Box"))
		self.assertEqual(frappe.db.get_value("Item Price", item_price.name, "uom"), "Box")

		change_uom(item.name, alt_uom="_Test UOM 1", alt_uom_size=5)
		item.reload()
		self.assertEqual((item.alt_uom, item.alt_uom_size), ("_Test UOM 1", 5))
		self.assertEqual(frappe.db.get_value("Sales Order Item", so.items[0].name, "alt_uom"), "_Test UOM 1")

		change_uom(item.name, alt_uom="_Test UOM 1", alt_uom_size=10)
		item.reload()
		self.assertEqual([(d.from_uom, d.from_qty, d.to_uom, d.to_qty) for d in item.uom_conversion_graph], [
			("Box", 1, "_Test UOM 1", 10),
		])

		change_uom(item.name, alt_uom="_Test UOM", alt_uom_size=10)
		item.reload()
		self.assertEqual([(d.from_uom, d.to_uom) for d in item.uom_conversion_graph], [("Box", "_Test UOM")])

	def test_uom_conversion(self):
		item = new_item(alt_uom="_Test UOM 1", alt_uom_size=5).insert()

		self.assertEqual(convert_item_uom_for(10, item.name, "_Test UOM", "_Test UOM 1"), 50)
		self.assertEqual(convert_item_uom_for(10, item.name, "_Test UOM", "_Test UOM 1", is_rate=True), 2)
		self.assertEqual(convert_item_uom_for(10, item.name, "_Test UOM 1", "_Test UOM"), 2)
		self.assertEqual(convert_item_uom_for(10, item.name, None, "_Test UOM 1"), 50)
		self.assertEqual(convert_item_uom_for(10, item.name, "_Test UOM 1", "Box", conversion_factor=2), 1)
		self.assertEqual(convert_item_uom_for(10, item.name, "_Test UOM 1", "_Test UOM 1"), 10)
		self.assertIsNone(convert_item_uom_for(10, item.name, "Box", "_Test UOM", null_if_not_convertible=True))
		self.assertIsNone(convert_item_uom_for(10, item.name, "_Test UOM", "Box", null_if_not_convertible=True))

		kg_item = new_item(stock_uom="Kg").insert()
		self.assertIn("Gram", get_convertible_item_uoms(kg_item.name))

	def test_end_of_life_and_stock_item(self):
		item = new_item(is_stock_item=0, end_of_life=add_days(nowdate(), -1)).insert()
		self.addCleanup(frappe.clear_document_cache, "Item", item.name)

		self.assertRaises(frappe.ValidationError, validate_end_of_life, item.name)
		self.assertRaises(frappe.ValidationError, validate_is_stock_item, item.name)
		validate_end_of_life(None)
		frappe.flags.ignore_item_disabled_check = True
		self.addCleanup(setattr, frappe.flags, "ignore_item_disabled_check", False)
		validate_end_of_life(item.name)
		frappe.flags.ignore_item_disabled_check = False

		frappe.db.set_value("Item", item.name, {"end_of_life": None, "disabled": 1})
		frappe.clear_document_cache("Item", item.name)
		with self.assertRaises(frappe.ValidationError) as error:
			validate_end_of_life(item.name)
		self.assertIn("is disabled", str(error.exception))

	def test_rename(self):
		item = new_item().insert()
		other = new_item(is_stock_item=0).insert()
		self.assertRaises(frappe.ValidationError, item.before_rename, item.name, "_Test Item Missing", merge=True)
		self.assertRaises(frappe.ValidationError, item.before_rename, item.name, other.name, merge=True)

		# Items named by their name get the new name
		item = new_item(item_code=None, item_name="_Test Item Rename Old", item_naming_by="Item Name").insert()

		tax = frappe.get_doc({
			"doctype": "Sales Taxes and Charges",
			"parent": "_Test Item Rename Order",
			"parenttype": "Sales Order",
			"parentfield": "taxes",
			"charge_type": "Actual",
			"description": "Tax",
			"item_wise_tax_detail": json.dumps({item.name: [10, 5]}),
		})
		tax.db_insert()

		rename_doc("Item", item.name, "_Test Item Rename New")
		self.assertEqual(frappe.db.get_value("Item", "_Test Item Rename New", ["item_code", "item_name"]), ("_Test Item Rename New",) * 2)
		self.assertEqual(json.loads(frappe.db.get_value("Sales Taxes and Charges", tax.name, "item_wise_tax_detail")), {
			"_Test Item Rename New": [10, 5],
		})

	def test_merge_with_stock_reconciliation(self):
		item = new_item().insert()
		records = [frappe._dict(parent="_Test Reconciliation", records=2)]
		with patch.object(frappe.db, "sql", return_value=records), patch("erpnext.stock.doctype.item.item._", side_effect=lambda message, *args, **kwargs: message) as translate:
			with self.assertRaises(frappe.ValidationError) as error:
				item.validate_duplicate_item_in_stock_reconciliation("_Test Old Item", item.name)

		self.assertIn("_Test Reconciliation", str(error.exception))
		translate.assert_any_call("The items {0} and {1} are present in the following {2} : <br>")
		translate.assert_any_call("Note: To merge the items, create a separate Stock Reconciliation for the old item {0}")

	def test_vehicle_item(self):
		item = new_item(is_vehicle=1, has_serial_no=1).insert()
		other = new_item(is_vehicle=1, has_serial_no=1).insert()
		for vehicle_name, item_code in [("_Test Item Vehicle", item.name), ("_Test Item Other Vehicle", other.name)]:
			frappe.get_doc({"doctype": "Vehicle", "name": vehicle_name, "item_code": item_code, "company": "_Test Company"}).db_insert()

		item.item_name = "_Test Item Vehicle Renamed"
		item.image = "/files/_test_item_vehicle.png"
		item.save()

		self.assertEqual(frappe.db.get_value("Vehicle", "_Test Item Vehicle", ["item_name", "image"]), (item.item_name, item.image))
		self.assertFalse(frappe.db.get_value("Vehicle", "_Test Item Other Vehicle", "image"))

	def test_description_goes_to_boms(self):
		item = new_item().insert()
		bom_item = frappe.get_doc({
			"doctype": "BOM Item", "parent": "_Test Item BOM", "parenttype": "BOM", "parentfield": "items",
			"item_code": item.name, "description": item.description,
		})
		bom_item.db_insert()

		item.description = "New description"
		item.save()
		self.assertEqual(frappe.db.get_value("BOM Item", bom_item.name, "description"), "New description")


def new_item(**values):
	item_code = f"_Test Item Validation {frappe.generate_hash(length=8)}"
	return frappe.get_doc({
		"doctype": "Item",
		"item_code": item_code,
		"item_name": item_code,
		"item_group": "Products",
		"stock_uom": "_Test UOM",
		"is_stock_item": 1,
		**values,
	})


def make_template():
	return new_item(has_variants=1, description="Template", attributes=[{"attribute": "Test Size"}]).insert()
