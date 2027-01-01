import json

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, add_months, getdate, nowdate

from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.selling.doctype.product_bundle.test_product_bundle import make_product_bundle
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.item.test_item import create_item_default_rule, make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.stock.get_item_details import (
	apply_price_list,
	calculate_service_end_date,
	get_applies_to_details,
	get_avg_monthly_sales,
	get_batch_qty_and_serial_no,
	get_bin_details,
	get_bin_details_and_serial_nos,
	get_bin_details_for_form,
	get_conversion_factor,
	get_default_bom,
	get_in_transit_qty,
	get_item_code,
	get_item_defaults_info,
	get_item_details,
	get_item_details_for_form,
	get_item_packaging_details,
	get_item_price,
	get_last_billed_rate,
	get_multilple_bin_details,
	get_multiple_item_tax_maps,
	get_multiple_weights_per_unit,
	get_product_bundle_valuation_rate,
	get_serial_no,
	get_serial_no_for_form,
	get_serial_nos_by_fifo,
	get_skip_delivery_note,
	get_weight_per_unit,
	process_args,
	scan_barcode,
)
from erpnext.tests.utils import get_user_with_roles, get_user_without_roles

test_dependencies = ["Project"]

COMPANY = "_Test Company"
WAREHOUSE = "_Test Warehouse - _TC"
ITEM = "_Test Item Details Item"
PRICE_LIST = "_Test Price List"


