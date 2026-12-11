# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate, nowdate

from erpnext.assets.doctype.asset_maintenance.asset_maintenance import calculate_next_due_date


class AssetMaintenanceLog(Document):
	def validate(self):
		if getdate(self.due_date) < getdate(nowdate()) and self.maintenance_status not in ["Completed", "Cancelled"]:
			self.maintenance_status = "Overdue"

		if self.maintenance_status == "Completed" and not self.completion_date:
			frappe.throw(_("Please select Completion Date for Completed Asset Maintenance Log"))

		if self.maintenance_status != "Completed" and self.completion_date:
			frappe.throw(_("Please select Maintenance Status as Completed or remove Completion Date"))

	def on_submit(self):
		if self.maintenance_status not in ["Completed", "Cancelled"]:
			frappe.throw(_("Maintenance Status has to be Cancelled or Completed to Submit"))
		self.update_maintenance_task()

	def update_maintenance_task(self):
		task = frappe.get_doc("Asset Maintenance Task", self.task)
		if self.maintenance_status == "Completed":
			if not task.last_completion_date or getdate(task.last_completion_date) != getdate(self.completion_date):
				task.last_completion_date = self.completion_date
				task.next_due_date = calculate_next_due_date(
					self.periodicity, end_date=task.end_date, last_completion_date=self.completion_date,
				)
				task.maintenance_status = "Planned"
				task.save()
		if self.maintenance_status == "Cancelled":
			# skips this occurrence: the next log is planned for the one after it
			task.next_due_date = calculate_next_due_date(
				self.periodicity, start_date=self.due_date or task.next_due_date, end_date=task.end_date,
			)
			task.maintenance_status = "Planned"
			task.save()
		asset_maintenance_doc = frappe.get_doc("Asset Maintenance", self.asset_maintenance)
		asset_maintenance_doc.save()


def update_asset_maintenance_log_status():
	frappe.db.set_value("Asset Maintenance Log", {
		"maintenance_status": "Planned",
		"due_date": ("<", getdate()),
	}, "maintenance_status", "Overdue", update_modified=False)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_maintenance_tasks(doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None):
	asset_maintenance_tasks = frappe.db.get_values("Asset Maintenance Task", {"parent": filters.get("asset_maintenance")}, "maintenance_task")
	return asset_maintenance_tasks
