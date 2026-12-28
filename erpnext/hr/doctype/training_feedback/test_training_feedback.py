# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

from erpnext.hr.doctype.salary_structure.test_salary_structure import make_employee
from erpnext.hr.doctype.training_event.test_training_event import create_training_program, make_submitted_training_event


class TestTrainingFeedback(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		create_training_program("Basic Training")
		cls.employees = [make_employee("robert_loan@trainig.com"), make_employee("suzie.tan@trainig.com")]

	def test_submit_and_cancel_update_training_event(self):
		event = make_submitted_training_event(self.employees, "_Test Training Feedback Event")
		feedback = make_training_feedback(event, self.employees[0])

		event.reload()
		self.assertEqual(event.event_status, "Feedback Submitted")
		self.assertEqual([d.status for d in event.employees], ["Feedback Submitted", "Open"])

		feedback.cancel()

		event.reload()
		self.assertEqual(event.event_status, "Scheduled")
		self.assertEqual([d.status for d in event.employees], ["Open", "Open"])


def make_training_feedback(event, employee):
	return frappe.get_doc({
		"doctype": "Training Feedback",
		"training_event": event.name,
		"employee": employee,
		"feedback": "Useful",
	}).submit()
