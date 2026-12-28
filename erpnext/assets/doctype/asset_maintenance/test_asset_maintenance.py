# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, get_last_day, getdate, nowdate

from erpnext.assets.doctype.asset_maintenance.asset_maintenance import calculate_next_due_date
from erpnext.stock.doctype.purchase_receipt.test_purchase_receipt import make_purchase_receipt


class TestAssetMaintenance(IntegrationTestCase):
	def setUp(self):
		set_depreciation_settings_in_company()
		create_asset_data()
		create_maintenance_team()

	def test_create_asset_maintenance(self):
		pr = make_purchase_receipt(item_code="Photocopier",
			qty=1, rate=100000.0, location="Test Location")

		asset_name = frappe.db.get_value("Asset", {"purchase_receipt": pr.name}, "name")
		asset_doc = frappe.get_doc("Asset", asset_name)
		month_end_date = get_last_day(nowdate())

		purchase_date = nowdate() if nowdate() != month_end_date else add_days(nowdate(), -15)

		asset_doc.available_for_use_date = purchase_date
		asset_doc.purchase_date = purchase_date

		asset_doc.calculate_depreciation = 1
		asset_doc.append("finance_books", {
			"expected_value_after_useful_life": 200,
			"depreciation_method": "Straight Line",
			"total_number_of_depreciations": 3,
			"frequency_of_depreciation": 10,
			"depreciation_start_date": month_end_date,
		})

		asset_doc.save()

		asset_maintenance = frappe.get_doc({
			"doctype": "Asset Maintenance",
			"asset_name": asset_name,
			"maintenance_team": "Team Awesome",
			"company": "_Test Company",
			"asset_maintenance_tasks": get_maintenance_tasks(),
		}).insert()

		next_due_date = calculate_next_due_date("Monthly", nowdate())
		self.assertEqual(getdate(asset_maintenance.asset_maintenance_tasks[0].next_due_date), getdate(next_due_date))

		# Saving the maintenance creates a log for each task
		asset_maintenance_log = frappe.get_doc("Asset Maintenance Log", {
			"asset_maintenance": asset_maintenance.name,
			"task_name": "Change Oil",
		})
		asset_maintenance_log.update({"completion_date": nowdate(), "maintenance_status": "Completed"})
		asset_maintenance_log.submit()

		asset_maintenance.reload()
		next_due_date = calculate_next_due_date("Monthly", nowdate())
		self.assertEqual(getdate(asset_maintenance.asset_maintenance_tasks[0].next_due_date), getdate(next_due_date))

	def test_next_due_date(self):
		self.assertEqual(calculate_next_due_date("Monthly", "2026-01-10"), getdate("2026-02-10"))
		self.assertEqual(calculate_next_due_date("Quarterly", "2026-01-10", "2026-12-31"), getdate("2026-04-10"))
		self.assertEqual(calculate_next_due_date("Monthly", "2026-01-10", "2026-02-10"), getdate("2026-02-10"))
		self.assertEqual(calculate_next_due_date("Monthly", "2026-01-10", "2026-02-09"), "")

		# the later of the start and the last completion, whether given as strings or dates
		self.assertEqual(calculate_next_due_date("Weekly", "2026-01-10", None, getdate("2026-03-02")), getdate("2026-03-09"))
		self.assertEqual(calculate_next_due_date("Weekly", getdate("2026-03-10"), None, "2026-03-02"), getdate("2026-03-17"))
		self.assertEqual(calculate_next_due_date("Daily"), getdate(add_days(nowdate(), 1)))

	def test_task_with_end_date(self):
		start_date = add_days(nowdate(), -10)
		asset_maintenance = make_asset_maintenance([
			get_task("Change Oil", "Monthly", start_date, end_date=add_months(start_date, 6)),
			get_task("Check Gears", "Yearly", start_date, end_date=add_months(start_date, 6)),
		])

		tasks = asset_maintenance.asset_maintenance_tasks
		self.assertEqual(getdate(tasks[0].next_due_date), getdate(add_months(start_date, 1)))
		self.assertFalse(tasks[1].next_due_date)
		self.assertEqual(get_open_logs(asset_maintenance), [(tasks[0].name, getdate(add_months(start_date, 1)))])


def make_asset_maintenance(tasks):
	pr = make_purchase_receipt(item_code="Photocopier", qty=1, rate=100000.0, location="Test Location")
	return frappe.get_doc({
		"doctype": "Asset Maintenance",
		"asset_name": frappe.db.get_value("Asset", {"purchase_receipt": pr.name}),
		"maintenance_team": "Team Awesome",
		"company": "_Test Company",
		"asset_maintenance_tasks": tasks,
	}).insert()


