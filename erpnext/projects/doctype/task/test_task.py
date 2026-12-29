# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_days, getdate, nowdate

from erpnext.projects.doctype.project.project_mappers import make_sales_order
from erpnext.projects.doctype.task.task import (
	CircularReferenceError,
	cancel_task,
	check_employee_attendance,
	complete_task,
	create_project_task,
	create_service_template_tasks,
	edit_task,
	get_running_timesheets,
	get_task_action_conditions,
	pause_task,
	reopen_task,
	resume_task,
	split_running_timelogs,
	split_task,
	start_task,
)
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.tests.utils import get_user_without_roles

EMPLOYEE = "_T-Employee-00001"
OTHER_EMPLOYEE = "_T-Employee-00002"
LABOUR_ITEM = "_Test Task Labour Item"
NON_SALES_ITEM = "_Test Task Non Sales Item"


class TestTask(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(LABOUR_ITEM, {"is_stock_item": 0, "stock_uom": "Hour"})
		make_item(NON_SALES_ITEM, {"is_stock_item": 0, "is_sales_item": 0})

		# The first assignment adds the _assign column, and the ALTER TABLE would commit inside a test
		if not frappe.db.has_column("Task", "_assign"):
			from frappe.database.schema import add_column

			add_column("Task", "_assign", "Text")

	def setUp(self):
		# Roll back each test, or a task left Working blocks the employee in the next one
		frappe.db.savepoint("before_test_task")
		self.addCleanup(frappe.db.rollback, save_point="before_test_task")
		# Tests send the assignment notification email at once, and sending it commits
		self.enterContext(patch("frappe.are_emails_muted", return_value=True))

	def test_circular_reference(self):
		task1 = create_task("_Test Task 1", add_days(nowdate(), -15), add_days(nowdate(), -10))
		task2 = create_task("_Test Task 2", add_days(nowdate(), 11), add_days(nowdate(), 15), task1.name)
		task3 = create_task("_Test Task 3", add_days(nowdate(), 11), add_days(nowdate(), 15), task2.name)

		task1.reload()
		task1.append("depends_on", {
			"task": task3.name,
		})

		self.assertRaises(CircularReferenceError, task1.save)

		task1.set("depends_on", [])
		task1.save()

		task4 = create_task("_Test Task 4", nowdate(), add_days(nowdate(), 15), task1.name)

		task3.append("depends_on", {
			"task": task4.name,
		})

	def test_reschedule_dependent_task(self):
		task1 = create_task("_Test Task 1", nowdate(), add_days(nowdate(), 10))

		task2 = create_task("_Test Task 2", add_days(nowdate(), 11), add_days(nowdate(), 15), task1.name)
		task2.get("depends_on")[0].project = "_Test Project"
		task2.save()

		task3 = create_task("_Test Task 3", add_days(nowdate(), 11), add_days(nowdate(), 15), task2.name)
		task3.get("depends_on")[0].project = "_Test Project"
		task3.save()

		task1.update({
			"exp_end_date": add_days(nowdate(), 20),
		})
		task1.save()

		self.assertEqual(frappe.db.get_value("Task", task2.name, "exp_start_date"),
			getdate(add_days(nowdate(), 21)))
		self.assertEqual(frappe.db.get_value("Task", task2.name, "exp_end_date"),
			getdate(add_days(nowdate(), 25)))

		self.assertEqual(frappe.db.get_value("Task", task3.name, "exp_start_date"),
			getdate(add_days(nowdate(), 26)))
		self.assertEqual(frappe.db.get_value("Task", task3.name, "exp_end_date"),
			getdate(add_days(nowdate(), 30)))

	def test_close_assignment(self):
		if not frappe.db.exists("Task", "Test Close Assignment"):
			task = frappe.new_doc("Task")
			task.subject = "Test Close Assignment"
			task.insert()

		def assign():
			from frappe.desk.form import assign_to
			assign_to.add({
				"assign_to": ["test@example.com"],
				"doctype": task.doctype,
				"name": task.name,
				"description": "Close this task",
			})

		def get_owner_and_status():
			return frappe.db.get_value("ToDo",
				filters={"reference_type": task.doctype, "reference_name": task.name,
					"description": "Close this task"},
				fieldname=("allocated_to", "status"), as_dict=True)

		assign()
		todo = get_owner_and_status()
		self.assertEqual(todo.allocated_to, "test@example.com")
		self.assertEqual(todo.status, "Open")

		# assignment should be
		task.load_from_db()
		task.status = "Completed"
		task.save()
		todo = get_owner_and_status()
		self.assertEqual(todo.allocated_to, "test@example.com")
		self.assertEqual(todo.status, "Closed")

	def test_overdue(self):
		task = create_task("Testing Overdue", add_days(nowdate(), -10), add_days(nowdate(), -5))

		from erpnext.projects.doctype.task.task import set_tasks_as_overdue
		set_tasks_as_overdue()

		self.assertEqual(frappe.db.get_value("Task", task.name, "is_overdue"), 1)

	def test_task_clocking(self):
		project = create_project()
		task = make_project_task(project, assigned_to=None)

		# Can't start without an assignee, and the message names the task
		with self.assertRaises(frappe.ValidationError) as cm:
			start_task(task.name)
		self.assertIn(task.name, str(cm.exception))

		task.assigned_to = EMPLOYEE
		task.save()
		self.assertEqual(task.assigned_to_name, "_Test Employee")

		start_task(task.name)
		task.reload()
		self.assertEqual(task.status, "Working")
		self.assertTrue(task.act_start_date)
		self.assertRaises(frappe.ValidationError, start_task, task.name)

		timesheets = get_running_timesheets(employee=EMPLOYEE, task=task.name)
		self.assertEqual(len(timesheets), 1)
		timesheet = frappe.get_doc("Timesheet", timesheets[0])
		self.assertEqual(timesheet.docstatus, 0)
		self.assertEqual(timesheet.company, project.company)
		self.assertEqual([(d.task, d.project, d.to_time) for d in timesheet.time_logs], [(task.name, project.name, None)])

		# The employee can only work on one task at a time
		other_task = make_project_task(project)
		self.assertRaises(frappe.ValidationError, start_task, other_task.name)

		self.assertRaises(frappe.ValidationError, resume_task, task.name)
		pause_task(task.name)
		task.reload()
		self.assertEqual(task.status, "On Hold")
		self.assertFalse(get_running_timesheets(employee=EMPLOYEE, task=task.name))
		self.assertRaises(frappe.ValidationError, pause_task, task.name)

		resume_task(task.name)
		task.reload()
		self.assertEqual(task.status, "Working")

		complete_task(task.name)
		task.reload()
		self.assertEqual(task.status, "Completed")
		self.assertEqual(task.progress, 100)
		self.assertEqual(getdate(task.finish_date), getdate())
		self.assertTrue(task.act_end_date)

		# Both time logs are in the same draft Timesheet, the last one completed
		timesheet.reload()
		self.assertEqual(len(timesheet.time_logs), 2)
		self.assertTrue(all(d.to_time for d in timesheet.time_logs))
		self.assertEqual([d.completed for d in timesheet.time_logs], [0, 1])

		self.assertRaises(frappe.ValidationError, complete_task, task.name)
		self.assertRaises(frappe.ValidationError, edit_task, task.name, "Edited")

		# A completed task reopens On Hold
		reopen_task(task.name)
		task.reload()
		self.assertEqual(task.status, "On Hold")
		self.assertFalse(task.finish_date)
		with self.assertRaises(frappe.ValidationError) as cm:
			reopen_task(task.name)
		self.assertIn("Cannot reopen", str(cm.exception))

	def test_finish_date_of_recompleted_task(self):
		task = make_project_task(create_project(), assigned_to=None)
		task.status = "Completed"
		task.finish_date = add_days(getdate(), -3)
		task.save()
		self.assertEqual(getdate(task.finish_date), add_days(getdate(), -3))

		reopen_task(task.name)
		complete_task(task.name)
		task.reload()
		self.assertEqual(getdate(task.finish_date), getdate())

	def test_assign_without_timesheet_permission(self):
		# Assigning a task looks up the employee's activity cost, which the user's Timesheet permission doesn't limit
		task = make_project_task(create_project(), assigned_to=None)
		task.assigned_to = EMPLOYEE
		task.flags.ignore_permissions = True

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		task.save()
		self.assertEqual(task.assigned_to_name, "_Test Employee")

	def test_cancel_and_reopen_task(self):
		project = create_project()
		task = make_project_task(project)

		cancel_task(task.name)
		task.reload()
		self.assertEqual(task.status, "Cancelled")
		self.assertRaises(frappe.ValidationError, cancel_task, task.name)

		# A cancelled task reopens Open
		reopen_task(task.name)
		task.reload()
		self.assertEqual(task.status, "Open")

	def test_split_running_timelogs(self):
		project = create_project()
		task = make_project_task(project)
		start_task(task.name)

		split_running_timelogs(employee=EMPLOYEE)

		timesheet = frappe.get_doc("Timesheet", get_running_timesheets(employee=EMPLOYEE, task=task.name)[0])
		self.assertEqual(len(timesheet.time_logs), 2)
		first, second = timesheet.time_logs
		self.assertTrue(first.to_time)
		self.assertEqual(second.from_time, first.to_time)
		self.assertIsNone(second.to_time)
		self.assertEqual(second.task, task.name)

	@change_settings("Projects Settings", {"require_attendance_for_task_start": 1})
	def test_start_requires_attendance(self):
		project = create_project()
		task = make_project_task(project)
		self.assertRaises(frappe.ValidationError, start_task, task.name)

		# Attendance is checked for the given date
		yesterday = add_days(nowdate(), -1)
		frappe.db.delete("Attendance", {"employee": EMPLOYEE, "attendance_date": yesterday})
		frappe.get_doc({
			"doctype": "Attendance",
			"employee": EMPLOYEE,
			"attendance_date": yesterday,
			"status": "Present",
			"company": "_Test Company",
		}).submit()
		self.assertTrue(check_employee_attendance(EMPLOYEE, date=yesterday))

	def test_create_and_edit_task(self):
		project = create_project()

		self.assertRaises(frappe.ValidationError, create_project_task, "", project=project.name)

		create_project_task("_Test Created Task", project=project.name, expected_time=2, expected_days=3,
			additional_values={"priority": "High"})
		task = frappe.get_last_doc("Task", {"project": project.name})
		self.assertEqual(task.subject, "_Test Created Task")
		self.assertEqual(task.expected_time, 2)
		self.assertEqual(task.priority, "High")
		self.assertEqual(task.company, project.company)
		self.assertEqual(getdate(task.exp_start_date), getdate())
		# The end date also skips holidays
		self.assertGreaterEqual(getdate(task.exp_end_date), getdate(add_days(task.exp_start_date, 2)))

		self.assertRaises(frappe.ValidationError, edit_task, task.name, "")

		edit_task(task.name, "_Test Edited Task", description="Edited", expected_time=3,
			exp_start_date=add_days(nowdate(), 1), exp_end_date=add_days(nowdate(), 5))
		task.reload()
		self.assertEqual(task.subject, "_Test Edited Task")
		self.assertEqual(task.description, "Edited")
		self.assertEqual(task.expected_time, 3)
		self.assertEqual(getdate(task.exp_start_date), getdate(add_days(nowdate(), 1)))
		self.assertEqual(getdate(task.exp_end_date), getdate(add_days(nowdate(), 5)))

		task.exp_end_date = nowdate()
		self.assertRaises(frappe.ValidationError, task.save)

	def test_task_validations(self):
		project = create_project()
		task = make_project_task(project)

		task.progress = 101
		self.assertRaises(frappe.ValidationError, task.save)
		task.reload()

		task.expected_time = -1
		self.assertRaises(frappe.ValidationError, task.save)
		task.reload()

		# Expected start date can't be before the project date
		task.exp_start_date = add_days(project.project_date, -1)
		task.exp_end_date = task.exp_start_date
		self.assertRaises(frappe.ValidationError, task.save)
		task.reload()

		# Completing a task needs its dependencies completed
		dependent_task = make_project_task(project, assigned_to=None)
		dependent_task.append("depends_on", {"task": task.name})
		dependent_task.save()
		dependent_task.status = "Completed"
		self.assertRaises(frappe.ValidationError, dependent_task.save)

		with change_settings("Projects Settings", {"expected_time_mandatory": 1}):
			self.assertRaises(frappe.ValidationError, make_project_task, project)

		# No new tasks, and no status changes, once the project is Ready to Close
		frappe.db.set_value("Project", project.name, "ready_to_close", 1)
		self.assertRaises(frappe.ValidationError, make_project_task, project)
		task.reload()
		task.status = "Working"
		self.assertRaises(frappe.ValidationError, task.save)

	def test_split_task(self):
		project = create_project(expected_start_date=add_days(nowdate(), -10))
		task = make_project_task(project, expected_time=4,
			exp_start_date=add_days(nowdate(), -5), exp_end_date=add_days(nowdate(), -3))

		split_task(task.name, expected_time=2)
		task.reload()
		self.assertEqual(task.expected_time, 2)

		new_task = frappe.get_last_doc("Task", {"project": project.name, "name": ["!=", task.name]})
		self.assertEqual(new_task.subject, task.subject)
		self.assertEqual(new_task.expected_time, 2)
		# Dates in the past move to today
		self.assertEqual(getdate(new_task.exp_start_date), getdate())
		self.assertEqual(getdate(new_task.exp_end_date), getdate())

	@change_settings("Projects Settings", {"restrict_expected_time": 1, "restrict_expected_time_override_role": None})
	def test_restricted_expected_time(self):
		project = create_project()
		task = make_project_task(project, expected_time=4, system_expected_time=1)
		self.assertFalse(get_task_action_conditions(task.name).change_expected_time)

		task.expected_time = 5
		self.assertRaises(frappe.ValidationError, task.save)
		task.reload()

		# Splitting may lower it, but not raise it
		self.assertRaises(frappe.ValidationError, split_task, task.name, expected_time=6)
		split_task(task.name, expected_time=3)
		task.reload()
		self.assertEqual(task.expected_time, 3)

		# System Expected Time can't be unset by the user
		task.system_expected_time = 0
		task.save()
		self.assertEqual(task.system_expected_time, 1)

	def test_task_action_conditions(self):
		project = create_project()
		task = make_project_task(project)

		conditions = get_task_action_conditions(task.name)
		self.assertTrue(conditions.start_task)
		self.assertTrue(conditions.cancel_task)
		self.assertTrue(conditions.split_task)
		self.assertFalse(conditions.pause_task)
		self.assertFalse(conditions.complete_task)

		start_task(task.name)
		conditions = get_task_action_conditions(task.name)
		self.assertFalse(conditions.start_task)
		self.assertFalse(conditions.cancel_task)
		self.assertTrue(conditions.pause_task)
		self.assertTrue(conditions.complete_task)

	def test_service_template_validations(self):
		template = make_service_template(do_not_save=True, sales_items=[{"applicable_item_code": NON_SALES_ITEM}])
		self.assertRaises(frappe.ValidationError, template.insert)

		template = make_service_template(do_not_save=True, consumable_items=[{"applicable_item_code": LABOUR_ITEM}])
		self.assertRaises(frappe.ValidationError, template.insert)

		template = make_service_template(do_not_save=True, applicable_item_groups=[
			{"applicable_item_group": "_Test Item Group"},
			{"applicable_item_group": "_Test Item Group"},
		])
		self.assertRaises(frappe.ValidationError, template.insert)

		template = make_service_template(do_not_save=True, due_after_delivery_date=-1)
		self.assertRaises(frappe.ValidationError, template.insert)

		template = make_service_template(do_not_save=True, includes_service_warranty=1)
		self.assertRaises(frappe.ValidationError, template.insert)

		next_template = make_service_template()
		template = make_service_template(do_not_save=True, next_service_template=next_template.name)
		self.assertRaises(frappe.ValidationError, template.insert)

		template = make_service_template(tasks=[{"subject": "_Test Template Task", "expected_days": 0}])
		self.assertEqual(template.tasks[0].expected_days, 1)
		self.assertEqual(template.next_due_after, 0)

	def test_service_template_tasks(self):
		template = make_service_template(
			service_template_name="_Test Service Template Name",
			tasks=[
				{"subject": "_Test Inspection", "expected_time": 1.5, "expected_days": 2},
				{"subject": "_Test Labour", "use_template_name": 1, "determine_time": 1, "expected_days": 1},
			],
			sales_items=[{"applicable_item_code": LABOUR_ITEM, "applicable_qty": 2, "applicable_uom": "Hour"}],
		)

		project_without_template = create_project()
		# The message is translated before the Project is put in
		with patch("erpnext.projects.doctype.task.task._", side_effect=lambda message, *args, **kwargs: message) as translate:
			self.assertRaises(frappe.ValidationError, create_service_template_tasks, project_without_template.name)
		translate.assert_any_call("No Service Template set in {0}")

		project = create_project(service_templates=[{"service_template": template.name}])
		self.assertEqual(project.service_templates[0].service_template_name, "_Test Service Template Name")

		create_service_template_tasks(project.name, exp_start_date=nowdate())
		tasks = get_project_tasks(project)
		self.assertEqual(len(tasks), 2)

		inspection, labour = tasks
		self.assertEqual(inspection.subject, "_Test Inspection")
		self.assertEqual(inspection.expected_time, 1.5)
		self.assertEqual(inspection.system_expected_time, 1)
		self.assertEqual(inspection.service_template, template.name)
		self.assertEqual(inspection.service_template_detail, project.service_templates[0].name)
		self.assertGreater(getdate(inspection.exp_end_date), getdate(inspection.exp_start_date))

		# Subject from the template name, expected time from the template's service item in Hours
		self.assertEqual(labour.subject, "_Test Service Template Name")
		self.assertEqual(labour.expected_time, 2)

		# Running it again creates nothing
		create_service_template_tasks(project.name)
		self.assertEqual(len(get_project_tasks(project)), 2)

		# A Service Template task can't move to another Project
		inspection = frappe.get_doc("Task", inspection.name)
		inspection.project = project_without_template.name
		self.assertRaises(frappe.ValidationError, inspection.save)

	def test_service_template_task_time_from_sales_order(self):
		template = make_service_template(
			tasks=[{"subject": "_Test Labour", "determine_time": 1, "expected_days": 1}],
			sales_items=[{"applicable_item_code": LABOUR_ITEM, "applicable_qty": 2, "applicable_uom": "Hour"}],
		)
		project = create_project(service_templates=[{"service_template": template.name}])

		so = make_sales_order(project.name)
		self.assertEqual([(d.item_code, d.qty, d.service_template) for d in so.items], [(LABOUR_ITEM, 2, template.name)])
		so.items[0].qty = 3
		so.items[0].rate = 100
		so.items[0].warehouse = "_Test Warehouse - _TC"
		so.delivery_date = nowdate()
		so.insert()
		so.submit()

		project.reload()
		self.assertEqual(project.service_templates[0].has_sales_order, 1)

		# A template with a Sales Order can't be removed from the Project
		project.service_templates = []
		self.assertRaises(frappe.ValidationError, project.save)

		# The ordered qty overrides the template's
		create_service_template_tasks(project.name)
		self.assertEqual([d.expected_time for d in get_project_tasks(project)], [3])


def create_task(subject, start=None, end=None, depends_on=None, project=None, save=True):
	if not frappe.db.exists("Task", subject):
		task = frappe.new_doc("Task")
		task.status = "Open"
		task.subject = subject
		task.exp_start_date = start or nowdate()
		task.exp_end_date = end or nowdate()
		task.project = project or "_Test Project"
		if save:
			task.save()
	else:
		task = frappe.get_doc("Task", subject)

	if depends_on:
		task.append("depends_on", {
			"task": depends_on,
		})
		if save:
			task.save()

	return task


def create_project(**args):
	# Imported here because test_project imports this module
	from erpnext.projects.doctype.project.test_project import create_project

	return create_project(**args)


def make_project_task(project, assigned_to=EMPLOYEE, **args):
	task = frappe.new_doc("Task")
	task.update({
		"subject": f"_Test Task {frappe.generate_hash(length=8)}",
		"project": project.name,
		"assigned_to": assigned_to,
	})
	task.update(args)
	task.insert()
	return task


def get_project_tasks(project):
	return frappe.get_all("Task", filters={"project": project.name}, fields=["*"], order_by="creation, subject")


def make_service_template(**args):
	args = frappe._dict(args)
	do_not_save = args.pop("do_not_save", False)

	if not frappe.db.exists("Service Template Category", "_Test Service Template Category"):
		frappe.get_doc({
			"doctype": "Service Template Category",
			"template_category": "_Test Service Template Category",
		}).insert()

	code = f"_Test Service Template {frappe.generate_hash(length=8)}"
	template = frappe.new_doc("Service Template")
	template.update({
		"service_template_code": code,
		"service_template_name": code,
		"service_template_category": "_Test Service Template Category",
	})
	template.update(args)

	if not do_not_save:
		template.insert()

	return template
