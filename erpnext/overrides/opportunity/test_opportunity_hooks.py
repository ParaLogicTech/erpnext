import frappe
from crm.crm.doctype.lead.test_lead import make_lead
from crm.crm.doctype.opportunity.test_opportunity import make_lost_reason, make_opportunity
from crm.crm.doctype.sales_person.test_sales_person import make_sales_person
from frappe.tests.utils import FrappeTestCase

from erpnext.overrides.opportunity.opportunity_hooks import (
	create_quotation,
	make_quotation,
	make_request_for_quotation,
	make_supplier_quotation,
)
from erpnext.projects.doctype.task.test_task import make_service_template
from erpnext.selling.doctype.quotation.test_quotation import make_sales_order_from_quotation
from erpnext.stock.doctype.item.test_item import make_item

test_dependencies = ["Currency Exchange"]

ITEM = "_Test Opportunity Hooks Item"
TEMPLATE_ITEM = "_Test Opportunity Hooks Template Item"


class TestOpportunityHooks(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(ITEM, {"brand": "_Test Brand", "description": "_Test Opportunity Item Description"})
		make_item(TEMPLATE_ITEM, {"is_stock_item": 0})

	def test_customer_party(self):
		opportunity = make_customer_opportunity()
		opportunity.run_method("onload")
		self.assertEqual(opportunity.get_onload().customer, "_Test Customer")

		lead = make_lead(customer="_Test Customer 1")
		opportunity = make_opportunity(company="_Test Company", party_name=lead.name)
		opportunity.run_method("onload")
		self.assertEqual(opportunity.get_onload().customer, "_Test Customer 1")

	def test_do_not_contact(self):
		customer = frappe.copy_doc(frappe.get_doc("Customer", "_Test Customer"))
		customer.customer_name = "_Test Do Not Contact Customer"
		customer.insert()

		lead = make_lead(customer=customer.name)
		from_customer = make_opportunity(
			company="_Test Company", opportunity_from="Customer", party_name=customer.name,
		)
		from_lead = make_opportunity(company="_Test Company", party_name=lead.name)
		self.assertFalse(from_customer.is_do_not_contact())
		self.assertFalse(from_lead.is_do_not_contact())

		customer.do_not_contact = 1
		customer.save()
		self.assertTrue(from_customer.is_do_not_contact())
		self.assertTrue(from_lead.is_do_not_contact())

	def test_item_details(self):
		opportunity = make_customer_opportunity(items=[{
			"item_code": ITEM,
			"qty": 1,
			"item_name": "_Test Changed Item Name",
			"item_group": "_Test Item Group Desktops",
		}])

		row = opportunity.items[0]
		item = frappe.get_cached_doc("Item", ITEM)
		# Item name is kept, item group and brand always come from the Item
		self.assertEqual(
			(row.item_name, row.description, row.uom, row.item_group, row.brand),
			("_Test Changed Item Name", item.description, item.stock_uom, item.item_group, "_Test Brand"),
		)

	def test_make_quotation(self):
		sales_person = make_sales_person().name
		template = make_template()
		other_template = make_template()
		opportunity = make_customer_opportunity(
			sales_person=sales_person,
			items=[{"item_code": ITEM, "qty": 2}],
			service_templates=[{"service_template": template, "service_template_name": template}],
		)

		quotation = make_quotation(opportunity.name)
		self.assertEqual(
			(quotation.quotation_to, quotation.party_name, quotation.opportunity),
			("Customer", "_Test Customer", opportunity.name),
		)
		self.assertEqual(get_items(quotation), [(ITEM, 2, opportunity.items[0].uom), (TEMPLATE_ITEM, 1, "Nos")])
		self.assertEqual([(d.sales_person, d.allocated_percentage) for d in quotation.sales_team], [(sales_person, 100)])
		quotation.insert()

		# Service templates only: from the opportunity, then from the argument
		quotation = make_quotation(opportunity.name, map_items=0)
		self.assertEqual(get_items(quotation), [(TEMPLATE_ITEM, 1, "Nos")])

		quotation = make_quotation(
			opportunity.name,
			map_items=0,
			map_service_templates=0,
			service_templates=frappe.as_json([other_template]),
		)
		self.assertEqual(get_items(quotation), [(TEMPLATE_ITEM, 1, "Nos")])
		self.assertEqual([d.service_template for d in quotation.items], [other_template])

	def test_create_quotation(self):
		opportunity = make_customer_opportunity(items=[{"item_code": ITEM, "qty": 1}])

		quotation = create_quotation(opportunity.name, {"remarks": "_Test Remarks", "not_a_field": 1})
		self.assertFalse(quotation.is_new())
		self.assertEqual((quotation.opportunity, quotation.remarks), (opportunity.name, "_Test Remarks"))

	def test_status_from_quotations(self):
		opportunity = make_customer_opportunity(items=[{"item_code": ITEM, "qty": 1}])
		quotation = make_submitted_quotation(opportunity)
		self.assertEqual(get_status(opportunity), "Quotation")

		quotation.set_is_lost(1, [{"lost_reason": make_lost_reason()}])
		self.assertEqual(get_status(opportunity), "Lost")
		self.assertTrue(frappe.get_doc("Opportunity", opportunity.name).has_lost_quotation())

		quotation.set_is_lost(0)
		self.assertEqual(get_status(opportunity), "Quotation")

		make_sales_order_from_quotation(quotation.name)
		opportunity.reload()
		self.assertTrue(opportunity.is_converted())
		opportunity.set_status(update=True)
		self.assertEqual(get_status(opportunity), "Converted")

	def test_lost_opportunity_sets_quotations_lost(self):
		opportunity = make_customer_opportunity(items=[{"item_code": ITEM, "qty": 1}])
		quotations = [make_submitted_quotation(opportunity) for i in range(2)]

		opportunity.reload()
		opportunity.set_is_lost(1, [{"lost_reason": make_lost_reason()}], "_Test Lost")
		self.assertEqual(get_quotation_statuses(quotations), ["Lost", "Lost"])
		self.assertEqual(get_status(opportunity), "Lost")

		opportunity.reload()
		opportunity.set_is_lost(0)
		self.assertEqual(get_quotation_statuses(quotations), ["Open", "Open"])
		self.assertEqual(get_status(opportunity), "Quotation")

	def test_purchase_mappers(self):
		opportunity = make_customer_opportunity(items=[{"item_code": ITEM, "qty": 3}])

		rfq = make_request_for_quotation(opportunity.name)
		self.assertEqual(
			[(d.item_code, d.qty, d.uom, d.opportunity) for d in rfq.items],
			[(ITEM, 3, opportunity.items[0].uom, opportunity.name)],
		)

		supplier_quotation = make_supplier_quotation(opportunity.name)
		self.assertEqual(supplier_quotation.opportunity, opportunity.name)
		self.assertEqual(
			[(d.item_code, d.qty, d.stock_uom) for d in supplier_quotation.items],
			[(ITEM, 3, opportunity.items[0].uom)],
		)


def make_customer_opportunity(**kwargs):
	return make_opportunity(company="_Test Company", opportunity_from="Customer", party_name="_Test Customer", **kwargs)


def make_template():
	return make_service_template(sales_items=[{"applicable_item_code": TEMPLATE_ITEM}]).name


def make_submitted_quotation(opportunity):
	quotation = make_quotation(opportunity.name)
	quotation.insert()
	quotation.submit()
	return quotation


def get_items(quotation):
	return [(d.item_code, d.qty, d.stock_uom) for d in quotation.items]


def get_status(opportunity):
	return frappe.db.get_value("Opportunity", opportunity.name, "status")


def get_quotation_statuses(quotations):
	return [frappe.db.get_value("Quotation", d.name, "status") for d in quotations]
