import json

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import flt

from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.doctype.tax_rule.test_tax_rule import make_tax_rule
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
from erpnext.controllers.transaction_controller import add_multiple_items, get_taxes_and_charges
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note as make_delivery_note_from_sales_order
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.batch.test_batch import make_new_batch
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return
from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.packing_slip.packing_slip import make_delivery_note
from erpnext.stock.doctype.packing_slip.test_packing_slip import (
	PACKED_ITEM,
	PACKING_MATERIAL,
	SOURCE_WAREHOUSE,
	create_packing_slip,
	make_pallet,
	make_test_packing_items,
)
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

ITEM = "_Test Transaction Controller Item"
OTHER_ITEM = "_Test Transaction Controller Item 2"
TAXED_ITEM = "_Test Transaction Controller Item 3"
BATCH_ITEM = "_Test Transaction Controller Batch Item"
WAREHOUSE = "_Test Warehouse - _TC"
VAT_ACCOUNT = "_Test Account VAT - _TC"
CUSTOMER = "_Test Customer"
PRICE_LIST = "_Test Price List"
VAT_EXEMPT_TEMPLATE = "_Test VAT Exempt"


class TestTransactionController(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(ITEM, {"is_stock_item": 0})
		make_item(OTHER_ITEM, {"is_stock_item": 0})
		make_vat_exempt_template()
		make_item(TAXED_ITEM, {"is_stock_item": 0})
		make_item(BATCH_ITEM, {"is_stock_item": 1, "has_batch_no": 1})

	def setUp(self):
		frappe.db.savepoint("before_test_transaction_controller")
		self.addCleanup(frappe.db.rollback, save_point="before_test_transaction_controller")

	@change_settings("Selling Settings", {
		"update_prices_on_submission_of_sales_order": 1,
		"update_prices_based_on": "Price List Rate",
		"restrict_price_list_rate": 0,
		"update_prices_party_specific": 0,
	})
	def test_auto_update_item_prices(self):
		so = make_test_sales_order([(ITEM, 150)])
		self.assertEqual(get_item_price(ITEM, so.selling_price_list), 150)

		# Rows of the same item at the same rate update the price
		make_test_sales_order([(ITEM, 200), (ITEM, 200)])
		self.assertEqual(get_item_price(ITEM, so.selling_price_list), 200)

		# Rows of the same item at different rates don't
		make_test_sales_order([(ITEM, 210), (ITEM, 220)])
		self.assertEqual(get_item_price(ITEM, so.selling_price_list), 200)

	@change_settings("Selling Settings", {
		"update_prices_on_submission_of_sales_order": 1,
		"update_prices_based_on": "Price List Rate",
		"restrict_price_list_rate": 0,
		"update_prices_party_specific": 1,
	})
	def test_auto_update_party_specific_item_prices(self):
		so = make_test_sales_order([(OTHER_ITEM, 175)])
		self.assertEqual(get_item_price(OTHER_ITEM, so.selling_price_list, customer=CUSTOMER), 175)
		self.assertIsNone(get_item_price(OTHER_ITEM, so.selling_price_list))

	def test_group_same_items_before_print(self):
		so = make_test_sales_order([(ITEM, 100, 2), (OTHER_ITEM, 50, 1), (ITEM, 130, 1)], submit=False)
		so.group_same_items = 1
		so.before_print()

		self.assertEqual(len(so.original_items), 3)
		self.assertEqual([(d.idx, d.item_code, d.qty, d.amount) for d in so.items], [(1, ITEM, 3, 330), (2, OTHER_ITEM, 1, 50)])
		self.assertEqual(so.items[0].rate, 110)

		# With separate rates, rows of the same item at different rates stay apart
		so = make_test_sales_order([(ITEM, 100, 2), (ITEM, 100, 1), (ITEM, 130, 1)], submit=False)
		so.group_same_items = 1
		so.group_same_items_separate_rate = 1
		so.before_print()
		self.assertEqual([(d.item_code, d.qty, d.rate) for d in so.items], [(ITEM, 3, 100), (ITEM, 1, 130)])

	def test_merge_bundled_items(self):
		so = make_test_sales_order([(ITEM, 100, 1), (OTHER_ITEM, 50, 2), (TAXED_ITEM, 20, 1), (ITEM, 10, 1)], submit=False)

		# bundling_state is a Custom Field added when dynamic bundling is enabled. Set it on the rows only, since
		# adding the field alters the table and can't be rolled back.
		for d, state in zip(so.items, ["Start", "Continue", "Terminate", None], strict=True):
			d.bundling_state = state

		so.merge_bundled_items()

		# A bundle keeps its first row's qty, sums the amounts, and gets an average rate
		self.assertEqual([(d.idx, d.item_code, d.qty, d.amount) for d in so.items], [(1, ITEM, 1, 220), (2, ITEM, 1, 10)])
		self.assertEqual(so.items[0].rate, 220)
		self.assertEqual(so.total_qty, 2)

	def test_group_items_and_taxes_for_print(self):
		so = make_test_sales_order([(ITEM, 100, 2), (TAXED_ITEM, 50, 2)], save=False, taxes=[{
			"charge_type": "On Net Total",
			"account_head": VAT_ACCOUNT,
			"description": "VAT",
			"rate": 10,
			"cost_center": "_Test Cost Center - _TC",
		}])
		so.items[1].item_tax_template = VAT_EXEMPT_TEMPLATE
		so.insert()
		self.assertEqual(so.total_taxes_and_charges, 20)

		so.before_print()

		groups = so.items_by_item_group
		self.assertEqual(len(groups), 1)
		group = list(groups.values())[0]
		self.assertEqual(group.total_qty, 4)
		self.assertEqual(group.total, 300)
		self.assertEqual([d.ig_idx for d in group["items"]], [1, 2])

		# One tax: 20 on a taxable total of 300
		self.assertEqual(len(group.taxes), 1)
		self.assertEqual(group.taxes[0].tax_amount_after_discount_amount, 20)
		self.assertEqual(group.taxes[0].total, 320)
		self.assertEqual(flt(group.taxes[0].rate, 2), 6.67)

		# Calculated rate for the whole document, over the items that carry the tax
		self.assertEqual(so.taxes[0].calculated_rate, 10)

		# Per item tax template, then item group
		self.assertEqual([d.g_idx for d in so.items], [1, 2])

		item_taxes = so.get_taxes_for_item(so.items[0])
		self.assertEqual((item_taxes[0].tax_amount_after_discount_amount, item_taxes[0].rate), (20, 10))
		item_taxes = so.get_taxes_for_item(so.items[1])
		self.assertEqual((item_taxes[0].tax_amount_after_discount_amount, item_taxes[0].rate), (0, 0))

	def test_group_items_into_packing_list(self):
		make_test_packing_items()
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)
		make_stock_entry(item_code=PACKED_ITEM, target=SOURCE_WAREHOUSE, qty=100, basic_rate=100)
		make_stock_entry(item_code=PACKING_MATERIAL, target=SOURCE_WAREHOUSE, qty=100, basic_rate=10)

		ps1 = create_packing_slip(qty=5)
		ps2 = create_packing_slip(qty=3)
		pallet = make_pallet([ps1.name, ps2.name])
		pallet.insert()
		pallet.submit()

		dn = make_delivery_note(pallet.name)
		groups = dn.group_items_into_packing_list()

		# The pallet, with the two boxes inside it
		self.assertEqual(list(groups.keys()), [pallet.name])
		pallet_group = groups[pallet.name]
		self.assertEqual(pallet_group.total_gross_weight, pallet.total_gross_weight)
		self.assertEqual(pallet_group.leaf_items, [])
		self.assertEqual(list(pallet_group.packing_slips.keys()), [ps1.name, ps2.name])

		box_group = pallet_group.packing_slips[ps1.name]
		self.assertEqual(box_group.parent_packing_slip, pallet.name)
		self.assertEqual(box_group.parent_idx_list, [1])
		self.assertEqual(box_group.child_idx, 1)
		self.assertEqual(box_group.total_qty, 5)
		self.assertEqual(box_group.total_gross_weight, ps1.total_gross_weight)
		self.assertEqual([d.parent_idx_list for d in box_group.leaf_items], [[1, 1]])

	def test_get_taxes_and_charges_only_from_tax_templates(self):
		so = make_sales_order()
		self.assertRaises(frappe.ValidationError, get_taxes_and_charges, "Sales Order", so.name)

	def test_missing_taxes_added_from_template_on_insert(self):
		template = make_vat_template()

		# Template chosen while saving
		so = make_test_sales_order([(ITEM, 100, 2)], save=False)
		so.has_stin = 1
		so.insert()
		self.assertEqual(so.taxes_and_charges, template)
		self.assertEqual([(d.account_head, d.rate) for d in so.taxes], [(VAT_ACCOUNT, 10)])
		self.assertEqual((so.net_total, so.grand_total), (200, 220))

		# Rows removed later stay removed
		so.taxes = []
		so.save()
		self.assertEqual((so.taxes, so.grand_total), ([], 200))

		# Template chosen by code that fills in missing values before saving
		so = make_test_sales_order([(ITEM, 100, 2)], save=False)
		so.has_stin = 1
		so.set_missing_values()
		so.insert()
		self.assertEqual((so.taxes_and_charges, len(so.taxes), so.grand_total), (template, 1, 220))

		# Rows that were sent are kept
		so = make_test_sales_order([(ITEM, 100, 2)], save=False, taxes=[{
			"charge_type": "On Net Total",
			"account_head": VAT_ACCOUNT,
			"description": "VAT",
			"rate": 5,
			"cost_center": "_Test Cost Center - _TC",
		}])
		so.insert()
		self.assertEqual(([d.rate for d in so.taxes], so.grand_total), ([5], 210))

		purchase_template = make_vat_template("Purchase Taxes and Charges Template")
		po = create_purchase_order(item_code=ITEM, qty=2, rate=100, do_not_submit=True)
		self.assertEqual((po.taxes_and_charges, len(po.taxes), po.grand_total), (purchase_template, 1, 220))

	def test_missing_taxes_not_added(self):
		template = make_vat_template()
		purchase_template = make_vat_template("Purchase Taxes and Charges Template")

		# A template sent without its rows, or cleared, is saved as sent
		for sent_template in (template, ""):
			so = make_test_sales_order([(ITEM, 100, 2)], save=False)
			so.update({"has_stin": 1, "taxes_and_charges": sent_template})
			so.insert()
			self.assertEqual((so.taxes_and_charges, so.taxes, so.grand_total), (sent_template, [], 200))

		for sent_template in (purchase_template, ""):
			po = create_purchase_order(item_code=ITEM, qty=2, rate=100, do_not_save=True)
			po.taxes_and_charges = sent_template
			po.insert()
			self.assertEqual((po.taxes_and_charges, po.taxes, po.grand_total), (sent_template, [], 200))

		# Rows that code removes from a mapped document stay removed
		so = make_test_sales_order([(ITEM, 100, 2)], save=False)
		so.has_stin = 1
		so.postprocess_after_mapping()
		self.assertEqual((so.taxes_and_charges, len(so.taxes)), (template, 1))
		so.taxes = []
		so.insert()
		self.assertEqual((so.taxes_and_charges, so.taxes, so.grand_total), (template, [], 200))

		opening_invoice = create_sales_invoice(do_not_save=True)
		opening_invoice.update({"is_opening": "Yes", "has_stin": 1})
		opening_invoice.items[0].income_account = "Temporary Opening - _TC"
		opening_invoice.insert()
		self.assertEqual(opening_invoice.taxes, [])

		# A return or amendment follows the original document, even one without taxes
		dn = create_delivery_note(item_code=ITEM, qty=2, rate=100, do_not_submit=True)
		dn.update({"has_stin": 1, "taxes_and_charges": template, "taxes": []})
		dn.save()
		dn.submit()
		self.assertEqual((dn.taxes, dn.grand_total), ([], 200))

		dn_return = make_sales_return(dn.name)
		dn_return.taxes = []
		dn_return.insert()
		self.assertEqual((dn_return.taxes, dn_return.grand_total), ([], -200))

		dn.cancel()
		amended = frappe.copy_doc(dn)
		amended.update({"docstatus": 0, "amended_from": dn.name})
		amended.insert()
		self.assertEqual((amended.taxes_and_charges, amended.taxes, amended.grand_total), (template, [], 200))

		# So does a copy made by Auto Repeat
		po = create_purchase_order(item_code=ITEM, qty=2, rate=100, do_not_save=True)
		po.auto_repeat = "_Test Auto Repeat"
		po.set_missing_values()
		self.assertEqual((po.taxes_and_charges, po.taxes), (purchase_template, []))

	def test_tax_template_for_tax_category(self):
		templates = {}
		for rate in (2, 1):
			category = f"_Test Tax Category {rate}"
			if not frappe.db.exists("Tax Category", category):
				frappe.get_doc({"doctype": "Tax Category", "title": category}).insert()

			templates[category] = make_vat_template("Purchase Taxes and Charges Template", title=category, rate=rate)
			make_tax_rule(
				tax_type="Purchase",
				tax_category=category,
				purchase_tax_template=templates[category],
				save=1,
			)
			sales_template = make_vat_template(title=category, rate=rate)
			make_tax_rule(tax_type="Sales", tax_category=category, sales_tax_template=sales_template, save=1)

		frappe.db.set_value("Supplier", "_Test Supplier", "tax_category", "_Test Tax Category 1")
		frappe.db.set_value("Customer", CUSTOMER, "tax_category", "_Test Tax Category 1")
		frappe.clear_document_cache("Supplier", "_Test Supplier")
		frappe.clear_document_cache("Customer", CUSTOMER)
		self.addCleanup(frappe.clear_document_cache, "Supplier", "_Test Supplier")
		self.addCleanup(frappe.clear_document_cache, "Customer", CUSTOMER)

		def assert_taxes(doc, category, rate):
			self.assertEqual((doc.tax_category, doc.taxes_and_charges), (category, templates[category]))
			self.assertEqual([d.rate for d in doc.taxes], [rate])

		# The party's tax category
		po = create_purchase_order(item_code=ITEM, do_not_submit=True)
		assert_taxes(po, "_Test Tax Category 1", 1)

		# A blank tax category doesn't match the rules of other categories
		po = create_purchase_order(item_code=ITEM, do_not_save=True)
		po.tax_category = ""
		po.insert()
		self.assertEqual([d.rate for d in po.taxes], [1])

		# The document's own tax category, both when saved directly and when mapped first
		for is_mapped in (False, True):
			po = create_purchase_order(item_code=ITEM, do_not_save=True)
			po.tax_category = "_Test Tax Category 2"
			if is_mapped:
				po.postprocess_after_mapping()
			po.insert()
			assert_taxes(po, "_Test Tax Category 2", 2)

		so = make_test_sales_order([(ITEM, 100)], save=False)
		so.tax_category = "_Test Tax Category 2"
		so.insert()
		self.assertEqual([d.rate for d in so.taxes], [2])

		# The address's tax category
		address = frappe.get_doc({
			"doctype": "Address",
			"address_title": "_Test Transaction Controller",
			"address_type": "Billing",
			"address_line1": "Station Road",
			"city": "_Test City",
			"country": "India",
			"tax_category": "_Test Tax Category 2",
			"links": [{"link_doctype": "Supplier", "link_name": "_Test Supplier"}],
		}).insert()
		po = create_purchase_order(item_code=ITEM, do_not_save=True)
		po.supplier_address = address.name
		po.insert()
		assert_taxes(po, "_Test Tax Category 2", 2)

	def test_purchase_tax_template_for_company_location(self):
		frappe.get_doc({
			"doctype": "Address",
			"address_title": "_Test Transaction Controller Company",
			"address_type": "Billing",
			"address_line1": "Station Road",
			"city": "_Test City",
			"country": "Greece",
			"is_your_company_address": 1,
			"links": [{"link_doctype": "Company", "link_name": "_Test Company"}],
		}).insert()

		for rate, country in ((1, "India"), (2, "Greece")):
			template = make_vat_template("Purchase Taxes and Charges Template", title=f"_Test {country} VAT", rate=rate)
			make_tax_rule(tax_type="Purchase", shipping_country=country, purchase_tax_template=template, save=1)

		for is_mapped in (False, True):
			po = create_purchase_order(item_code=ITEM, do_not_save=True)
			if is_mapped:
				po.postprocess_after_mapping()
			po.insert()
			self.assertEqual((po.taxes_and_charges, [d.rate for d in po.taxes]), (template, [2]))

	def test_add_multiple_items(self):
		so = make_test_sales_order([(ITEM, 100, 1)], save=False)

		self.assertRaises(frappe.ValidationError, add_multiple_items, [], so)

		so = add_multiple_items(json.dumps([ITEM, OTHER_ITEM, TAXED_ITEM, OTHER_ITEM]), so)
		self.assertEqual([(d.item_code, d.qty) for d in so.items], [(ITEM, 1), (OTHER_ITEM, 0), (TAXED_ITEM, 0)])
		self.assertTrue(so.items[1].item_name)
		self.assertTrue(so.items[1].uom)

	def test_delivery_takes_batches_bought_for_the_order(self):
		for batch_id in ("_TC-BATCH-OLD", "_TC-BATCH-1", "_TC-BATCH-2"):
			make_new_batch(item_code=BATCH_ITEM, batch_id=batch_id)
		# Older stock that wasn't bought for the order
		make_stock_entry(item_code=BATCH_ITEM, target=WAREHOUSE, qty=20, basic_rate=50, batch_no="_TC-BATCH-OLD")

		so = make_sales_order(item_code=BATCH_ITEM, qty=8, rate=100, warehouse=WAREHOUSE)
		po = create_purchase_order(item_code=BATCH_ITEM, qty=8, warehouse=WAREHOUSE, do_not_save=True)
		po.items[0].update({"sales_order": so.name, "sales_order_item": so.items[0].name})
		po.insert()
		po.submit()

		receipt = make_purchase_receipt(po.name)
		receipt.items[0].update({"qty": 3, "received_qty": 3, "batch_no": "_TC-BATCH-1"})
		second_row = receipt.append("items", receipt.items[0].as_dict())
		second_row.update({"name": None, "idx": 2, "qty": 5, "received_qty": 5, "batch_no": "_TC-BATCH-2"})
		receipt.insert()
		receipt.submit()

		# Split into the batches received for the order, in the order they came
		delivery = make_delivery_note_from_sales_order(so.name)
		self.assertEqual([(d.batch_no, d.qty) for d in delivery.items], [("_TC-BATCH-1", 3), ("_TC-BATCH-2", 5)])

		# Delivered batches aren't picked again
		delivery.items = delivery.items[:1]
		delivery.insert()
		delivery.submit()
		delivery = make_delivery_note_from_sales_order(so.name)
		self.assertEqual([(d.batch_no, d.qty) for d in delivery.items], [("_TC-BATCH-2", 5)])


