# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import nowdate

from erpnext.controllers.stock_controller import (
	QualityInspectionNotSubmittedError,
	QualityInspectionRejectedError,
	QualityInspectionRequiredError,
)
from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note
from erpnext.stock.doctype.item.test_item import create_item
from erpnext.stock.doctype.quality_inspection.quality_inspection import item_query

# test_records = frappe.get_test_records('Quality Inspection')


class TestQualityInspection(IntegrationTestCase):
	def setUp(self):
		create_item("_Test Item with QA")
		frappe.db.set_value("Item", "_Test Item with QA", "inspection_required_before_delivery", 1)

	def test_qa_for_delivery(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		make_stock_entry(item_code="_Test Item with QA", target="_Test Warehouse - _TC", qty=1, basic_rate=100)
		dn = create_delivery_note(item_code="_Test Item with QA", do_not_submit=True, allow_zero_valuation=True)
		self.assertRaises(QualityInspectionRequiredError, dn.submit)

		qa = create_quality_inspection(reference_type="Delivery Note", reference_name=dn.name, status="Rejected", submit=True)
		dn.reload()
		self.assertRaises(QualityInspectionRejectedError, dn.submit)

		frappe.db.set_value("Quality Inspection Reading", {"parent": qa.name}, "status", "Accepted")
		dn.reload()
		dn.submit()

	def test_item_query_from_must_be_a_doctype_name(self):
		self.assertTrue(isinstance(item_query("Item", "", "item_code", 0, 10, {
			"from": "Delivery Note Item", "parent": "_Test Non Existing DN",
		}), (list, tuple)))

		# a JSON object would pass frappe.db.exists("DocType", ...) as filters
		self.assertRaises(frappe.ValidationError, item_query, "Item", "", "item_code", 0, 10, {
			"from": {"name": ["like", "%"]}, "parent": "_Test Non Existing DN",
		})

	def test_qa_not_submit(self):
		dn = create_delivery_note(item_code="_Test Item with QA", do_not_submit=True, allow_zero_valuation=True)
		qa = create_quality_inspection(reference_type="Delivery Note", reference_name=dn.name, submit=False)
		dn.items[0].quality_inspection = qa.name
		self.assertRaises(QualityInspectionNotSubmittedError, dn.submit)


def create_quality_inspection(**args):
	args = frappe._dict(args)
	qa = frappe.new_doc("Quality Inspection")
	qa.report_date = nowdate()
	qa.inspection_type = args.inspection_type or "Outgoing"
	qa.reference_type = args.reference_type
	qa.reference_name = args.reference_name
	qa.item_code = args.item_code or "_Test Item with QA"
	qa.sample_size = 1
	qa.inspected_by = frappe.session.user
	qa.append("readings", {
		"specification": "Size",
		"status": args.status,
	})
	qa.save()
	if args.submit:
		qa.submit()

	return qa
