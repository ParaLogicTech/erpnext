# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, add_months, get_first_day, getdate, nowdate

from erpnext.assets.doctype.asset_maintenance.test_asset_maintenance import (
	create_asset_data,
	create_maintenance_team,
	get_open_logs,
	get_task,
	make_asset_maintenance,
	set_depreciation_settings_in_company,
)
from erpnext.assets.doctype.asset_maintenance_log.asset_maintenance_log import update_asset_maintenance_log_status


class TestAssetMaintenanceLog(FrappeTestCase):
	def setUp(self):
		set_depreciation_settings_in_company()
		create_asset_data()
		create_maintenance_team()

	def test_completion_plans_the_next_occurrence(self):
		start_date = add_months(nowdate(), -2)
		end_date = add_months(nowdate(), 1)
		asset_maintenance = make_asset_maintenance([get_task("Change Oil", "Monthly", start_date, end_date)])
		task = asset_maintenance.asset_maintenance_tasks[0]

		complete_log(asset_maintenance, task, nowdate())
		task.reload()
		self.assertEqual(getdate(task.last_completion_date), getdate(nowdate()))
		self.assertEqual(getdate(task.next_due_date), getdate(end_date))
		self.assertEqual(get_open_logs(asset_maintenance), [(task.name, getdate(end_date))])

		# the next occurrence would be after the end date
		complete_log(asset_maintenance, task, add_days(nowdate(), 1))
		task.reload()
		self.assertFalse(task.next_due_date)
		self.assertEqual(get_open_logs(asset_maintenance), [])

	def test_cancelling_skips_the_occurrence(self):
		start_date = get_first_day(add_months(nowdate(), -1))
		asset_maintenance = make_asset_maintenance([
			get_task("Change Oil", "Monthly", start_date, add_months(start_date, 2)),
		])
		task = asset_maintenance.asset_maintenance_tasks[0]

		cancel_log(asset_maintenance, task)
		task.reload()
		self.assertEqual(getdate(task.next_due_date), getdate(add_months(start_date, 2)))
		self.assertEqual(task.maintenance_status, "Planned")
		self.assertFalse(task.last_completion_date)
		self.assertEqual(get_open_logs(asset_maintenance), [(task.name, getdate(add_months(start_date, 2)))])

		cancel_log(asset_maintenance, task)
		frappe.get_doc("Asset Maintenance", asset_maintenance.name).save()
		task.reload()
		self.assertFalse(task.next_due_date)
		self.assertEqual(get_open_logs(asset_maintenance), [])

	def test_logs_past_due_become_overdue(self):
		asset_maintenance = make_asset_maintenance([
			get_task("Change Oil", "Monthly", nowdate()),
			get_task("Check Gears", "Monthly", add_days(nowdate(), -20)),
		])
		due_log, later_log = [get_log(asset_maintenance, task) for task in asset_maintenance.asset_maintenance_tasks]
		frappe.db.set_value("Asset Maintenance Log", due_log, "due_date", add_days(nowdate(), -1))

		update_asset_maintenance_log_status()
		self.assertEqual(frappe.db.get_value("Asset Maintenance Log", due_log, "maintenance_status"), "Overdue")
		self.assertEqual(frappe.db.get_value("Asset Maintenance Log", later_log, "maintenance_status"), "Planned")

		complete_log(asset_maintenance, asset_maintenance.asset_maintenance_tasks[0], nowdate())
		update_asset_maintenance_log_status()
		self.assertEqual(frappe.db.get_value("Asset Maintenance Log", due_log, "maintenance_status"), "Completed")


def get_log(asset_maintenance, task):
	return frappe.db.get_value("Asset Maintenance Log", {
		"asset_maintenance": asset_maintenance.name,
		"task": task.name,
		"maintenance_status": ("in", ["Planned", "Overdue"]),
	})


def complete_log(asset_maintenance, task, completion_date):
	log = frappe.get_doc("Asset Maintenance Log", get_log(asset_maintenance, task))
	log.update({"maintenance_status": "Completed", "completion_date": completion_date})
	log.submit()


def cancel_log(asset_maintenance, task):
	log = frappe.get_doc("Asset Maintenance Log", get_log(asset_maintenance, task))
	log.maintenance_status = "Cancelled"
	log.submit()
