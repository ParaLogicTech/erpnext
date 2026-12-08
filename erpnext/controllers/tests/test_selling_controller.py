import frappe
from crm.crm.doctype.sales_person.test_sales_person import make_sales_person
from frappe.tests.utils import FrappeTestCase, change_settings

from erpnext.accounts.doctype.discount_rule.discount_rule import clear_discount_rule_cache
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.controllers.selling_controller import (
	update_applies_to_details_from_master,
	update_customer_name_from_master,
)
from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note, make_proforma_invoice
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.setup.doctype.item_default_rule.item_default_rule import clear_item_default_rule_cache
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice
from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

STOCK_ITEM = "_Test Selling Controller Stock Item"
SERVICE_ITEM = "_Test Selling Controller Service Item"
UNVALUED_ITEM = "_Test Selling Controller Unvalued Item"
BUNDLE_ITEM = "_Test Selling Controller Bundle"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"
PRICE_LIST = "_Test Price List"


class TestSellingController(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(STOCK_ITEM, {"is_stock_item": 1})
		make_item(SERVICE_ITEM, {"is_stock_item": 0})
		make_item(UNVALUED_ITEM, {"is_stock_item": 1})
		make_item(BUNDLE_ITEM, {"is_stock_item": 0})
		make_product_bundle(BUNDLE_ITEM, [STOCK_ITEM], qty=2)

	def setUp(self):
		# The tests set their own price list rates, and the restriction is on by default
		self.enterContext(change_settings("Selling Settings", {"restrict_price_list_rate": 0}))
		# Discount Rules are cached, and the rollback doesn't clear the cache
		self.addCleanup(clear_discount_rule_cache)
		frappe.db.savepoint("before_test_selling_controller")
		self.addCleanup(frappe.db.rollback, save_point="before_test_selling_controller")

		make_stock_entry(item_code=STOCK_ITEM, target=WAREHOUSE, qty=100, basic_rate=60)

	def test_discount_rule(self):
		make_max_discount_rule(10)

		self.assertRaises(frappe.ValidationError, make_test_sales_order, [(STOCK_ITEM, 1, 100, 15)])
		so = make_test_sales_order([(STOCK_ITEM, 1, 100, 10)])

		# An additional discount on the order counts too
		so.additional_discount_percentage = 5
		self.assertRaises(frappe.ValidationError, so.save)

		# Other items aren't limited
		make_test_sales_order([(SERVICE_ITEM, 1, 100, 50)])

	def test_discount_rule_skips_pricing_rule_discount(self):
		make_max_discount_rule(10)
		frappe.get_doc({
			"doctype": "Pricing Rule",
			"title": "_Test Selling Controller Discount",
			"apply_on": "Item Code",
			"items": [{"item_code": STOCK_ITEM}],
			"selling": 1,
			"company": "_Test Company",
			"currency": "INR",
			"rate_or_discount": "Discount Percentage",
			"discount_percentage": 20,
		}).insert()

		so = make_test_sales_order([(STOCK_ITEM, 1, 100, None)])
		self.assertEqual(so.items[0].discount_percentage, 20)

	@change_settings("Selling Settings", {"validate_selling_price": 1})
	def test_selling_price_below_valuation_rate(self):
		self.assertRaises(frappe.ValidationError, make_test_sales_order, [(STOCK_ITEM, 1, 50, None)])
		make_test_sales_order([(STOCK_ITEM, 1, 70, None)])

		# Non-stock items and returns aren't validated
		make_test_sales_order([(SERVICE_ITEM, 1, 1, None)])

	@change_settings("Selling Settings", {"restrict_price_list_rate": 1})
	def test_restricted_price_list_rate(self):
		frappe.get_doc({"doctype": "Item Price", "item_code": STOCK_ITEM, "price_list": PRICE_LIST, "price_list_rate": 100}).insert()

		so = make_test_sales_order([(STOCK_ITEM, 1, 150, None)])
		self.assertEqual((so.items[0].price_list_rate, so.items[0].rate), (100, 100))

		# A role in the overrides may set its own price list rate
		settings = frappe.get_doc("Selling Settings")
		settings.append("restrict_price_list_rate_overrides", {"role": "System Manager"})
		settings.save()
		so = make_test_sales_order([(STOCK_ITEM, 1, 150, None)])
		self.assertEqual(so.items[0].price_list_rate, 150)

	@change_settings("Selling Settings", {"allow_multiple_items": 0})
	def test_duplicate_items(self):
		self.assertRaises(frappe.ValidationError, make_test_sales_order, [(STOCK_ITEM, 1, 100, None), (STOCK_ITEM, 2, 100, None)])
		self.assertRaises(frappe.ValidationError, make_test_sales_order, [(SERVICE_ITEM, 1, 100, None), (SERVICE_ITEM, 2, 100, None)])

		# A stock item in another warehouse is a different row
		so = make_test_sales_order([(STOCK_ITEM, 1, 100, None), (STOCK_ITEM, 2, 100, None)], save=False)
		so.items[1].warehouse = OTHER_WAREHOUSE
		so.insert()
		so.submit()

		# Proforma Invoices are checked too
		proforma = make_proforma_invoice(so.name)
		proforma.insert()
		proforma.append("items", frappe.copy_doc(proforma.items[0]))
		self.assertRaises(frappe.ValidationError, proforma.save)

	def test_set_rate_as_cost(self):
		si = create_sales_invoice(item_code=STOCK_ITEM, warehouse=WAREHOUSE, rate=100, update_stock=1, do_not_save=True)
		si.items[0].price_list_rate = 100
		si.set_rate_as_cost()
		row = si.items[0]
		self.assertEqual(row.rate, 60)
		self.assertEqual((row.discount_amount, row.discount_percentage), (40, 40))

		# Above the price list rate, the difference becomes a margin
		row.price_list_rate = 50
		si.set_rate_as_cost()
		self.assertEqual((row.margin_type, row.margin_rate_or_amount, row.discount_percentage), ("Amount", 10, 0))

	def test_update_customer_name_from_master(self):
		customer = frappe.get_doc({
			"doctype": "Customer",
			"customer_name": "_Test Selling Controller Customer",
			"customer_group": "_Test Customer Group",
			"territory": "_Test Territory",
		}).insert()

		so = make_sales_order(customer=customer.name, item_code=SERVICE_ITEM, qty=1, rate=100)
		frappe.db.set_value("Customer", customer.name, "customer_name", "_Test Renamed Customer")

		update_customer_name_from_master("Sales Order", so.name)
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "customer_name"), "_Test Renamed Customer")

		self.assertRaises(frappe.ValidationError, update_customer_name_from_master, "Customer", customer.name)
		draft = make_sales_order(customer=customer.name, item_code=SERVICE_ITEM, qty=1, rate=100, do_not_submit=True)
		self.assertRaises(frappe.ValidationError, update_customer_name_from_master, "Sales Order", draft.name)

	def test_discount_rule_against_previous_document(self):
		# The order was made before the rule
		so = make_test_sales_order([(STOCK_ITEM, 1, 100, 15)], save=False)
		so.additional_discount_percentage = 5
		so.insert()
		so.submit()
		make_max_discount_rule(10)

		# A Delivery Note may keep the order's discounts, but not raise them
		dn = make_delivery_note(so.name)
		dn.items[0].discount_percentage = 16
		self.assertRaises(frappe.ValidationError, dn.insert)

		dn = make_delivery_note(so.name)
		dn.additional_discount_percentage = 6
		self.assertRaises(frappe.ValidationError, dn.insert)

		dn = make_delivery_note(so.name)
		dn.insert()
		dn.submit()

		# The same goes for an invoice made from the Delivery Note
		si = make_sales_invoice(dn.name)
		si.items[0].discount_percentage = 16
		self.assertRaises(frappe.ValidationError, si.insert)
		si = make_sales_invoice(dn.name)
		si.insert()

		# Changing the customer checks the rule again
		si.bill_to = "_Test Customer 1"
		self.assertRaises(frappe.ValidationError, si.save)

	@change_settings("Selling Settings", {"restrict_price_list_rate": 1})
	def test_restricted_price_list_rate_from_previous_document(self):
		frappe.get_doc({"doctype": "Item Price", "item_code": STOCK_ITEM, "price_list": PRICE_LIST, "price_list_rate": 100}).insert()

		# An override for another item group doesn't apply
		settings = frappe.get_doc("Selling Settings")
		settings.append("restrict_price_list_rate_overrides", {"role": "System Manager", "item_group": "_Test Item Group Desktops"})
		settings.save()
		so = make_test_sales_order([(STOCK_ITEM, 1, 150, None)])
		self.assertEqual(so.items[0].price_list_rate, 100)

		settings.restrict_price_list_rate_overrides[0].item_group = "Products"
		settings.save()
		so = make_test_sales_order([(STOCK_ITEM, 1, 150, None)])
		self.assertEqual(so.items[0].price_list_rate, 150)
		so.submit()

		# Without the override, a Delivery Note keeps the order's price list rate
		settings.restrict_price_list_rate_overrides = []
		settings.save()
		dn = make_delivery_note(so.name)
		dn.insert()
		self.assertEqual(dn.items[0].price_list_rate, 150)

	@change_settings("Selling Settings", {"validate_selling_price": 1})
	def test_selling_price_uses_delivery_note_cost(self):
		dn = create_delivery_note(item_code=STOCK_ITEM, rate=70)
		# The valuation rate rises to about 130 after the delivery
		make_stock_entry(item_code=STOCK_ITEM, target=WAREHOUSE, qty=100, basic_rate=200)
		self.assertRaises(frappe.ValidationError, create_sales_invoice, item_code=STOCK_ITEM, rate=70, warehouse=WAREHOUSE)

		# An invoice for the Delivery Note is checked against the cost of the delivery
		si = make_sales_invoice(dn.name)
		si.insert()

		si.items[0].price_list_rate = 100
		si.set_rate_as_cost()
		self.assertEqual(si.items[0].rate, 60)

	@change_settings("Selling Settings", {"validate_selling_price": 1})
	def test_selling_price_uses_last_purchase_rate(self):
		# Without a valuation rate, the last purchase rate is used
		frappe.db.set_value("Item", UNVALUED_ITEM, "last_purchase_rate", 80)
		self.addCleanup(frappe.db.set_value, "Item", UNVALUED_ITEM, "last_purchase_rate", 0)
		self.assertRaises(frappe.ValidationError, make_test_sales_order, [(UNVALUED_ITEM, 1, 70, None)])
		make_test_sales_order([(UNVALUED_ITEM, 1, 90, None)])

		# Without either, the price isn't checked
		frappe.db.set_value("Item", UNVALUED_ITEM, "last_purchase_rate", 0)
		make_test_sales_order([(UNVALUED_ITEM, 1, 1, None)])

	@change_settings("Selling Settings", {"validate_selling_price": 0})
	def test_selling_price_min_margin(self):
		set_item_default_rule(self, validate_min_margin="Yes", min_margin=20)

		# A 20% margin on a valuation rate of 60 needs a rate of at least 75
		self.assertRaises(frappe.ValidationError, make_test_sales_order, [(STOCK_ITEM, 1, 70, None)])
		make_test_sales_order([(STOCK_ITEM, 1, 80, None)])

	@change_settings("Selling Settings", {"validate_selling_price": 1})
	def test_selling_price_of_product_bundle(self):
		# Two items valued at 60
		self.assertRaises(frappe.ValidationError, make_test_sales_order, [(BUNDLE_ITEM, 1, 100, None)])
		so = make_test_sales_order([(BUNDLE_ITEM, 1, 130, None)])

		# The bundled items follow a change in qty
		so.items[0].qty = 2
		so.items[0].rate = so.items[0].price_list_rate = 100
		self.assertRaises(frappe.ValidationError, so.save)

	def test_project_validation(self):
		project = frappe.get_doc({
			"doctype": "Project",
			"project_name": "_Test Selling Controller Project",
			"customer": "_Test Customer 1",
		}).insert()

		so = make_test_sales_order([(SERVICE_ITEM, 1, 100, None)], save=False)
		so.project = project.name
		self.assertRaisesRegex(frappe.ValidationError, "does not belong to", so.insert)

		frappe.db.set_value("Project", project.name, {"customer": None, "status": "Cancelled"})
		self.assertRaisesRegex(frappe.ValidationError, "is cancelled", so.insert)

	def test_target_warehouse(self):
		so = make_test_sales_order([(STOCK_ITEM, 1, 100, None)], save=False)
		so.items[0].target_warehouse = WAREHOUSE
		self.assertRaisesRegex(frappe.ValidationError, "can not be same", so.insert)

		set_item_default_rule(self, target_warehouse_validation="Mandatory")
		so.items[0].target_warehouse = None
		self.assertRaisesRegex(frappe.ValidationError, "must be set", so.insert)

		set_item_default_rule(self, target_warehouse_validation="Not Allowed")
		so.items[0].target_warehouse = OTHER_WAREHOUSE
		self.assertRaisesRegex(frappe.ValidationError, "must be not set", so.insert)

	def test_po_nos(self):
		orders = []
		for po_no in ("_Test PO 1", "_Test PO 2"):
			# Delivery Notes are for stock items
			so = make_test_sales_order([(STOCK_ITEM, 1, 100, None)], save=False)
			so.po_no = po_no
			so.insert()
			so.submit()
			orders.append(so)

		# A Delivery Note lists its orders' PO numbers
		dn = make_delivery_note(orders[0].name)
		dn = make_delivery_note(orders[1].name, target_doc=dn)
		dn.insert()
		self.assertEqual(sorted(dn.po_no.split(", ")), ["_Test PO 1", "_Test PO 2"])

		# A long list is cut short
		for so in orders:
			so.db_set("po_no", so.po_no + "x" * 100)
		dn.save()
		self.assertEqual(len(dn.po_no), 140)
		self.assertTrue(dn.po_no.endswith("..."))

		# The project's PO number comes first
		project = frappe.get_doc({
			"doctype": "Project",
			"project_name": "_Test Selling Controller Project",
			"po_no": "_Test Project PO",
		}).insert()
		dn.project = project.name
		dn.save()
		self.assertEqual(dn.po_no, "_Test Project PO")

	def test_debit_to_account(self):
		si = create_sales_invoice(item_code=SERVICE_ITEM, do_not_save=True)
		si.debit_to = "Sales - _TC"
		self.assertRaisesRegex(frappe.ValidationError, "Balance Sheet account", si.insert)

		si.debit_to = "Cash - _TC"
		self.assertRaisesRegex(frappe.ValidationError, "Receivable account", si.insert)

	def test_update_applies_to_details_from_master(self):
		so = make_test_sales_order([(SERVICE_ITEM, 1, 100, None)], save=False)
		so.applies_to_item = STOCK_ITEM
		so.insert()
		self.assertRaisesRegex(frappe.ValidationError, "not submitted", update_applies_to_details_from_master, "Sales Order", so.name)
		so.submit()

		frappe.db.set_value("Item", STOCK_ITEM, "item_name", "_Test Renamed Item")
		self.addCleanup(frappe.db.set_value, "Item", STOCK_ITEM, "item_name", STOCK_ITEM)
		update_applies_to_details_from_master("Sales Order", so.name)
		self.assertEqual(frappe.db.get_value("Sales Order", so.name, "applies_to_item_name"), "_Test Renamed Item")

		self.assertRaisesRegex(frappe.ValidationError, "not allowed", update_applies_to_details_from_master, "Item", STOCK_ITEM)

	def test_reset_sales_team(self):
		project = frappe.get_doc({"doctype": "Project", "project_name": "_Test Selling Controller Project"}).insert()
		old_sales_person = make_sales_person().name
		new_sales_person = make_sales_person().name

		orders = []
		for sales_team in ([], [{"sales_person": old_sales_person, "allocated_percentage": 100}]):
			so = make_test_sales_order([(SERVICE_ITEM, 1, 100, None)], save=False)
			so.project = project.name
			so.set("sales_team", sales_team)
			so.insert()
			orders.append(so)

		# Each order gets the project's sales person alone
		project.sales_person = new_sales_person
		project.reassign_sales_person_in_sales_transactions()
		for so in orders:
			so.reload()
			self.assertEqual([(d.sales_person, d.allocated_percentage) for d in so.sales_team], [(new_sales_person, 100)])


