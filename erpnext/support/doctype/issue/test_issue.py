# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors and Contributors
# See license.txt

import datetime
import json
from datetime import timedelta

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_days, add_to_date, get_datetime, now_datetime

from erpnext.support.doctype.issue.issue import (
	auto_close_tickets,
	make_issue_from_communication,
	make_task,
	set_multiple_status,
)
from erpnext.support.doctype.service_level_agreement.test_service_level_agreement import (
	create_service_level_agreements_for_issues,
)
from erpnext.tests.utils import get_user_without_roles


class TestIssue(IntegrationTestCase):
	@change_settings("Support Settings", {"track_service_level_agreement": 1})
	def test_response_time_and_resolution_time_based_on_different_sla(self):
		create_service_level_agreements_for_issues()

		creation = datetime.datetime(2019, 3, 4, 12, 0)

		# make issue with customer specific SLA
		create_customer("_Test Customer", "__Test SLA Customer Group", "__Test SLA Territory")
		issue = make_issue(creation, "_Test Customer", 1)

		self.assertEqual(issue.response_by, datetime.datetime(2019, 3, 4, 14, 0))
		self.assertEqual(issue.resolution_by, datetime.datetime(2019, 3, 4, 15, 0))

		# make issue with customer_group specific SLA
		create_customer("__Test Customer", "_Test SLA Customer Group", "__Test SLA Territory")
		issue = make_issue(creation, "__Test Customer", 2)

		self.assertEqual(issue.response_by, datetime.datetime(2019, 3, 4, 14, 0))
		self.assertEqual(issue.resolution_by, datetime.datetime(2019, 3, 4, 15, 0))

		# make issue with territory specific SLA
		create_customer("___Test Customer", "__Test SLA Customer Group", "_Test SLA Territory")
		issue = make_issue(creation, "___Test Customer", 3)

		self.assertEqual(issue.response_by, datetime.datetime(2019, 3, 4, 14, 0))
		self.assertEqual(issue.resolution_by, datetime.datetime(2019, 3, 4, 15, 0))

		# make issue with default SLA
		issue = make_issue(creation=creation, index=4)

		self.assertEqual(issue.response_by, datetime.datetime(2019, 3, 4, 16, 0))
		self.assertEqual(issue.resolution_by, datetime.datetime(2019, 3, 4, 18, 0))

		# make issue with default SLA before working hours
		creation = datetime.datetime(2019, 3, 4, 7, 0)
		issue = make_issue(creation=creation, index=5)

		self.assertEqual(issue.response_by, datetime.datetime(2019, 3, 4, 14, 0))
		self.assertEqual(issue.resolution_by, datetime.datetime(2019, 3, 4, 16, 0))

		# make issue with default SLA after working hours
		creation = datetime.datetime(2019, 3, 4, 20, 0)
		issue = make_issue(creation, index=6)

		self.assertEqual(issue.response_by, datetime.datetime(2019, 3, 6, 14, 0))
		self.assertEqual(issue.resolution_by, datetime.datetime(2019, 3, 6, 16, 0))

		# make issue with default SLA next day
		creation = datetime.datetime(2019, 3, 4, 14, 0)
		issue = make_issue(creation=creation, index=7)

		self.assertEqual(issue.response_by, datetime.datetime(2019, 3, 4, 18, 0))
		self.assertEqual(issue.resolution_by, datetime.datetime(2019, 3, 6, 12, 0))

		frappe.flags.current_time = datetime.datetime(2019, 3, 4, 15, 0)
		self.addCleanup(setattr, frappe.flags, "current_time", None)

		issue.status = "Closed"
		issue.save()

		self.assertEqual(issue.agreement_fulfilled, "Fulfilled")
		self.assertEqual(
			frappe.db.get_value("Issue", issue.name, ["response_by_variance", "resolution_by_variance"]),
			(3, 45),
		)

	def test_make_issue_from_communication(self):
		communication = frappe.get_doc({
			"doctype": "Communication",
			"communication_type": "Communication",
			"communication_medium": "Email",
			"sent_or_received": "Received",
			"subject": "_Test Issue From Communication",
			"sender": "test_issue_sender@example.com",
			"content": "Test",
		}).insert()

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, make_issue_from_communication, communication.name)
		frappe.set_user("Administrator")

		issue = make_issue_from_communication(communication.name)

		self.assertEqual(frappe.db.get_value("Issue", issue, "raised_by"), "test_issue_sender@example.com")
		communication.load_from_db()
		self.assertEqual((communication.reference_doctype, communication.reference_name), ("Issue", issue))

	def test_split_issue_permission(self):
		# Loaded again, as make_issue leaves its document flagged to ignore permissions
		issue = frappe.get_doc("Issue", make_issue(index=8).name)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, issue.split_issue, "_Test Split", "_Test Communication")

	def test_split_issue(self):
		# loaded again, as the form does: a just inserted document keeps its name when copied
		issue = frappe.get_doc("Issue", make_issue(index=9).name)
		communications = []
		for i in range(3):
			communication = frappe.get_doc({
				"doctype": "Communication",
				"communication_type": "Communication",
				"communication_medium": "Email",
				"sent_or_received": "Received",
				"subject": issue.subject,
				"content": f"Message {i}",
				"reference_doctype": "Issue",
				"reference_name": issue.name,
			}).insert(ignore_permissions=True)
			frappe.db.set_value("Communication", communication.name, "creation", add_to_date(now_datetime(), minutes=i))
			communications.append(communication.name)

		split_name = issue.split_issue("_Test Split Issue", communications[1])
		self.assertNotEqual(split_name, issue.name)
		self.assertEqual(
			frappe.db.get_value("Issue", split_name, ["subject", "issue_split_from"]),
			("_Test Split Issue", issue.name),
		)

		# the communication split from and the ones after it move to the new issue
		self.assertEqual(
			[frappe.db.get_value("Communication", name, "reference_name") for name in communications],
			[issue.name, split_name, split_name],
		)
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Issue", "reference_name": split_name}))

	def test_status_dates(self):
		issue = make_issue(index=10)
		self.assertFalse(issue.first_responded_on)

		issue.status = "Replied"
		issue.save()
		self.assertTrue(issue.first_responded_on)

		issue.status = "Closed"
		issue.save()
		self.assertTrue(issue.resolution_date)

		issue.status = "Open"
		issue.save()
		self.assertIsNone(issue.resolution_date)

		set_multiple_status(json.dumps([issue.name]), "Closed")
		self.assertEqual(frappe.db.get_value("Issue", issue.name, "status"), "Closed")

	@change_settings("Support Settings", {"close_issue_after_days": 2})
	def test_auto_close_tickets(self):
		old_reply, new_reply, old_open = make_issue(index=11), make_issue(index=12), make_issue(index=13)
		for issue in (old_reply, new_reply):
			issue.status = "Replied"
			issue.save()
		for issue in (old_reply, old_open):
			frappe.db.set_value("Issue", issue.name, "modified", add_days(now_datetime(), -3), update_modified=False)

		auto_close_tickets()
		self.assertEqual(
			[frappe.db.get_value("Issue", issue.name, "status") for issue in (old_reply, new_reply, old_open)],
			["Closed", "Replied", "Open"],
		)

	def test_contact_details_from_sender(self):
		customer = create_customer("_Test Issue Customer", "__Test SLA Customer Group", "__Test SLA Territory")
		contact = frappe.get_doc({
			"doctype": "Contact",
			"first_name": "_Test Issue Contact",
			"email_ids": [{"email_id": "issue_contact@example.com", "is_primary": 1}],
			"links": [{"link_doctype": "Customer", "link_name": customer}],
		}).insert(ignore_permissions=True)

		issue = frappe.get_doc({
			"doctype": "Issue",
			"subject": "_Test Issue From Contact",
			"raised_by": "Contact <issue_contact@example.com>",
		}).insert(ignore_permissions=True)
		self.assertEqual((issue.contact_person, issue.customer), (contact.name, customer))
		self.assertEqual(issue.company, frappe.db.get_default("Company"))

	def test_make_task(self):
		issue = make_issue(index=14)
		task = make_task(issue.name)
		self.assertEqual((task.doctype, task.subject), ("Task", issue.subject))

	@change_settings("Support Settings", {"track_service_level_agreement": 1})
	def test_reset_service_level_agreement(self):
		create_service_level_agreements_for_issues()
		issue = make_issue(datetime.datetime(2019, 3, 4, 12, 0), index=15)
		self.assertEqual(issue.response_by, datetime.datetime(2019, 3, 4, 16, 0))

		with change_settings("Support Settings", {"allow_resetting_service_level_agreement": 0}):
			self.assertRaisesRegex(
				frappe.ValidationError,
				"Allow Resetting",
				issue.reset_service_level_agreement,
				"_Test Reason",
				"Administrator",
			)

		with change_settings("Support Settings", {"allow_resetting_service_level_agreement": 1}):
			issue.reset_service_level_agreement("_Test Reason", "Administrator")

		# counted again from now
		self.assertGreater(issue.response_by, now_datetime())
		self.assertEqual(issue.agreement_fulfilled, "Ongoing")
		self.assertTrue(frappe.db.exists("Comment", {"reference_name": issue.name, "content": ["like", "%_Test Reason%"]}))


