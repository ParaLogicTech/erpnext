# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class Operation(Document):
	def validate(self):
		if not self.description:
			self.description = self.name

		if self.plan_job_cards or self.track_time:
			self.auto_submit_job_card = 0