def make_test_sales_order(items, save=True):
	so = make_sales_order(item_list=[{
		"item_code": item_code,
		"qty": qty,
		"rate": rate,
		"price_list_rate": rate,
		"discount_percentage": discount_percentage,
		"warehouse": WAREHOUSE,
	} for item_code, qty, rate, discount_percentage in items], selling_price_list=PRICE_LIST, do_not_save=True)

	if save:
		so.insert()
	return so


def make_max_discount_rule(max_discount):
	return frappe.get_doc({
		"doctype": "Discount Rule",
		"discount_rule_name": "_Test Max Discount",
		"company": "_Test Company",
		"item_code": STOCK_ITEM,
		"max_discount": max_discount,
	}).insert()


def set_item_default_rule(test, **values):
	# make_item gives each item a rule for the company
	rule = frappe.get_doc("Item Default Rule", {"item_code": STOCK_ITEM, "company": "_Test Company"})
	rule.update(values)
	rule.save()

	# Rules and their values are cached, and the rollback doesn't clear the caches
	clear_item_default_rule_local_cache()
	test.addCleanup(clear_item_default_rule_local_cache)
	test.addCleanup(clear_item_default_rule_cache)
	test.addCleanup(frappe.clear_document_cache, "Item Default Rule", rule.name)


def clear_item_default_rule_local_cache():
	for namespace in ("get_item_default_rules_for_filters", "get_item_default_rule_values_for_filters"):
		frappe.local.cache.pop(namespace, None)
