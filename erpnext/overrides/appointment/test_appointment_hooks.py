import frappe
from crm.crm.doctype.appointment.appointment import get_rescheduled_appointment
from crm.crm.doctype.appointment.test_appointment import get_appointment, make_appointment
from crm.crm.doctype.lead.test_lead import make_lead
from crm.crm.doctype.opportunity.opportunity import make_appointment as make_appointment_from_opportunity
from crm.crm.doctype.opportunity.test_opportunity import make_opportunity
from crm.crm.doctype.sales_person.test_sales_person import make_sales_person
from frappe.tests import IntegrationTestCase

from erpnext.overrides.appointment.appointment_hooks import get_project
from erpnext.projects.doctype.task.test_task import make_service_template
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order


class TestAppointmentHooks(IntegrationTestCase):
	def test_sales_order(self):
		sales_order = make_sales_order()
		appointment = make_customer_appointment(sales_order=sales_order.name)
		self.assertEqual(appointment.sales_order, sales_order.name)

		self.assertRaises(frappe.ValidationError, make_customer_appointment, sales_order="_Test Missing Sales Order")
		self.assertRaises(frappe.ValidationError, make_customer_appointment, sales_order=make_sales_order(do_not_submit=1).name)
		self.assertRaises(frappe.ValidationError, make_customer_appointment, sales_order=sales_order.name, company="_Test Company 1")
		self.assertRaises(frappe.ValidationError, make_customer_appointment, sales_order=sales_order.name, party_name="_Test Customer 1")
		# A Lead whose name matches the customer still isn't the customer
		self.assertRaises(frappe.ValidationError, make_appointment, company="_Test Company", sales_order=sales_order.name)

		frappe.db.set_value("Sales Order", sales_order.name, "billing_status", "Fully Billed")
		self.assertRaises(frappe.ValidationError, make_customer_appointment, sales_order=sales_order.name)

	def test_service_template_name(self):
		template = make_service_template(service_template_name="_Test Appointment Template Name")
		appointment = make_customer_appointment(service_templates=[{"service_template": template.name}])
		self.assertEqual(appointment.service_templates[0].service_template_name, "_Test Appointment Template Name")

	def test_customer(self):
		appointment = make_customer_appointment()
		self.assertEqual(appointment.get_customer(), "_Test Customer")

		lead = make_lead()
		appointment = make_appointment(company="_Test Company", party_name=lead.name)
		self.assertIsNone(appointment.get_customer())
		self.assertRaises(frappe.ValidationError, appointment.get_customer, throw=True)

		frappe.db.set_value("Lead", lead.name, "customer", "_Test Customer 1")
		self.assertEqual(appointment.get_customer(), "_Test Customer 1")
		appointment.run_method("onload")
		self.assertEqual(appointment.get_onload().customer, "_Test Customer 1")

	def test_project(self):
		sales_order = make_sales_order()
		sales_person = make_sales_person().name
		template = make_service_template()
		complaint = get_complaint()
		appointment = make_customer_appointment(
			submit=True,
			voice_of_customer=complaint,
			contact_mobile="03001234567",
			sales_person=sales_person,
			sales_order=sales_order.name,
			applies_to_item="_Test Variant Item",
			service_templates=[{"service_template": template.name, "sales_order": sales_order.name}],
		)

		project = get_project(appointment.name)
		self.assertEqual(
			(project.appointment, project.customer, project.project_name, project.sales_person, project.sales_order),
			(appointment.name, "_Test Customer", complaint, sales_person, sales_order.name),
		)
		self.assertEqual(project.appointment_dt, appointment.scheduled_dt)
		self.assertEqual(
			[(d.service_template, d.sales_order) for d in project.service_templates],
			[(template.name, sales_order.name)],
		)
		# An item with variants isn't a vehicle or product the project can apply to
		self.assertFalse(project.applies_to_item)

		project.insert()
		appointment.reload()
		self.assertTrue(appointment.is_appointment_converted())
		self.assertEqual(appointment.status, "Converted")
		self.assertRaises(frappe.ValidationError, appointment.cancel)

		# A Lead appointment needs a customer for the Lead first
		appointment = make_appointment(company="_Test Company", submit=True)
		self.assertRaises(frappe.ValidationError, get_project, appointment.name)

	def test_link_with_opportunity(self):
		appointment = make_customer_appointment(submit=True, voice_of_customer=get_complaint())
		project = get_project(appointment.name)
		project.insert()

		sales_person = make_sales_person().name
		opportunity = make_opportunity(
			company="_Test Company",
			opportunity_from="Customer",
			party_name="_Test Customer",
			sales_person=sales_person,
		)
		appointment.reload()
		appointment.link_with_opportunity(opportunity.name)

		project.reload()
		self.assertEqual((project.opportunity, project.sales_person), (opportunity.name, sales_person))

	def test_mapper_hooks(self):
		sales_order = make_sales_order()
		appointment = make_customer_appointment(submit=True, sales_order=sales_order.name)
		rescheduled = get_rescheduled_appointment(appointment.name)
		self.assertEqual(rescheduled.sales_order, sales_order.name)

		template = make_service_template()
		opportunity = make_opportunity(
			company="_Test Company",
			service_templates=[{"service_template": template.name, "service_template_name": template.service_template_name}],
		)
		appointment = make_appointment_from_opportunity(opportunity.name)
		self.assertEqual(
			[(d.service_template, d.service_template_name) for d in appointment.service_templates],
			[(template.name, template.service_template_name)],
		)


def make_customer_appointment(**kwargs):
	kwargs.setdefault("company", "_Test Company")
	kwargs.setdefault("party_name", "_Test Customer")
	submit = kwargs.pop("submit", False)

	appointment = get_appointment(appointment_for="Customer", **kwargs)
	appointment.insert()
	if submit:
		appointment.submit()

	return appointment


def get_complaint():
	# Projects may be named after their project name, which comes from the complaint
	return "_Test Appointment Complaint " + frappe.generate_hash(length=8)
