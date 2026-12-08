# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors and Contributors
# See license.txt

import datetime
from datetime import timedelta

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import get_datetime, now_datetime

from erpnext.support.doctype.issue.issue import make_issue_from_communication
from erpnext.support.doctype.service_level_agreement.test_service_level_agreement import (
	create_service_level_agreements_for_issues,
)
from erpnext.tests.utils import get_user_without_roles


class TestIssue(FrappeTestCase):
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

		issue.status = "Closed"
		issue.save()

		self.assertEqual(issue.agreement_fulfilled, "Fulfilled")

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

	if not frappe.db.exists("Customer", {"customer_name": name}):
		frappe.get_doc({
			"doctype": "Customer",
			"customer_name": name,
			"customer_group": customer_group,
			"territory": territory,
		}).insert(ignore_permissions=True)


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
