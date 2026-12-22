import frappe
from frappe.tests import IntegrationTestCase

from erpnext.regional.pakistan.setup import setup

REPORTS = ["FBR Sales Tax Report", "FBR Advance Tax Report", "SRB Service Tax Report"]


class TestPakistanSetup(IntegrationTestCase):
	def test_report_roles(self):
		frappe.db.delete("Custom Role", {"report": ("in", REPORTS)})

		setup()
		setup()

		custom_roles = frappe.get_all("Custom Role", {"report": ("in", REPORTS)}, ["name", "report"])
		self.assertEqual(sorted(d.report for d in custom_roles), sorted(REPORTS))
		for d in custom_roles:
			roles = [r.role for r in frappe.get_doc("Custom Role", d.name).roles]
			self.assertEqual(roles, ["Accounts User", "Accounts Manager", "Auditor"])
