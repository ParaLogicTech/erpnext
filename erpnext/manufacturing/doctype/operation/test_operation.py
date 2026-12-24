# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

test_records = frappe.get_test_records("Operation")


class TestOperation(IntegrationTestCase):
	def test_auto_submit_only_without_planning_and_time_tracking(self):
		operation = frappe.get_doc({"doctype": "Operation", "name": "_Test Operation Auto Submit"})
		operation.insert()
		self.assertEqual((operation.plan_job_cards, operation.track_time, operation.auto_submit_job_card), (0, 0, 1))

		operation.track_time = 1
		operation.save()
		self.assertEqual(operation.auto_submit_job_card, 0)
