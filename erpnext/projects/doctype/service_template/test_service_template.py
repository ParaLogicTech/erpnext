# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import json

import frappe
from frappe.tests import IntegrationTestCase

from erpnext.projects.doctype.service_template.service_template import (
	add_service_template_items,
	get_service_template_details,
	get_service_template_tasks,
	get_variant_item_codes,
	guess_service_template,
)
from erpnext.projects.doctype.task.test_task import make_service_template
from erpnext.stock.doctype.item.test_item import make_item

SERVICE_ITEM = "_Test Service Template Service"
STOCK_ITEM = "_Test Service Template Part"
OTHER_STOCK_ITEM = "_Test Service Template Other Part"
APPLIES_TO_ITEM = "_Test Service Template Model"


class TestServiceTemplate(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(SERVICE_ITEM, {"is_stock_item": 0})
		make_item(STOCK_ITEM, {"is_stock_item": 1})
		make_item(OTHER_STOCK_ITEM, {"is_stock_item": 1})
		make_item(APPLIES_TO_ITEM, {"is_stock_item": 1})

	def setUp(self):
		frappe.db.savepoint("before_test_service_template")
		self.addCleanup(frappe.db.rollback, save_point="before_test_service_template")

	def test_validations(self):
		template = make_service_template(
			do_not_save=True,
			sales_items=[{"applicable_item_code": SERVICE_ITEM, "applicable_qty": 1, "selection_group": "  Oil   Change "}],
			tasks=[{"subject": "Inspect", "expected_days": 0}],
		)
		template.insert()
		self.assertEqual(template.sales_items[0].selection_group, "Oil Change")
		self.assertEqual(template.tasks[0].expected_days, 1)

		frappe.db.set_value("Item", SERVICE_ITEM, "is_sales_item", 0)
		# Item caches outlive the rollback
		self.addCleanup(frappe.db.set_value, "Item", SERVICE_ITEM, "is_sales_item", 1)
		self.assertRaises(frappe.ValidationError, template.save)
		frappe.db.set_value("Item", SERVICE_ITEM, "is_sales_item", 1)

		for values in [
			{"consumable_items": [{"applicable_item_code": SERVICE_ITEM, "applicable_qty": 1}]},
			{"applicable_item_groups": [{"applicable_item_group": "_Test Item Group"}, {"applicable_item_group": "_Test Item Group"}]},
			{"next_service_template": template.name},
			{"due_after_delivery_date": -1},
			{"next_service_template": template.name, "next_due_after": -1},
			{"includes_service_warranty": 1},
		]:
			self.assertRaises(frappe.ValidationError, make_service_template, **values)

		# Without a next template, there's no due after
		self.assertEqual(make_service_template(next_due_after=6).next_due_after, 0)
		make_service_template(includes_service_warranty=1, warranty_validity=12)

	def test_service_template_details(self):
		template = make_service_template(includes_service_warranty=1, warranty_validity=12)
		self.assertEqual(get_service_template_details(None), {})
		self.assertEqual(get_service_template_details(template.name, json.dumps({})), {
			"service_template_name": template.service_template_name,
			"includes_service_warranty": 1,
		})

	def test_add_sales_items(self):
		frappe.get_doc({"doctype": "Customer Group", "customer_group_name": "_Test Service Template Customers", "parent_customer_group": "All Customer Groups"}).insert()
		customer = frappe.get_doc({
			"doctype": "Customer",
			"customer_name": "_Test Service Template Customer",
			"customer_group": "_Test Service Template Customers",
			"territory": "_Test Territory",
		}).insert().name

		template = make_service_template(sales_items=[
			{"applicable_item_code": SERVICE_ITEM, "applicable_qty": 1, "use_template_name": 1},
			{"applicable_item_code": STOCK_ITEM, "applicable_qty": 2, "applies_to_item": APPLIES_TO_ITEM},
			{"applicable_item_code": OTHER_STOCK_ITEM, "applicable_qty": 3, "applies_to_item": SERVICE_ITEM},
			{"applicable_item_code": STOCK_ITEM, "applicable_qty": 4, "applies_to_customer": customer},
			{"applicable_item_code": STOCK_ITEM, "applicable_qty": 5, "applies_to_customer_group": "_Test Service Template Customers"},
			{"applicable_item_code": STOCK_ITEM, "applicable_qty": 6, "applies_to_item_group": "_Test Item Group Desktops"},
		])

		def add_items(**args):
			target = frappe.new_doc("Sales Order")
			target.company = "_Test Company"
			target.append("items", {})
			target = add_service_template_items(target, template.name, postprocess=False, **args)
			return [(d.item_code, d.qty) for d in target.items]

		self.assertEqual(add_items(), [(SERVICE_ITEM, 1)])
		self.assertEqual(add_items(applies_to_item=APPLIES_TO_ITEM), [(SERVICE_ITEM, 1), (STOCK_ITEM, 2)])
		self.assertEqual(add_items(applies_to_customer=customer), [(SERVICE_ITEM, 1), (STOCK_ITEM, 4), (STOCK_ITEM, 5)])
		self.assertEqual(add_items(items_type="stock", applies_to_item=APPLIES_TO_ITEM), [(STOCK_ITEM, 2)])
		self.assertEqual(add_items(items_type="service", applies_to_item=APPLIES_TO_ITEM), [(SERVICE_ITEM, 1)])

		# The template's name and link on the rows
		target = frappe.new_doc("Sales Order")
		target = add_service_template_items(json.dumps(target.as_dict()), template.name, postprocess=False)
		self.assertEqual((target.items[0].item_name, target.items[0].service_template), (template.service_template_name, template.name))

		# Items already on the document can be skipped
		target.append("items", {"item_code": STOCK_ITEM, "qty": 1})
		target = add_service_template_items(target, template.name, applies_to_item=APPLIES_TO_ITEM, check_duplicate=1, postprocess=False)
		self.assertEqual([d.item_code for d in target.items], [SERVICE_ITEM, STOCK_ITEM])

		self.assertRaises(frappe.ValidationError, add_service_template_items, frappe.new_doc("Customer"), template.name)

	def test_selection_groups_and_item_groups(self):
		template = make_service_template(sales_items=[
			{"applicable_item_code": STOCK_ITEM, "applicable_qty": 1, "selection_group": "Filter", "applies_to_item": SERVICE_ITEM},
			{"applicable_item_code": OTHER_STOCK_ITEM, "applicable_qty": 1, "selection_group": "FILTER"},
			{"applicable_item_code": STOCK_ITEM, "applicable_qty": 2, "selection_group": "filter"},
		])

		target = frappe.new_doc("Sales Order")
		target = add_service_template_items(target, template.name, postprocess=False)
		self.assertEqual([(d.item_code, d.qty) for d in target.items], [(OTHER_STOCK_ITEM, 1)])

		# Only items of the item group asked for
		frappe.db.set_value("Item", OTHER_STOCK_ITEM, "item_group", "_Test Item Group Desktops")
		# Item caches outlive the rollback
		self.addCleanup(frappe.db.set_value, "Item", OTHER_STOCK_ITEM, "item_group", "Products")
		target = frappe.new_doc("Sales Order")
		target = add_service_template_items(target, template.name, item_group="Products", postprocess=False)
		self.assertEqual([(d.item_code, d.qty) for d in target.items], [(STOCK_ITEM, 2)])

	def test_variants(self):
		template_item = make_item("_Test Service Template Model Template", {"is_stock_item": 1}).name
		variant_item = make_item("_Test Service Template Model Variant", {"is_stock_item": 1}).name
		frappe.db.set_value("Item", template_item, "has_variants", 1)
		frappe.db.set_value("Item", variant_item, "variant_of", template_item)

		self.assertEqual(get_variant_item_codes(template_item), [variant_item])
		self.assertEqual(get_variant_item_codes(variant_item), [])
		self.assertEqual(get_variant_item_codes(None), [])

		template = make_service_template(applies_to_item=template_item, sales_items=[
			{"applicable_item_code": STOCK_ITEM, "applicable_qty": 1, "applies_to_item": template_item},
		])
		target = add_service_template_items(frappe.new_doc("Sales Order"), template.name, applies_to_item=variant_item, postprocess=False)
		self.assertEqual([d.item_code for d in target.items], [STOCK_ITEM])

		# The variant's own template first, else its template's
		category = template.service_template_category
		self.assertEqual(guess_service_template(category, variant_item), template.name)
		own = make_service_template(applies_to_item=variant_item)
		self.assertEqual(guess_service_template(category, variant_item), own.name)
		self.assertIsNone(guess_service_template(category, STOCK_ITEM))

	def test_consumables_and_applicable_items(self):
		template = make_service_template(
			consumable_items=[{"applicable_item_code": STOCK_ITEM, "applicable_qty": 3}],
			applicable_item_groups=[{"applicable_item_group": "Products"}],
		)

		# Stock documents get the consumables
		target = frappe.new_doc("Material Request")
		target = add_service_template_items(target, template.name, applies_to_item=APPLIES_TO_ITEM, postprocess=False)
		self.assertEqual([(d.item_code, d.qty) for d in target.items], [(STOCK_ITEM, 3)])

		# Sales documents get the item's applicable items of the template's groups
		item = frappe.get_doc("Item", APPLIES_TO_ITEM)
		item.append("applicable_items", {"applicable_item_code": OTHER_STOCK_ITEM, "applicable_qty": 2})
		item.save()
		self.addCleanup(frappe.clear_document_cache, "Item", APPLIES_TO_ITEM)

		target = add_service_template_items(frappe.new_doc("Sales Order"), template.name, applies_to_item=APPLIES_TO_ITEM, postprocess=False)
		self.assertEqual([(d.item_code, d.qty) for d in target.items], [(OTHER_STOCK_ITEM, 2)])
		target = add_service_template_items(frappe.new_doc("Sales Order"), template.name, applies_to_item=APPLIES_TO_ITEM,
			item_group="_Test Item Group Desktops", postprocess=False)
		self.assertEqual(target.items, [])

	def test_tasks(self):
		template = make_service_template(tasks=[
			{"subject": "Inspect", "description": "Look", "expected_time": 2, "expected_days": 1},
			{"subject": "Named", "use_template_name": 1, "use_template_description": 1, "expected_days": 2},
		])

		tasks = get_service_template_tasks(frappe._dict(), template.name)
		self.assertEqual([(d.subject, d.description, d.expected_time, d.expected_days, d.service_template) for d in tasks], [
			("Inspect", "Look", 2, 1, template.name),
			(template.service_template_name, None, 0, 2, template.name),
		])

		detail = frappe._dict({"name": "row-1", "service_template": template.name, "service_template_name": "Custom", "description": "Details"})
		tasks = get_service_template_tasks(frappe._dict(), template.name, service_template_detail=detail)
		self.assertEqual([(d.subject, d.description, d.service_template_detail) for d in tasks][1], ("Custom", "Details", "row-1"))