class TestGetItemDetails(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(ITEM, {"is_stock_item": 1, "stock_uom": "Nos"})

	def setUp(self):
		# Tests change the item, and the Item cache outlives the rollback
		self.addCleanup(frappe.clear_document_cache, "Item", ITEM)
		frappe.db.savepoint("before_test_get_item_details")
		self.addCleanup(frappe.db.rollback, save_point="before_test_get_item_details")

	def test_skip_delivery_note_for_each_bundle(self):
		# A bundle's item group row filled with a service item, next to another bundle with a stock item
		make_item("_Test Item Details Service", {"is_stock_item": 0})
		bundle = make_item("_Test Item Details Service Bundle", {"is_stock_item": 0})
		frappe.get_doc({"doctype": "Product Bundle", "new_item_code": bundle.name, "items": [
			{"type": "Item Group", "item_group": "_Test Item Group", "qty": 1},
		]}).insert()
		doc = frappe._dict(bundled_items=[
			frappe._dict(parent_detail_docname="row1", type="Item Group", item_code="_Test Item Details Service"),
			frappe._dict(parent_detail_docname="row2", type="Item Group", item_code=ITEM),
		])

		self.assertEqual(get_skip_delivery_note(bundle, doc=doc, row_name="row1"), 1)
		self.assertEqual(get_skip_delivery_note(bundle, doc=doc, row_name="row2"), 0)

	def test_item_code_from_barcode_and_serial_no(self):
		item = frappe.get_doc("Item", ITEM)
		item.append("barcodes", {"barcode": "ITEM-DETAILS-1"})
		item.save()
		serial_no = make_serial_no_item()[1][0]

		self.assertEqual(get_item_code(barcode="ITEM-DETAILS-1"), ITEM)
		self.assertEqual(get_item_code(serial_no=serial_no), "_Test Item Details Serial Item")
		self.assertIsNone(get_item_code())

		args = process_args(json.dumps({"barcode": "ITEM-DETAILS-1", "quotation_to": "Customer", "party_name": "_Test Customer"}))
		self.assertEqual((args.item_code, args.customer, args.selling_or_buying), (ITEM, "_Test Customer", "selling"))
		self.assertEqual(process_args({"serial_no": serial_no, "buying_price_list": PRICE_LIST}).price_list, PRICE_LIST)

	def test_scan_barcode(self):
		item = frappe.get_doc("Item", ITEM)
		item.append("barcodes", {"barcode": "ITEM-DETAILS-SCAN", "uom": "Nos"})
		item.save()
		serial_item, serial_nos = make_serial_no_item()
		batch = frappe.get_doc({"doctype": "Batch", "item": "_Test Item Details Batch Item", "batch_id": "ITEM-DETAILS-BATCH"})
		make_item("_Test Item Details Batch Item", {"is_stock_item": 1, "has_batch_no": 1})
		batch.insert()

		self.addCleanup(frappe.cache.delete_keys, "erpnext:barcode_scan:")
		self.assertEqual(scan_barcode("ITEM-DETAILS-SCAN"), {
			"barcode": "ITEM-DETAILS-SCAN", "item_code": ITEM, "uom": "Nos", "has_batch_no": 0, "has_serial_no": 0,
		})
		self.assertEqual(scan_barcode(serial_nos[0])["item_code"], serial_item)
		self.assertEqual(scan_barcode(serial_nos[0])["has_serial_no"], 1)
		self.assertEqual(scan_barcode("ITEM-DETAILS-BATCH")["item_code"], "_Test Item Details Batch Item")
		self.assertEqual(scan_barcode("ITEM-DETAILS-NOTHING"), {})

	def test_scan_packing_slip(self):
		from erpnext.stock.doctype.packing_slip.test_packing_slip import (
			PACKED_ITEM,
			PACKING_MATERIAL,
			SOURCE_WAREHOUSE,
			create_packing_slip,
			make_test_packing_items,
		)

		make_test_packing_items()
		make_stock_entry(item_code=PACKED_ITEM, target=SOURCE_WAREHOUSE, qty=5, basic_rate=10)
		make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=5, basic_rate=1)
		packing_slip = create_packing_slip(qty=1)

		self.addCleanup(frappe.cache.delete_keys, "erpnext:barcode_scan:")
		self.assertEqual(scan_barcode(packing_slip.name), {"packing_slip": packing_slip.name})

	def test_multiple_item_tax_maps(self):
		template = frappe.get_doc({
			"doctype": "Item Tax Template",
			"title": "_Test Item Details Tax",
			"company": COMPANY,
			"taxes": [
				{"tax_type": "VAT 4% - _TC", "tax_rate": 4},
				{"tax_type": "VAT 5% - _TC", "tax_rate": 5, "valid_from": "2030-01-01"},
				{"tax_type": "VAT 4% - _TC", "tax_rate": 6, "valid_from": "2020-01-01"},
			],
		}).insert()

		args = {
			"company": COMPANY,
			"doctype": "Sales Invoice",
			"name": "new-sales-invoice-1",
			"transaction_date": "2025-01-01",
			"items": [{"name": "row-1", "item_code": ITEM, "item_tax_template": template.name}],
		}

		# Rates valid on the transaction date, the latest one winning
		out = get_multiple_item_tax_maps(json.dumps(args))
		self.assertEqual(json.loads(out["row-1"]["item_tax_rate"]), {"VAT 4% - _TC": 6})

		out = get_multiple_item_tax_maps(json.dumps({**args, "transaction_date": "2030-06-01"}), as_json=0)
		self.assertEqual(out["row-1"]["item_tax_rate"], {"VAT 4% - _TC": 6, "VAT 5% - _TC": 5})

		# The item's template is looked up again: this item has none
		out = get_multiple_item_tax_maps(args, with_item_tax_template=1)
		self.assertEqual((out["row-1"]["item_tax_template"], out["row-1"]["item_tax_rate"]), (None, "{}"))

		# Accounts of another company are left out
		out = get_multiple_item_tax_maps({**args, "company": "_Test Company 1"}, with_item_tax_template=0, as_json=0)
		self.assertEqual(out["row-1"]["item_tax_rate"], {})

	def test_item_tax_template_from_item(self):
		def make_template(title, account):
			return frappe.get_doc({
				"doctype": "Item Tax Template",
				"title": title,
				"taxes": [{"tax_type": account, "tax_rate": 7}],
			}).insert().name

		def get_template(**kwargs):
			args = {
				"company": COMPANY,
				"doctype": "Sales Invoice",
				"name": "new-sales-invoice-1",
				"transaction_date": "2025-01-01",
				"items": [{"name": "row-1", "item_code": item.name}],
				**kwargs,
			}
			return get_multiple_item_tax_maps(args, with_item_tax_template=1, as_json=0)["row-1"]

		item = make_item("_Test Item Details Taxed Item", {"is_stock_item": 0})
		item_template = make_template("_Test Item Details Item Tax", "VAT 4% - _TC")
		rule_template = make_template("_Test Item Details Rule Tax", "VAT 5% - _TC")
		category_template = make_template("_Test Item Details Category Tax", "VAT 5% - _TC")
		tariff_template = make_template("_Test Item Details Tariff Tax", "VAT 5% - _TC")
		create_item_default_rule(item.name, COMPANY, taxes=[
			{"item_tax_template": rule_template},
			{"item_tax_template": category_template, "tax_category": "_Test Tax Category 1"},
		])
		tariff_number = frappe.get_doc({
			"doctype": "Customs Tariff Number",
			"tariff_number": "_Test Item Details Tariff",
			"description": "_Test Item Details Tariff",
			"taxes": [{"item_tax_template": tariff_template}],
		}).insert().name

		self.assertEqual(get_template().item_tax_template, rule_template)
		self.assertEqual(get_template(customs_tariff_number=tariff_number).item_tax_template, tariff_template)

		item.item_tax_template = item_template
		item.save()

		# The item's template comes before the tariff number and the rules
		self.assertEqual(get_template(), {"item_tax_template": item_template, "item_tax_rate": {"VAT 4% - _TC": 7}})
		self.assertEqual(get_template(customs_tariff_number=tariff_number).item_tax_template, item_template)

		# A tax category leaves it to the rules
		self.assertEqual(get_template(tax_category="_Test Tax Category 1").item_tax_template, category_template)
		self.assertIsNone(get_template(tax_category="_Test Tax Category 2").item_tax_template)

		# So does a template without accounts of the company
		other_company_account = frappe.db.get_value("Account",
			{"company": "_Test Company 1", "account_type": "Tax", "is_group": 0})
		item.item_tax_template = make_template("_Test Item Details Other Company Tax", other_company_account)
		item.save()
		self.assertEqual(get_template().item_tax_template, rule_template)

	def test_item_defaults_info(self):
		self.assertEqual(get_item_defaults_info({}, [{"name": "row-1", "item_code": ITEM}]), {})

		items = json.dumps([{"name": "row-1", "item_code": ITEM}, {"name": "row-2"}])
		args = json.dumps({"doctype": "Sales Invoice", "company": COMPANY})
		out = get_item_defaults_info(args, items)
		self.assertEqual(list(out), ["row-1"])
		self.assertEqual(out["row-1"]["income_account"], frappe.db.get_value("Company", COMPANY, "default_income_account"))
		self.assertIn("warehouse", out["row-1"])
		self.assertNotIn("warehouse", get_item_defaults_info(args, items, set_warehouse=0)["row-1"])

	def test_brand_manager(self):
		self.addCleanup(frappe.clear_document_cache, "Brand", "_Test Brand")
		item = make_item("_Test Item Details Brand Item", {"brand": "_Test Brand"})
		brand = frappe.get_doc("Brand", "_Test Brand")
		brand.brand_manager = "_Test Sales Person"
		brand.save()

		so = make_sales_order(item_code=item.name, do_not_submit=True)
		self.assertEqual(so.items[0].brand_manager, "_Test Sales Person")
		submitted = make_sales_order(item_code=item.name)

		# A changed or removed manager reaches drafts on save, not submitted documents
		for brand_manager in ("_Test Sales Person 1", None):
			brand.brand_manager = brand_manager
			brand.save()
			so.save()
			self.assertEqual(so.items[0].brand_manager or None, brand_manager)
		submitted.reload()
		self.assertEqual(submitted.items[0].brand_manager, "_Test Sales Person")

	def test_service_end_date(self):
		item = make_item("_Test Item Details Deferred Item", {
			"is_stock_item": 0,
			"enable_deferred_revenue": 1,
			"no_of_months": 6,
			"enable_deferred_expense": 0,
			"no_of_months_exp": 3,
		})
		frappe.db.set_value("Company", COMPANY, {
			"default_deferred_revenue_account": "_Test Account Excise Duty - _TC",
			"default_deferred_expense_account": "_Test Account Shipping Charges - _TC",
		})

		out = calculate_service_end_date({"item_code": item.name, "doctype": "Sales Invoice", "company": COMPANY, "service_start_date": "2030-01-15"})
		self.assertEqual(out, {
			"service_start_date": "2030-01-15",
			"service_end_date": "2030-07-15",
			"enable_deferred_revenue": 1,
			"deferred_revenue_account": "_Test Account Excise Duty - _TC",
		})

		# Purchases use the expense settings, and no account when it's off
		out = calculate_service_end_date({"item_code": item.name, "parenttype": "Purchase Invoice", "company": COMPANY, "transaction_date": "2030-01-15"}, item=item)
		self.assertEqual((getdate(out.service_end_date), out.deferred_expense_account), (getdate("2030-04-15"), None))

	def test_conversion_factor(self):
		box = make_item("_Test Item Details Box Item", {"stock_uom": "Nos"})
		box.append("uom_conversion_graph", {"from_uom": "Box", "from_qty": 1, "to_uom": "Nos", "to_qty": 12})
		box.save()

		self.assertEqual(get_conversion_factor(box.name, "Box"), {"conversion_factor": 12, "not_convertible": 0})
		self.assertEqual(get_conversion_factor(box, "Nos").conversion_factor, 1)
		self.assertEqual(get_conversion_factor(box.name, "Kg"), {"conversion_factor": 1, "not_convertible": 1})

		# Through a global conversion from one of the item's UOMs
		gram = make_item("_Test Item Details Gram Item", {"stock_uom": "Gram"})
		self.assertEqual(get_conversion_factor(gram.name, "Kg").conversion_factor, 1000)

		# A variant without the UOM takes the template's factor
		variant = make_item("_Test Item Details Box Variant", {"stock_uom": "Nos"})
		frappe.db.set_value("Item", variant.name, "variant_of", box.name)
		# Item caches outlive the rollback
		self.addCleanup(frappe.db.set_value, "Item", variant.name, "variant_of", None)
		self.assertEqual(get_conversion_factor(variant.name, "Box").conversion_factor, 12)

	def test_weight_per_unit(self):
		item = make_item("_Test Item Details Weight Item", {"stock_uom": "Nos", "net_weight_per_unit": 2, "weight_uom": "Kg"})
		kg_item = make_item("_Test Item Details Kg Item", {"stock_uom": "Kg"})

		self.assertEqual(get_weight_per_unit(item.name), 2)
		self.assertEqual(get_weight_per_unit(item.name, "Gram"), 2000)
		self.assertEqual(get_multiple_weights_per_unit(item.name, json.dumps(["net_weight_per_unit", "tare_weight_per_unit"])), {
			"net_weight_per_unit": 2, "tare_weight_per_unit": 0,
		})
		self.assertRaises(frappe.ValidationError, get_weight_per_unit, item.name, weight_field="volume")

		# An item sold by weight weighs its conversion
		self.assertEqual(get_weight_per_unit(kg_item.name, "Gram"), 1000)
		self.assertEqual(get_weight_per_unit(kg_item.name, "Gram", weight_field="tare_weight_per_unit"), 0)

	def test_packaging_details(self):
		from erpnext.stock.doctype.packing_slip.test_packing_slip import make_package_type, make_test_packing_items

		make_test_packing_items()
		carton = make_package_type("_Test Packing Slip Box", material_qty=1).name
		pallet = make_package_type("_Test Packing Slip Pallet", material_qty=10).name
		other = make_package_type("_Test Item Details Carton", material_qty=2).name
		item = frappe.get_doc("Item", ITEM)
		item.append("package_types", {"carton_type": carton, "qty_per_carton": 12, "pallet_type": pallet, "carton_per_pallet": 4})
		item.append("package_types", {"carton_type": other, "qty_per_carton": 6})
		item.save()

		frappe.db.set_value("Package Type", other, "total_tare_weight", 2)
		frappe.db.set_value("Package Type", pallet, "total_tare_weight", 5)
		# Package Type caches outlive the rollback
		self.addCleanup(frappe.clear_document_cache, "Package Type", other)
		self.addCleanup(frappe.clear_document_cache, "Package Type", pallet)

		out = get_item_packaging_details(ITEM, weight_uom="Gram")
		self.assertEqual((out.carton_type, out.qty_per_carton, out.pallet_type, out.carton_per_pallet), (carton, 12, pallet, 4))
		self.assertEqual(out.tare_weight_per_pallet, 5000)

		out = get_item_packaging_details(ITEM, carton_type=other)
		self.assertEqual((out.qty_per_carton, out.tare_weight_per_carton, out.tare_weight_per_pallet), (6, 2, 0))

		# Without a default, an unknown carton type gives nothing
		out = get_item_packaging_details(ITEM, carton_type="_Test Unknown Carton", get_default=0)
		self.assertEqual((out.qty_per_carton, out.tare_weight_per_carton), (0, 0))
		self.assertEqual(get_item_packaging_details(None).qty_per_carton, 0)

	def test_item_price(self):
		def add_price(rate, **args):
			return frappe.get_doc({"doctype": "Item Price", "item_code": ITEM, "price_list": PRICE_LIST, "price_list_rate": rate, **args}).insert()

		add_price(100)
		add_price(90, customer="_Test Customer")
		add_price(80, supplier="_Test Supplier")
		add_price(110, valid_from="2030-01-01")
		add_price(120, uom="Box")

		def rate(**args):
			price = get_item_price(frappe._dict({"price_list": PRICE_LIST, "uom": "Nos", **args}), ITEM)
			return price.price_list_rate if price else None

		self.assertIsNone(get_item_price({}, ITEM))
		self.assertEqual(rate(transaction_date="2025-01-01"), 100)
		self.assertEqual(rate(customer="_Test Customer"), 90)
		self.assertEqual(rate(supplier="_Test Supplier"), 80)
		self.assertEqual(rate(transaction_date="2030-06-01"), 110)
		# The next price, in exactly the same UOM
		self.assertEqual(rate(transaction_date="2025-01-01", period="future", uom=""), 110)

		# A price in another UOM is used only if the item converts to it
		self.assertEqual(rate(uom="Kg", transaction_date="2025-01-01"), 100)
		frappe.db.sql("delete from `tabItem Price` where item_code = %s and ifnull(uom, '') = ''", ITEM)
		self.assertIsNone(rate(uom="Kg", transaction_date="2025-01-01"))
		item = frappe.get_doc("Item", ITEM)
		item.append("uom_conversion_graph", {"from_uom": "Box", "from_qty": 1, "to_uom": "Nos", "to_qty": 12})
		item.save()
		self.assertEqual(rate(uom="Kg", transaction_date="2025-01-01"), 120)

	def test_apply_price_list(self):
		frappe.get_doc({"doctype": "Item Price", "item_code": ITEM, "price_list": PRICE_LIST, "price_list_rate": 100}).insert()
		args = {
			"doctype": "Sales Order",
			"name": "new-sales-order-1",
			"company": COMPANY,
			"customer": "_Test Customer",
			"currency": "INR",
			"conversion_rate": 1,
			"selling_price_list": PRICE_LIST,
			"price_list": PRICE_LIST,
			"transaction_date": nowdate(),
			"items": [{"doctype": "Sales Order Item", "name": "row-1", "item_code": ITEM, "qty": 1, "uom": "Nos", "conversion_factor": 1, "price_list_rate": 0}],
		}

		out = apply_price_list(json.dumps(args))
		self.assertEqual((out["parent"].price_list_currency, out["parent"].plc_conversion_rate), ("INR", 1))
		self.assertEqual(out["children"][0].price_list_rate, 100)

		doc = apply_price_list(args, as_doc=True)
		self.assertEqual(doc["items"][0]["price_list_rate"], 100)
		self.assertEqual((doc.price_list_currency, doc.plc_conversion_rate), ("INR", 1))

		# Without a price list, only the parent is empty
		self.assertEqual(apply_price_list({"doctype": "Sales Order", "company": COMPANY})["parent"], {})

		frappe.db.set_value("Price List", PRICE_LIST, "enabled", 0)
		self.addCleanup(frappe.db.set_value, "Price List", PRICE_LIST, "enabled", 1)
		self.assertRaises(frappe.ValidationError, apply_price_list, args)

	def test_default_bom(self):
		self.assertIsNone(get_default_bom(None))
		self.assertEqual(get_default_bom("_Test FG Item"), frappe.db.get_value("BOM", {"item": "_Test FG Item", "is_active": 1, "is_default": 1}))

		# A variant uses the template's, and a project's falls back to any
		variant = make_item("_Test Item Details BOM Variant", {"is_stock_item": 1})
		frappe.db.set_value("Item", variant.name, "variant_of", "_Test FG Item")
		self.assertEqual(get_default_bom(variant.name), get_default_bom("_Test FG Item"))
		self.assertEqual(get_default_bom("_Test FG Item", project="_Test Project"), get_default_bom("_Test FG Item"))

	def test_product_bundle_valuation_rate(self):
		make_item("_Test Item Details Bundle", {"is_stock_item": 0})
		make_item("_Test Item Details Component", {"is_stock_item": 1})
		make_product_bundle("_Test Item Details Bundle", [ITEM, "_Test Item Details Component"], qty=2)
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=1, basic_rate=10)
		make_stock_entry(item_code="_Test Item Details Component", target=WAREHOUSE, qty=1, basic_rate=5)

		args = frappe._dict()
		self.assertEqual(get_product_bundle_valuation_rate("_Test Item Details Bundle", WAREHOUSE, 1, args), 30)
		self.assertEqual(get_product_bundle_valuation_rate(ITEM, WAREHOUSE, 1, args), 0)
		self.assertEqual(get_product_bundle_valuation_rate(None, WAREHOUSE, 1, args), 0)

		# A bundled row's own warehouse
		doc = frappe._dict({"bundled_items": [frappe._dict({
			"parent_detail_docname": "row-1", "item_code": ITEM, "warehouse": "_Test Warehouse 1 - _TC",
		})]})
		args.child_docname = "row-1"
		self.assertEqual(get_product_bundle_valuation_rate("_Test Item Details Bundle", WAREHOUSE, 1, args, doc=doc), 10)

	@change_settings("Stock Settings", {"automatically_set_serial_nos_based_on_fifo": 1})
	def test_serial_nos_by_fifo(self):
		item, serial_nos = make_serial_no_item(qty=3)

		self.assertEqual(get_serial_no(json.dumps({"item_code": item, "warehouse": WAREHOUSE, "stock_qty": 2})), "\n".join(serial_nos[:2]))
		self.assertEqual(get_serial_no(json.dumps({"doctype": "Sales Invoice", "item_code": item})), "")
		self.assertEqual(get_serial_no(frappe._dict({"item_code": item}), serial_nos="POS-SERIAL"), "POS-SERIAL")

		out = get_bin_details_and_serial_nos(item, WAREHOUSE, stock_qty=1, doctype="Delivery Note")
		self.assertEqual((out.actual_qty, out.serial_no), (3, serial_nos[0]))
		self.assertEqual(get_multilple_bin_details(json.dumps([item, item]), WAREHOUSE, doctype="Delivery Note")[item]
			.actual_qty, 3)

		# reserved: first for its customer and order, never for others, last without a customer
		frappe.db.set_value("Serial No", serial_nos[0], {
			"is_reserved": 1, "reserved_customer": "_Test Customer 1", "sales_order": "_Test Reserved Order",
		})
		args = frappe._dict({"item_code": item, "warehouse": WAREHOUSE, "stock_qty": 3})
		self.assertEqual(get_serial_nos_by_fifo(args), "\n".join(serial_nos[1:] + serial_nos[:1]))
		self.assertEqual(get_serial_nos_by_fifo(args, customer="_Test Customer"), "\n".join(serial_nos[1:]))
		self.assertEqual(get_serial_nos_by_fifo(args, sales_order="_Test Other Order", customer="_Test Customer 1"),
			"\n".join(serial_nos[1:]))
		self.assertEqual(get_serial_nos_by_fifo(args, sales_order="_Test Reserved Order", customer="_Test Customer 1"),
			"\n".join(serial_nos))

		# the order's own before the customer's older ones
		frappe.db.set_value("Serial No", serial_nos[0], "sales_order", None)
		frappe.db.set_value("Serial No", serial_nos[1], {
			"is_reserved": 1, "reserved_customer": "_Test Customer 1", "sales_order": "_Test Reserved Order",
		})
		self.assertEqual(get_serial_nos_by_fifo(args, sales_order="_Test Reserved Order", customer="_Test Customer 1"),
			"\n".join([serial_nos[1], serial_nos[0], serial_nos[2]]))

	@change_settings("Stock Settings", {"automatically_set_serial_nos_based_on_fifo": 1})
	def test_serial_nos_by_batch(self):
		item = make_item("_Test Item Details Batch Serial Item", {
			"is_stock_item": 1, "has_batch_no": 1, "create_new_batch": 1, "has_serial_no": 1, "serial_no_series": "IDBS-.#####",
		}).name
		row = make_stock_entry(item_code=item, target=WAREHOUSE, qty=2, basic_rate=10).items[0]
		serial_nos = row.serial_no.split("\n")

		out = get_batch_qty_and_serial_no(row.batch_no, WAREHOUSE, item, 2, doctype="Delivery Note")
		self.assertEqual((out.actual_batch_qty, out.serial_no), (2, "\n".join(serial_nos)))
		self.assertNotIn("serial_no", get_batch_qty_and_serial_no(row.batch_no, WAREHOUSE, item, 3, doctype="Delivery Note"))

		out = get_bin_details_and_serial_nos(item, WAREHOUSE, stock_qty=1, batch_no=row.batch_no, doctype="Delivery Note")
		self.assertEqual((out.actual_batch_qty, out.serial_no), (2, serial_nos[0]))

	@change_settings("Stock Settings", {"automatically_set_serial_nos_based_on_fifo": 1})
	def test_serial_no_lookups_check_the_form(self):
		self.addCleanup(frappe.set_user, "Administrator")
		item = make_serial_no_item()[0]
		serial_no = get_serial_no(frappe._dict({"item_code": item, "warehouse": WAREHOUSE, "stock_qty": 1}))
		stock_user = get_user_with_roles("test_item_details_stock_user@example.com", "Stock User")
		user_without_roles = get_user_without_roles()

		self.assertEqual(get_serial_no_for_form(item, WAREHOUSE, 1), serial_no)
		self.assertRaises(frappe.PermissionError, get_bin_details_and_serial_nos, item, WAREHOUSE, stock_qty=1)

		frappe.set_user(user_without_roles)
		self.assertRaises(frappe.PermissionError, get_serial_no_for_form, item, WAREHOUSE, 1)
		self.assertRaises(frappe.PermissionError, get_bin_details_and_serial_nos, item, WAREHOUSE, stock_qty=1,
			doctype="Delivery Note")
		self.assertRaises(frappe.PermissionError, get_batch_qty_and_serial_no, "_Test Batch", WAREHOUSE, item, 1,
			doctype="Delivery Note")

		frappe.set_user(stock_user)
		self.assertEqual(get_serial_no_for_form(item, WAREHOUSE, 1), serial_no)
		out = get_bin_details_and_serial_nos(item, WAREHOUSE, stock_qty=1, doctype="Delivery Note")
		self.assertEqual(out.serial_no, serial_no)
		# the settings are restored as Administrator
		frappe.set_user("Administrator")

	def test_sales_and_purchase_history(self):
		self.assertEqual((get_last_billed_rate(None, "_Test Customer"), get_in_transit_qty(None), get_avg_monthly_sales(None)), (0, 0, 0))

		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=10, basic_rate=10)
		create_sales_invoice(item_code=ITEM, qty=6, rate=90, posting_date=add_months(nowdate(), -1), set_posting_time=1)
		create_sales_invoice(item_code=ITEM, qty=6, rate=80)

		self.assertEqual(get_last_billed_rate(ITEM, "_Test Customer"), 80)
		self.assertEqual(get_last_billed_rate(ITEM, "_Test Customer", company="_Test Company 1"), 0)
		self.assertEqual(get_avg_monthly_sales(ITEM, company=COMPANY), 1)
		self.assertEqual(get_avg_monthly_sales(ITEM, transaction_date=add_days(nowdate(), -10)), 0.5)

		po = frappe.get_doc({
			"doctype": "Purchase Order",
			"company": COMPANY,
			"supplier": "_Test Supplier",
			"schedule_date": nowdate(),
			"items": [{"item_code": ITEM, "qty": 5, "rate": 10, "warehouse": WAREHOUSE, "schedule_date": nowdate()}],
		}).insert()
		self.assertEqual(get_in_transit_qty(ITEM), 0)
		po.submit()
		self.assertEqual(get_in_transit_qty(ITEM, company=COMPANY), 5)

	def test_applies_to_details(self):
		serial_item, serial_nos = make_serial_no_item()
		out = get_applies_to_details(json.dumps({"applies_to_serial_no": serial_nos[0]}))
		self.assertEqual((out.applies_to_item, out.applies_to_item_name), (serial_item, serial_item))

		variant = make_item("_Test Item Details Applies Variant", {"is_stock_item": 1, "brand": "_Test Brand"})
		frappe.db.set_value("Item", variant.name, "variant_of", ITEM)
		# Item caches outlive the rollback
		self.addCleanup(frappe.db.set_value, "Item", variant.name, "variant_of", None)
		out = get_applies_to_details({"applies_to_item": variant.name})
		self.assertEqual((out.applies_to_variant_of, out.applies_to_variant_of_name, out.applies_to_item_brand), (ITEM, ITEM, "_Test Brand"))

		self.assertEqual(get_applies_to_details({}).applies_to_variant_of, None)

	def test_item_details_for_form_hides_valuation_rate(self):
		self.addCleanup(frappe.set_user, "Administrator")
		make_stock_entry(item_code=ITEM, target=WAREHOUSE, qty=5, basic_rate=100)
		args = {
			"item_code": ITEM,
			"warehouse": WAREHOUSE,
			"company": COMPANY,
			"price_list": PRICE_LIST,
			"currency": "_Test Currency",
			"doctype": "Sales Order",
			"conversion_rate": 1,
			"price_list_currency": "_Test Currency",
			"plc_conversion_rate": 1,
			"customer": "_Test Customer",
		}
		self.assertTrue(get_item_details_for_form(args).get("valuation_rate"))

		sales_user = get_user_with_roles("test_item_details_sales_user@example.com", "Sales User")
		with change_settings("Stock Settings", {"restrict_stock_valuation_to_role": "Stock Manager"}):
			frappe.set_user(sales_user)
			self.assertNotIn("valuation_rate", get_item_details_for_form(args))
			# Saving a Sales Order fills valuation_rate through the plain function
			self.assertTrue(get_item_details(args).get("valuation_rate"))
			frappe.set_user("Administrator")

	def test_bin_details_for_customer(self):
		from erpnext.stock.tests.test_stock_availability import WAREHOUSE as EXAMPLE_WAREHOUSE
		from erpnext.stock.tests.test_stock_availability import make_availability_example

		example = make_availability_example()
		item_codes = json.dumps([example.item_code])

		# The customer's packages with no open order are available to it
		out = get_multilple_bin_details(item_codes, EXAMPLE_WAREHOUSE, doctype="Quotation",
			customer=example.customer_y)[example.item_code]
		self.assertEqual((out.actual_qty, out.available_qty), (100, 45))
		self.assertEqual(get_bin_details_for_form(example.item_code, EXAMPLE_WAREHOUSE, doctype="Quotation",
			customer=example.customer_y).available_qty, 45)
		self.assertEqual(get_bin_details(example.item_code, EXAMPLE_WAREHOUSE).available_qty, 25)

		# A document without an availability context gets the plain figure
		self.assertEqual(get_bin_details_for_form(example.item_code, EXAMPLE_WAREHOUSE, doctype="Material Request",
			customer=example.customer_y).available_qty, 25)

	def test_bin_details_check_read_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertRaises(frappe.PermissionError, get_bin_details_for_form, "_Test Item", WAREHOUSE)

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_bin_details_for_form, "_Test Item", WAREHOUSE,
			doctype="Material Request")
		self.assertRaises(frappe.PermissionError, get_multilple_bin_details, ["_Test Item"], WAREHOUSE,
			doctype="Material Request")


def make_serial_no_item(qty=1):
	item = make_item("_Test Item Details Serial Item", {
		"is_stock_item": 1, "has_serial_no": 1, "serial_no_series": "IDSN-.#####",
	}).name
	row = make_stock_entry(item_code=item, target=WAREHOUSE, qty=qty, basic_rate=10).items[0]
	return item, row.serial_no.split("\n")
