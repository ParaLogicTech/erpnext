import frappe
from frappe.tests.utils import FrappeTestCase, change_settings

from erpnext.projects.report.project_wise_stock_tracking.project_wise_stock_tracking import execute
from erpnext.tests.utils import make_restricted_user


class TestProjectWiseStockTracking(FrappeTestCase):
	def test_costs_hidden_without_valuation_permission(self):
		frappe.get_doc({
			"doctype": "Project",
			"project_name": "_Test Project Wise Stock Tracking",
			"company": "_Test Company",
			"estimated_costing": 1234,
		}).insert()

		columns, data = execute()
		self.assertIn("Cost of Purchased Items:Currency:160", columns)
		self.assertIn(1234, data[[d[0] for d in data].index(get_project_name())])

		with change_settings("Stock Settings", {"restrict_stock_valuation_to_role": "Stock Manager"}):
			make_restricted_user(self, ["Service User"])
			columns, data = execute()
			frappe.set_user("Administrator")

		self.assertNotIn("Cost of Purchased Items:Currency:160", columns)
		self.assertNotIn("Cost of Issued Items:Currency:160", columns)
		self.assertNotIn("Project Value:Currency:120", columns)
		row = data[[d[0] for d in data].index(get_project_name())]
		self.assertEqual(len(row), len(columns))
		self.assertNotIn(1234, row)


def get_project_name():
	return frappe.db.get_value("Project", {"project_name": "_Test Project Wise Stock Tracking"})