def make_issue(creation=None, customer=None, index=0):

	issue = frappe.get_doc({
		"doctype": "Issue",
		"subject": "Service Level Agreement Issue {0}".format(index),
		"customer": customer,
		"raised_by": "test@example.com",
		"description": "Service Level Agreement Issue",
		"creation": creation,
		"service_level_agreement_creation": creation,
	}).insert(ignore_permissions=True)

	return issue


def create_customer(name, customer_group, territory):

	create_customer_group(customer_group)
	create_territory(territory)

	customer = frappe.db.get_value("Customer", {"customer_name": name})
	if not customer:
		customer = frappe.get_doc({
			"doctype": "Customer",
			"customer_name": name,
			"customer_group": customer_group,
			"territory": territory,
		}).insert(ignore_permissions=True).name

	return customer


def create_customer_group(customer_group):

	if not frappe.db.exists("Customer Group", {"customer_group_name": customer_group}):
		frappe.get_doc({
			"doctype": "Customer Group",
			"customer_group_name": customer_group,
		}).insert(ignore_permissions=True)


def create_territory(territory):

	if not frappe.db.exists("Territory", {"territory_name": territory}):
		frappe.get_doc({
			"doctype": "Territory",
			"territory_name": territory,
		}).insert(ignore_permissions=True)
