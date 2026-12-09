import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.setup.setup_wizard.operations.company_setup import create_email_digest


class TestCompanySetup(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_company_setup")
		self.addCleanup(frappe.db.rollback, save_point="before_test_company_setup")

	def test_email_digests_start_disabled(self):
		weekly = "Default Weekly Digest - _Test Company"
		frappe.db.delete("Email Digest", {"name": ["in", (weekly, "Scheduler Errors")]})

		create_email_digest()
		# again, e.g. when a company is added later
		create_email_digest()

		self.assertEqual(frappe.db.get_value("Email Digest", weekly, ["enabled", "income", "frequency"]), (0, 1, "Weekly"))
		self.assertEqual(frappe.db.get_value("Email Digest", "Scheduler Errors", ["enabled", "frequency"]), (0, "Daily"))
