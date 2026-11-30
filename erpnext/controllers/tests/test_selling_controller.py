import frappe
from frappe.tests.utils import FrappeTestCase, change_settings

from erpnext.accounts.doctype.discount_rule.discount_rule import clear_discount_rule_cache
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.controllers.selling_controller import update_customer_name_from_master
from erpnext.selling.doctype.sales_order.sales_order import make_proforma_invoice
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

STOCK_ITEM = "_Test Selling Controller Stock Item"
SERVICE_ITEM = "_Test Selling Controller Service Item"
WAREHOUSE = "_Test Warehouse - _TC"
OTHER_WAREHOUSE = "_Test Warehouse 1 - _TC"
PRICE_LIST = "_Test Price List"


class TestSellingController(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(STOCK_ITEM, {"is_stock_item": 1})
		make_item(SERVICE_ITEM, {"is_stock_item": 0})

	def setUp(self):
		# The tests set their own price list rates, and the restriction is on by default
		self.enterContext(change_settings("Selling Settings", {"restrict_price_list_rate": 0}))
		# Discount Rules are cached, and the rollback doesn't clear the cache
		self.addCleanup(clear_discount_rule_cache)
		frappe.db.savepoint("before_test_selling_controller")
		self.addCleanup(frappe.db.rollback, save_point="before_test_selling_controller")

		make_stock_entry(item_code=STOCK_ITEM, target=WAREHOUSE, qty=100, basic_rate=60)

	def test_discount_rule(self):
		frappe.get_doc({
			"doctype": "Discount Rule",
			"discount_rule_name": "_Test Max Discount",
			"company": "_Test Company",
			"item_code": STOCK_ITEM,
			"max_discount": 10,
		}).insert()

		self.assertRaises(frappe.ValidationError, make_test_sales_order, [(STOCK_ITEM, 1, 100, 15)])
		so = make_test_sales_order([(STOCK_ITEM, 1, 100, 10)])

		# An additional discount on the order counts too
		so.additional_discount_percentage = 5
		self.assertRaises(frappe.ValidationError, so.save)

		# Other items aren't limited
		make_test_sales_order([(SERVICE_ITEM, 1, 100, 50)])

	def test_discount_rule_skips_pricing_rule_discount(self):
		frappe.get_doc({
			"doctype": "Discount Rule",
			"discount_rule_name": "_Test Max Discount",
			"company": "_Test Company",
			"item_code": STOCK_ITEM,
			"max_discount": 10,
		}).insert()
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