def make_test_sales_order(items, submit=True, save=True, taxes=None):
	so = make_sales_order(item_list=[{
		"item_code": item_code,
		"rate": rate,
		"price_list_rate": rate,
		"qty": qty[0] if qty else 1,
		"warehouse": WAREHOUSE,
	} for item_code, rate, *qty in items], selling_price_list=PRICE_LIST, do_not_save=True)

	for tax in taxes or []:
		so.append("taxes", tax)

	if save:
		so.insert()
		if submit:
			so.submit()

	return so


def get_item_price(item_code, price_list, customer=None):
	return frappe.db.get_value("Item Price", {
		"item_code": item_code,
		"price_list": price_list,
		"customer": customer,
	}, "price_list_rate")


def make_vat_template(
	doctype="Sales Taxes and Charges Template",
	title="_Test Transaction Controller VAT",
	rate=10,
):
	return frappe.get_doc({
		"doctype": doctype,
		"title": title,
		"company": "_Test Company",
		"is_default": 1,
		"taxes": [{
			"charge_type": "On Net Total",
			"account_head": VAT_ACCOUNT,
			"description": "VAT",
			"rate": rate,
			"cost_center": "_Test Cost Center - _TC",
		}],
	}).insert().name


def make_vat_exempt_template():
	if frappe.db.exists("Item Tax Template", VAT_EXEMPT_TEMPLATE):
		return

	frappe.get_doc({
		"doctype": "Item Tax Template",
		"title": VAT_EXEMPT_TEMPLATE,
		"taxes": [{"tax_type": VAT_ACCOUNT, "tax_rate": 0}],
	}).insert()
