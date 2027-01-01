import frappe
from crm.crm.doctype.lead.test_lead import get_lead_status, make_lead
from crm.crm.doctype.sales_person.test_sales_person import make_sales_person
from frappe.tests.utils import FrappeTestCase

from erpnext.overrides.lead.lead_hooks import (
	get_customer_from_lead,
	make_customer,
	make_quotation,
	set_customer_for_lead,
)
from erpnext.selling.doctype.quotation.test_quotation import make_quotation as make_test_quotation


class TestLeadHooks(FrappeTestCase):
	def test_make_customer(self):
		lead = make_lead(company_name="_Test Lead Company")
		customer = make_customer(lead.name)
		self.assertEqual(
			(customer.customer_type, customer.customer_name, customer.lead_name, customer.contact_first_name),
			("Company", "_Test Lead Company", lead.name, lead.lead_name),
		)
		self.assertEqual(customer.customer_group, frappe.db.get_default("Customer Group"))

		lead = make_lead()
		customer = make_customer(lead.name)
		self.assertEqual((customer.customer_type, customer.customer_name), ("Individual", lead.lead_name))

		lead = make_lead(do_not_contact=1, do_not_contact_reason="Asked not to be called")
		customer = make_customer(lead.name)
		self.assertEqual((customer.do_not_contact, customer.do_not_contact_reason), (1, "Asked not to be called"))

	def test_customer_for_lead(self):
		lead = make_lead()
		self.assertIsNone(get_customer_from_lead(lead.name))
		self.assertRaises(frappe.ValidationError, get_customer_from_lead, lead.name, throw=True)

		set_customer_for_lead(lead.name, "_Test Customer")
		self.assertEqual(get_customer_from_lead(lead.name), "_Test Customer")
		self.assertEqual(get_lead_status(lead), "Converted")

		set_customer_for_lead(lead.name, None)
		self.assertIsNone(get_customer_from_lead(lead.name))
		self.assertEqual(get_lead_status(lead), "Interested")

	def test_status_from_quotations(self):
		lead = make_lead()
		quotation = make_lead_quotation(lead)
		self.assertEqual(get_lead_status(lead), "Opportunity")

		quotation.set_is_lost(1)
		self.assertEqual(get_lead_status(lead), "Lost Opportunity")

		quotation.set_is_lost(0)
		self.assertEqual(get_lead_status(lead), "Opportunity")

		# A customer makes the lead converted, whatever its quotations
		quotation.set_is_lost(1)
		set_customer_for_lead(lead.name, "_Test Customer")
		self.assertEqual(get_lead_status(lead), "Converted")

	def test_make_quotation(self):
		sales_person = make_sales_person().name
		lead = make_lead(sales_person=sales_person)

		quotation = make_quotation(lead.name)
		self.assertEqual((quotation.quotation_to, quotation.party_name), ("Lead", lead.name))
		self.assertEqual(
			[(d.sales_person, d.allocated_percentage) for d in quotation.sales_team],
			[(sales_person, 100)],
		)

	def test_delete_lead_linked_to_issue(self):
		lead = make_lead()
		issue = frappe.get_doc({"doctype": "Issue", "subject": "_Test Lead Issue", "lead": lead.name}).insert()

		lead.delete()
		self.assertFalse(frappe.db.get_value("Issue", issue.name, "lead"))


def make_lead_quotation(lead):
	quotation = make_test_quotation(do_not_save=True)
	quotation.quotation_to = "Lead"
	quotation.party_name = lead.name
	quotation.insert()
	quotation.submit()
	return quotation
