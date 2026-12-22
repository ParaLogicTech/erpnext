from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate


class TestHRUtils(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.hr.doctype.employee.test_employee import make_employee

		cls.manager = make_employee("test_hr_utils_manager@example.com", company="_Test Company")
		cls.employee = make_employee("test_hr_utils_employee@example.com", company="_Test Company")
		cls.trainee = make_employee("test_hr_utils_trainee@example.com", company="_Test Company")

	def setUp(self):
		frappe.db.savepoint("before_test_hr_utils")
		self.addCleanup(frappe.db.rollback, save_point="before_test_hr_utils")

	def test_transfer_fields(self):
		from erpnext.hr.utils import get_employee_transfer_fieldnames, get_employee_transfer_fields

		fields = {d.value: d.label for d in get_employee_transfer_fields()}
		self.assertEqual((fields["branch"], fields["reports_to"]), ("Branch", "Reports To"))

		# fields an app adds that the Employee doesn't have are left out
		with patch("erpnext.hr.utils.get_employee_transfer_fieldnames",
			return_value=[*get_employee_transfer_fieldnames(), "not_an_employee_field"]):
			self.assertNotIn("not_an_employee_field", {d.value for d in get_employee_transfer_fields()})

	def test_validate_dates(self):
		from erpnext.hr.utils import validate_dates

		frappe.db.set_value("Employee", self.employee, {"date_of_joining": "2026-01-01", "relieving_date": "2026-06-30"})
		doc = frappe._dict({"employee": self.employee})
		validate_dates(doc, "2026-02-01", "2026-02-05")

		tomorrow = add_days(nowdate(), 1)
		for from_date, to_date, kwargs, message in [
			("2026-02-05", "2026-02-01", {}, "To date can not be less than from date"),
			(tomorrow, tomorrow, {}, "Future dates not allowed"),
			("2025-12-31", "2026-02-01", {}, "less than employee's joining date"),
			("2026-06-01", "2026-07-01", {"allow_future_date": True}, "greater than employee's relieving date"),
		]:
			with self.subTest(message=message):
				self.assertRaisesRegex(frappe.ValidationError, message, validate_dates, doc, from_date, to_date, **kwargs)

	def test_validate_overlap(self):
		period = frappe.get_doc({
			"doctype": "Leave Period", "company": "_Test Company", "from_date": "2061-01-01", "to_date": "2061-12-31",
			"is_active": 1,
		}).insert()

		for from_date, to_date in [("2061-06-01", "2062-05-31"), ("2060-06-01", "2061-01-01"), ("2060-01-01", "2062-12-31")]:
			with self.subTest(from_date=from_date, to_date=to_date):
				overlapping = frappe.get_doc({
					"doctype": "Leave Period", "company": "_Test Company", "from_date": from_date, "to_date": to_date,
					"is_active": 1,
				})
				self.assertRaisesRegex(frappe.ValidationError, f"Leave Period exists between .*{period.name}.* for _Test Company",
					overlapping.insert)

		# another company, or a period after it
		frappe.get_doc({"doctype": "Leave Period", "company": "_Test Company 1", "from_date": "2061-01-01",
			"to_date": "2061-12-31", "is_active": 1}).insert()
		frappe.get_doc({"doctype": "Leave Period", "company": "_Test Company", "from_date": "2062-01-01",
			"to_date": "2062-12-31", "is_active": 1}).insert()

	def test_all_nodes(self):
		from erpnext.hr.utils import get_all_nodes

		method = "erpnext.hr.page.organization_chart.organization_chart.get_children"
		frappe.db.set_value("Employee", {
			"company": "_Test Company", "name": ["not in", [self.manager, self.employee, self.trainee]],
		}, "status", "Left")
		for employee, reports_to in [(self.employee, self.manager), (self.trainee, self.employee)]:
			employee = frappe.get_doc("Employee", employee)
			employee.reports_to = reports_to
			employee.save()

		# every level down the tree
		nodes = {d["parent"]: [c.id for c in d["data"]] for d in get_all_nodes(method, "_Test Company")}
		self.assertEqual(nodes, {self.manager: [self.employee], self.employee: [self.trainee]})

		# without a company, a node's children are still the ones reporting to it
		nodes = {d["parent"]: [c.id for c in d["data"]] for d in get_all_nodes(method, None)}
		self.assertEqual((nodes[self.manager], nodes[self.employee]), ([self.employee], [self.trainee]))

		self.assertRaises(frappe.PermissionError, get_all_nodes, "erpnext.hr.utils.get_employee_transfer_fieldnames",
			"_Test Company")
