# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase

from erpnext.hr.doctype.salary_structure.test_salary_structure import make_employee
from erpnext.hr.doctype.training_event.test_training_event import create_training_program, make_submitted_training_event


class TestTrainingResult(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		create_training_program("Basic Training")
		cls.employees = [make_employee("robert_loan@trainig.com"), make_employee("suzie.tan@trainig.com")]

	def test_submit_and_cancel_update_training_event(self):
		event = make_submitted_training_event(self.employees, "_Test Training Result Event")
		result = make_training_result(event, [self.employees[0]])

		event.reload()
		self.assertEqual(event.event_status, "Completed")
		self.assertEqual([d.status for d in event.employees], ["Completed", "Open"])

		result.cancel()

		event.reload()
		self.assertEqual(event.event_status, "Scheduled")
		self.assertEqual([d.status for d in event.employees], ["Open", "Open"])


def make_training_result(event, employees):
	return frappe.get_doc({
		"doctype": "Training Result",
		"training_event": event.name,
		"employees": [{"employee": employee, "hours": 2} for employee in employees],
	}).submit()
