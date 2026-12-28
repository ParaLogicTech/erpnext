# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from erpnext.buying.doctype.request_for_quotation.request_for_quotation import (
	get_item_from_material_requests_based_on_supplier,
	get_rfq_doc,
	get_supplier_contacts,
	make_supplier_quotation,
)
from erpnext.stock.doctype.material_request.test_material_request import make_material_request_with_suppliers


class TestRequestforQuotation(IntegrationTestCase):
	def test_quote_status(self):
		rfq = make_request_for_quotation()

		self.assertEqual(rfq.get("suppliers")[0].quote_status, "Pending")
		self.assertEqual(rfq.get("suppliers")[1].quote_status, "Pending")

		# Submit the first supplier quotation
		sq = make_supplier_quotation(rfq.name, rfq.get("suppliers")[0].supplier)
		sq.submit()

		# No Quote first supplier quotation
		rfq.get("suppliers")[1].no_quote = 1
		rfq.get("suppliers")[1].quote_status = "No Quote"

		rfq.update_rfq_supplier_status()  # rfq.get('suppliers')[1].supplier)

		self.assertEqual(rfq.get("suppliers")[0].quote_status, "Received")
		self.assertEqual(rfq.get("suppliers")[1].quote_status, "No Quote")

	def test_make_supplier_quotation(self):
		rfq = make_request_for_quotation()

		sq = make_supplier_quotation(rfq.name, rfq.get("suppliers")[0].supplier)
		sq.submit()

		sq1 = make_supplier_quotation(rfq.name, rfq.get("suppliers")[1].supplier)
		sq1.submit()

		self.assertEqual(sq.supplier, rfq.get("suppliers")[0].supplier)
		self.assertEqual(sq.get("items")[0].request_for_quotation, rfq.name)
		self.assertEqual(sq.get("items")[0].item_code, "_Test Item")
		self.assertEqual(sq.get("items")[0].qty, 5)

		self.assertEqual(sq1.supplier, rfq.get("suppliers")[1].supplier)
		self.assertEqual(sq1.get("items")[0].request_for_quotation, rfq.name)
		self.assertEqual(sq1.get("items")[0].item_code, "_Test Item")
		self.assertEqual(sq1.get("items")[0].qty, 5)

	def test_make_supplier_quotation_with_special_characters(self):
		frappe.delete_doc_if_exists("Supplier", "_Test Supplier '1", force=1)
		supplier = frappe.new_doc("Supplier")
		supplier.supplier_name = "_Test Supplier '1"
		supplier.supplier_group = "_Test Supplier Group"
		supplier.insert()

		rfq = make_request_for_quotation(supplier_data=supplier_wt_appos)

		sq = make_supplier_quotation(rfq.name, supplier_wt_appos[0].get("supplier"))
		sq.submit()


