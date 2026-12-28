from unittest.mock import patch

import frappe
from crm.crm.doctype.customer_feedback.test_customer_feedback import get_communications, make_customer_feedback
from frappe.contacts.doctype.contact.contact import get_default_contact
from frappe.tests import IntegrationTestCase

from erpnext.maintenance.doctype.maintenance_schedule.test_maintenance_schedule import (
	make_customer_with_contact,
	make_serial_no,
)
from erpnext.projects.doctype.project.test_project import create_project

BRANCH = "_Test Customer Feedback Branch"


class TestCustomerFeedbackHooks(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Branch", BRANCH):
			frappe.get_doc({"doctype": "Branch", "branch": BRANCH}).insert()

	def test_project_reference(self):
		project = create_project(branch=BRANCH)

		feedback = make_customer_project_feedback(project=project.name)
		self.assertEqual((feedback.reference_doctype, feedback.reference_name, feedback.branch), ("Project", project.name, BRANCH))

		feedback = make_customer_project_feedback(reference_doctype="Project", reference_name=project.name)
		self.assertEqual((feedback.project, feedback.branch), (project.name, BRANCH))

	def test_applies_to(self):
		serial_no = make_serial_no("_Test Serialized Item")
		feedback = make_customer_project_feedback(applies_to_serial_no=serial_no)
		self.assertEqual(feedback.applies_to_item, "_Test Serialized Item")

		# Without its own, the feedback applies to the project's item and serial no
		project = create_project(applies_to_serial_no=serial_no)
		feedback = make_customer_project_feedback(project=project.name)
		self.assertEqual((feedback.applies_to_item, feedback.applies_to_serial_no), ("_Test Serialized Item", serial_no))

		project = create_project(applies_to_item="_Test Item")
		feedback = make_customer_project_feedback(reference_doctype="Project", reference_name=project.name)
		self.assertEqual((feedback.applies_to_item, feedback.applies_to_serial_no), ("_Test Item", None))

		feedback = make_customer_project_feedback(project=project.name, applies_to_item="_Test Item 2")
		self.assertEqual(feedback.applies_to_item, "_Test Item 2")

		# Apps above erpnext read the project in their applies-to hooks
		project = create_project()
		with patch(
			"erpnext.overrides.customer_feedback.customer_feedback_hooks.get_applies_to_details",
			return_value={},
		) as get_applies_to_details:
			make_customer_project_feedback(reference_doctype="Project", reference_name=project.name)

		self.assertEqual(get_applies_to_details.call_args.args[0].project, project.name)

	def test_branch(self):
		# The project's branch applies when the reference has none
		project = create_project(branch=BRANCH)
		feedback = make_customer_project_feedback(
			project=project.name,
			reference_doctype="Customer",
			reference_name="_Test Customer",
		)
		self.assertEqual(feedback.branch, BRANCH)

		feedback = make_customer_project_feedback()
		self.assertFalse(feedback.branch)

	def test_contact_from_project(self):
		contact = make_contact("_Test Customer")
		project = create_project(contact_person=contact)

		feedback = make_customer_project_feedback(project=project.name)
		self.assertEqual(feedback.contact_person, contact)

		# A contact set on the feedback is kept
		other_contact = make_contact("_Test Customer")
		feedback = make_customer_project_feedback(project=project.name, contact_person=other_contact)
		self.assertEqual(feedback.contact_person, other_contact)

		# Another customer's project doesn't give its contact
		other_customer_contact = make_contact("_Test Customer 1")
		project = create_project(customer="_Test Customer 1", contact_person=other_customer_contact)
		feedback = make_customer_project_feedback(project=project.name)
		self.assertNotEqual(feedback.contact_person, other_customer_contact)

	def test_primary_contact_with_project(self):
		customer = make_customer_with_contact()
		primary_contact = get_default_contact("Customer", customer)
		project = create_project(customer=customer)
		frappe.db.set_value("Project", project.name, "contact_person", None)

		# A project without a contact keeps the customer's primary contact
		feedback = make_customer_feedback(feedback_from="Customer", party_name=customer, project=project.name)
		self.assertEqual(feedback.contact_person, primary_contact)

	def test_serial_no_timeline_link(self):
		serial_no = make_serial_no("_Test Serialized Item")
		feedback = make_customer_project_feedback(applies_to_serial_no=serial_no, customer_feedback="_Test Feedback")

		communication = get_communications(feedback.name)[0]
		self.assertIn(("Serial No", serial_no), [(d.link_doctype, d.link_name) for d in communication.timeline_links])


def make_customer_project_feedback(**kwargs):
	return make_customer_feedback(feedback_from="Customer", party_name="_Test Customer", **kwargs)


def make_contact(customer):
	return frappe.get_doc({
		"doctype": "Contact",
		"first_name": "_Test Feedback Contact " + frappe.generate_hash(length=8),
		"links": [{"link_doctype": "Customer", "link_name": customer}],
	}).insert().name
