# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext.hr.doctype.employee.employee import get_employee_emails


class TrainingResult(Document):
	def validate(self):
		training_event = frappe.get_doc("Training Event", self.training_event)
		if training_event.docstatus != 1:
			frappe.throw(_("{0} must be submitted").format(_("Training Event")))

		self.employee_emails = ", ".join(get_employee_emails([d.employee
			for d in self.employees]))

	def on_submit(self):
		self.update_training_event_status()

	def on_cancel(self):
		self.update_training_event_status()

	def update_training_event_status(self):
		training_event = frappe.get_doc("Training Event", self.training_event)
		training_event.set_status(update=True)
		training_event.notify_update()


@frappe.whitelist()
def get_employees(training_event: str):
	doc = frappe.get_doc("Training Event", training_event)
	doc.check_permission("read")
	return doc.employees