class TestRequestforQuotationFlow(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("rfq_flow")
		self.addCleanup(frappe.db.rollback, save_point="rfq_flow")

	def test_duplicate_supplier(self):
		supplier_data = get_supplier_data()
		supplier_data.append(supplier_data[0])
		self.assertRaises(frappe.ValidationError, make_request_for_quotation, supplier_data=supplier_data)

	def test_supplier_scorecard_standing(self):
		frappe.db.set_value("Supplier", "_Test Supplier 1", "warn_rfqs", 1)
		frappe.clear_messages()
		make_request_for_quotation()
		self.assertTrue(any("_Test Supplier 1" in str(m) for m in frappe.get_message_log()))

		frappe.db.set_value("Supplier", "_Test Supplier 1", "prevent_rfqs", 1)
		self.assertRaises(frappe.ValidationError, make_request_for_quotation)

	def test_email_from_contact(self):
		contact = make_supplier_contact("_Test RFQ Contact", "_Test Supplier", "rfq-contact@example.com")
		supplier_data = get_supplier_data()
		supplier_data[0]["contact"] = contact

		rfq = make_request_for_quotation(supplier_data=supplier_data)
		self.assertEqual(rfq.suppliers[0].email_id, "rfq-contact@example.com")
		self.assertFalse(rfq.suppliers[1].email_id)

		with self.assertRaises(frappe.ValidationError) as error:
			rfq.validate_email_id(rfq.suppliers[1])
		self.assertIn("_Test Supplier 1", str(error.exception))

	def test_quote_status_follows_supplier_quotations(self):
		rfq = make_request_for_quotation(do_not_submit=True)
		rfq.append("items", {
			"item_code": "_Test Item 2",
			"description": "_Test Item 2",
			"qty": 3,
			"uom": "_Test UOM",
			"stock_uom": "_Test UOM",
			"conversion_factor": 1,
			"warehouse": "_Test Warehouse - _TC",
			"schedule_date": nowdate(),
		})
		rfq.submit()

		# a quotation for only some of the items keeps the supplier pending
		sq = make_supplier_quotation(rfq.name, "_Test Supplier")
		sq.items = [d for d in sq.items if d.item_code == "_Test Item"]
		sq.submit()
		self.assertEqual(get_quote_status(rfq.name, "_Test Supplier"), "Pending")

		sq2 = make_supplier_quotation(rfq.name, "_Test Supplier")
		sq2.items = [d for d in sq2.items if d.item_code == "_Test Item 2"]
		sq2.submit()
		self.assertEqual(get_quote_status(rfq.name, "_Test Supplier"), "Received")
		self.assertEqual(get_quote_status(rfq.name, "_Test Supplier 1"), "Pending")

		sq2.cancel()
		self.assertEqual(get_quote_status(rfq.name, "_Test Supplier"), "Pending")

		# the form recalculates a supplier's status when No Quote is unticked
		rfq.reload()
		rfq.suppliers[0].quote_status = "Pending"
		sq2 = frappe.copy_doc(sq2)
		sq2.submit()
		rfq.update_rfq_supplier_status("_Test Supplier")
		self.assertEqual(rfq.suppliers[0].quote_status, "Received")
		self.assertEqual(rfq.suppliers[1].quote_status, "Pending")

	def test_supplier_quotation_for_unknown_supplier(self):
		rfq = make_request_for_quotation()
		sq = make_supplier_quotation(rfq.name, "_Test Supplier 2")
		self.assertRaises(frappe.ValidationError, sq.submit)

	def test_cancel_sets_status(self):
		rfq = make_request_for_quotation()
		self.assertEqual(rfq.status, "Submitted")
		rfq.cancel()
		self.assertEqual(frappe.db.get_value("Request for Quotation", rfq.name, "status"), "Cancelled")

	def test_supplier_part_no_in_print(self):
		item = frappe.get_doc("Item", "_Test Item")
		item.append("supplier_items", {"supplier": "_Test Supplier 1", "supplier_part_no": "SUP1-PART"})
		item.save()

		rfq = make_request_for_quotation()

		doc = get_rfq_doc(rfq.doctype, rfq.name, 2)
		self.assertEqual(doc.vendor, "_Test Supplier 1")
		self.assertEqual(doc.items[0].supplier_part_no, "SUP1-PART")

		doc = get_rfq_doc(rfq.doctype, rfq.name, 1)
		self.assertEqual(doc.vendor, "_Test Supplier")
		self.assertIsNone(doc.items[0].supplier_part_no)

		self.assertIsNone(get_rfq_doc(rfq.doctype, rfq.name, 0))

	def test_items_from_material_requests_of_supplier(self):
		item = frappe.get_doc("Item", "_Test Item 2")
		item.append("supplier_items", {"supplier": "_Test Supplier 2"})
		item.save()
		mr = make_material_request_with_suppliers()

		rfq = get_item_from_material_requests_based_on_supplier("_Test Supplier 2")

		self.assertEqual(rfq.doctype, "Request for Quotation")
		self.assertEqual([d.item_code for d in rfq.items], ["_Test Item 2"])
		self.assertEqual(rfq.items[0].material_request, mr.name)
		self.assertEqual(rfq.items[0].material_request_item, mr.items[1].name)

		# nothing to order once the request is stopped
		mr.db_set("status", "Stopped")
		self.assertIsNone(get_item_from_material_requests_based_on_supplier("_Test Supplier 2"))

	def test_supplier_contacts_dropdown(self):
		contact = make_supplier_contact("_Test RFQ Dropdown", "_Test Supplier", "rfq-dropdown@example.com")
		make_supplier_contact("_Test RFQ Other", "_Test Supplier 1", "rfq-other@example.com")

		def search(txt):
			return [d[0] for d in get_supplier_contacts("Contact", txt, "name", 0, 20, {"supplier": "_Test Supplier"})]

		self.assertIn(contact, search(""))
		self.assertNotIn(frappe.db.get_value("Contact", {"email_id": "rfq-other@example.com"}), search(""))
		self.assertEqual(search("RFQ Dropdown"), [contact])


def get_quote_status(rfq, supplier):
	return frappe.db.get_value("Request for Quotation Supplier", {"parent": rfq, "supplier": supplier}, "quote_status")


def make_supplier_contact(first_name, supplier, email_id):
	contact = frappe.get_doc({
		"doctype": "Contact",
		"first_name": first_name,
		"email_ids": [{"email_id": email_id, "is_primary": 1}],
		"links": [{"link_doctype": "Supplier", "link_name": supplier}],
	}).insert()
	return contact.name


def make_request_for_quotation(**args):
	"""
	:param supplier_data: List containing supplier data
	"""
	args = frappe._dict(args)
	supplier_data = args.get("supplier_data") if args.get("supplier_data") else get_supplier_data()
	rfq = frappe.new_doc("Request for Quotation")
	rfq.transaction_date = nowdate()
	rfq.status = "Draft"
	rfq.company = "_Test Company"
	rfq.message_for_supplier = "Please supply the specified items at the best possible rates."

	for data in supplier_data:
		rfq.append("suppliers", data)

	rfq.append("items", {
		"item_code": args.item_code or "_Test Item",
		"description": "_Test Item",
		"uom": args.uom or "_Test UOM",
		"stock_uom": args.stock_uom or "_Test UOM",
		"qty": args.qty or 5,
		"conversion_factor": args.conversion_factor or 1.0,
		"warehouse": args.warehouse or "_Test Warehouse - _TC",
		"schedule_date": nowdate(),
	})

	if args.do_not_submit:
		rfq.insert()
	else:
		rfq.submit()

	return rfq


def get_supplier_data():
	return [{
		"supplier": "_Test Supplier",
		"supplier_name": "_Test Supplier",
	},
	{
		"supplier": "_Test Supplier 1",
		"supplier_name": "_Test Supplier 1",
	}]


supplier_wt_appos = [{
	"supplier": "_Test Supplier '1",
	"supplier_name": "_Test Supplier '1",
}]