def get_task(maintenance_task, periodicity, start_date, end_date=None):
	return {
		"maintenance_task": maintenance_task,
		"start_date": start_date,
		"end_date": end_date,
		"periodicity": periodicity,
		"maintenance_type": "Preventive Maintenance",
		"maintenance_status": "Planned",
		"assign_to": "marcus@abc.com",
	}


def get_open_logs(asset_maintenance):
	return [tuple(d) for d in frappe.get_all("Asset Maintenance Log", {
		"asset_maintenance": asset_maintenance.name,
		"maintenance_status": ("in", ["Planned", "Overdue"]),
	}, ["task", "due_date"], order_by="due_date", as_list=True)]


def create_asset_data():
	if not frappe.db.exists("Asset Category", "Equipment"):
		create_asset_category()

	if not frappe.db.exists("Location", "Test Location"):
		frappe.get_doc({
			"doctype": "Location",
			"location_name": "Test Location",
		}).insert()

	if not frappe.db.exists("Item", "Photocopier"):
		meta = frappe.get_meta("Asset")
		naming_series = meta.get_field("naming_series").options
		frappe.get_doc({
			"doctype": "Item",
			"item_code": "Photocopier",
			"item_name": "Photocopier",
			"item_group": "All Item Groups",
			"company": "_Test Company",
			"is_fixed_asset": 1,
			"is_stock_item": 0,
			"asset_category": "Equipment",
			"auto_create_assets": 1,
			"asset_naming_series": naming_series,
		}).insert()


def create_maintenance_team():
	user_list = ["marcus@abc.com", "thalia@abc.com", "mathias@abc.com"]
	if not frappe.db.exists("Role", "Technician"):
		frappe.get_doc({"doctype": "Role", "role_name": "Technician"}).insert()
	for user in user_list:
		if not frappe.db.get_value("User", user):
			frappe.get_doc({
				"doctype": "User",
				"email": user,
				"first_name": user,
				"new_password": "password",
				"roles": [{"doctype": "Has Role", "role": "Technician"}],
			}).insert()

	if not frappe.db.exists("Asset Maintenance Team", "Team Awesome"):
		frappe.get_doc({
			"doctype": "Asset Maintenance Team",
			"maintenance_manager": "marcus@abc.com",
			"maintenance_team_name": "Team Awesome",
			"company": "_Test Company",
			"maintenance_team_members": get_maintenance_team(user_list),
		}).insert()


def get_maintenance_team(user_list):
	return [{"team_member": user,
			"full_name": user,
			"maintenance_role": "Technician",
			}
		for user in user_list[1:]]


def get_maintenance_tasks():
	return [{"maintenance_task": "Change Oil",
			"start_date": nowdate(),
			"periodicity": "Monthly",
			"maintenance_type": "Preventive Maintenance",
			"maintenance_status": "Planned",
			"assign_to": "marcus@abc.com",
			},
			{"maintenance_task": "Check Gears",
			"start_date": nowdate(),
			"periodicity": "Yearly",
			"maintenance_type": "Calibration",
			"maintenance_status": "Planned",
			"assign_to": "thalia@abc.com",
			},
		]


def create_asset_category():
	asset_category = frappe.new_doc("Asset Category")
	asset_category.asset_category_name = "Equipment"
	asset_category.total_number_of_depreciations = 3
	asset_category.frequency_of_depreciation = 3
	asset_category.append("accounts", {
		"company_name": "_Test Company",
		"fixed_asset_account": "_Test Fixed Asset - _TC",
		"accumulated_depreciation_account": "_Test Accumulated Depreciations - _TC",
		"depreciation_expense_account": "_Test Depreciations - _TC",
	})
	asset_category.insert()


def set_depreciation_settings_in_company():
	company = frappe.get_doc("Company", "_Test Company")
	company.accumulated_depreciation_account = "_Test Accumulated Depreciations - _TC"
	company.depreciation_expense_account = "_Test Depreciations - _TC"
	company.disposal_account = "_Test Gain/Loss on Asset Disposal - _TC"
	company.depreciation_cost_center = "_Test Cost Center - _TC"
	company.save()

	# Enable booking asset depreciation entry automatically
	frappe.db.set_single_value("Accounts Settings", "book_asset_depreciation_entry_automatically", 1)
