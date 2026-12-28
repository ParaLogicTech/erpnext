# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_to_date, get_datetime, today

from erpnext.hr.doctype.salary_structure.test_salary_structure import make_employee


class TestTrainingEvent(IntegrationTestCase):
	def setUp(self):
		create_training_program("Basic Training")
		self.employees = [make_employee("robert_loan@trainig.com"), make_employee("suzie.tan@trainig.com")]

	def test_training_hours_and_emails(self):
		start_time = get_datetime(add_days(today(), 5))
		event = make_training_event(start_time, add_to_date(start_time, hours=2, minutes=30), self.employees)

		self.assertEqual(event.training_hours, 2.5)
		self.assertEqual(event.employee_emails, "robert_loan@trainig.com, suzie.tan@trainig.com")

	def test_end_time_after_start_time(self):
		start_time = get_datetime(add_days(today(), 5))
		for end_time in (start_time, add_to_date(start_time, hours=-1)):
			with self.subTest(end_time=end_time), self.assertRaisesRegex(frappe.ValidationError, "End time cannot be before"):
				make_training_event(start_time, end_time, self.employees)

	def test_status_from_results_and_feedback(self):
		from erpnext.hr.doctype.training_feedback.test_training_feedback import make_training_feedback
		from erpnext.hr.doctype.training_result.test_training_result import make_training_result

		event = make_submitted_training_event(self.employees, "_Test Training Event Status")
		make_training_result(event, self.employees)
		make_training_feedback(event, self.employees[1])

		event.reload()
		self.assertEqual(event.event_status, "Feedback Submitted")
		self.assertEqual([d.status for d in event.employees], ["Completed", "Feedback Submitted"])

	def test_cancelled_status_is_kept(self):
		from erpnext.hr.doctype.training_result.test_training_result import make_training_result

		event = make_submitted_training_event(self.employees, "_Test Training Event Cancelled")
		event.db_set("event_status", "Cancelled")
		make_training_result(event, self.employees)

		event.reload()
		self.assertEqual(event.event_status, "Cancelled")
		self.assertEqual([d.status for d in event.employees], ["Completed", "Completed"])


def make_training_event(start_time, end_time, employees, event_name="_Test Training Event"):
	return frappe.get_doc({
		"doctype": "Training Event",
		"event_name": event_name,
		"training_program": "Basic Training",
		"location": "Union Square",
		"introduction": "Welcome to the training",
		"start_time": start_time,
		"end_time": end_time,
		"employees": [{"employee": employee} for employee in employees],
	}).insert()


def make_submitted_training_event(employees, event_name):
	start_time = get_datetime(add_days(today(), -1))
	event = make_training_event(start_time, add_to_date(start_time, hours=2), employees, event_name)
	event.submit()
	return event


def create_training_program(training_program):
	if not frappe.db.get_value("Training Program", training_program):
		frappe.get_doc({
			"doctype": "Training Program",
			"training_program": training_program,
			"description": training_program,
		}).insert()
