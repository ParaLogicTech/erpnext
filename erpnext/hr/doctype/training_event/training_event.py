# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, time_diff_in_hours, time_diff_in_seconds

from erpnext.hr.doctype.employee.employee import get_employee_emails


class TrainingEvent(Document):
	def validate(self):
		self.set_employee_emails()
		self.validate_period()
		self.set_training_hours()

	def set_employee_emails(self):
		self.employee_emails = ", ".join(get_employee_emails([d.employee
			for d in self.employees]))

	def validate_period(self):
		if time_diff_in_seconds(self.end_time, self.start_time) <= 0:
			frappe.throw(_("End time cannot be before start time"))

	def set_training_hours(self):
		if self.start_time and self.end_time:
			self.training_hours = flt(
				time_diff_in_hours(self.end_time, self.start_time),
				self.precision("training_hours"),
			)

	def set_status(self, update=False, update_modified=True):
		result_employees = frappe.db.sql_list("""
			select tre.employee
			from `tabTraining Result Employee` tre
			inner join `tabTraining Result` tr on tr.name = tre.parent
			where tr.docstatus = 1 and tr.training_event = %s
		""", self.name)

		feedback_employees = frappe.get_all("Training Feedback", filters={
			"training_event": self.name,
			"docstatus": 1,
		}, pluck="employee")

		for d in self.employees:
			if d.employee in feedback_employees:
				d.status = "Feedback Submitted"
			elif d.employee in result_employees:
				d.status = "Completed"
			elif d.status in ("Completed", "Feedback Submitted"):
				d.status = "Open"

			if update:
				d.db_set("status", d.status, update_modified=update_modified)

		# Cancelled is set by the user
		if self.event_status != "Cancelled":
			attendee_statuses = [d.status for d in self.employees]
			if "Feedback Submitted" in attendee_statuses:
				self.event_status = "Feedback Submitted"
			elif "Completed" in attendee_statuses:
				self.event_status = "Completed"
			else:
				self.event_status = "Scheduled"

			if update:
				self.db_set("event_status", self.event_status, update_modified=update_modified)


@frappe.whitelist()
def make_training_result(source_name: str, target_doc: str | Document | None = None):
	from frappe.model.mapper import get_mapped_doc

	def postprocess(source, target):
		for row in (target.employees or []):
			row.hours = flt(source.training_hours)

	mapping = {
		"Training Event": {
			"doctype": "Training Result",
			"field_map": {
				"name": "training_event",
			},
		},
		"Training Event Employee": {
			"doctype": "Training Result Employee",
		},
	}

	target_doc = get_mapped_doc(
		"Training Event",
		source_name,
		mapping,
		target_doc=target_doc,
		postprocess=postprocess,
	)

	return target_doc


@frappe.whitelist()
def make_training_feedback(source_name: str, target_doc: str | Document | None = None):
	from frappe.model.mapper import get_mapped_doc

	def postprocess(source, target):
		if source.employees and len(source.employees) == 1:
			target.employee = source.employees[0].employee

	mapping = {
		"Training Event": {
			"doctype": "Training Feedback",
			"field_map": {
				"name": "training_event",
				"event_name": "event_name",
			},
		},
	}

	target_doc = get_mapped_doc(
		"Training Event",
		source_name,
		mapping,
		target_doc=target_doc,
		postprocess=postprocess,
	)

	return target_doc
