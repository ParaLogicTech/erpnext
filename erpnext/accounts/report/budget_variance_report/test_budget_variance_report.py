# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate

from erpnext.accounts.doctype.budget.test_budget import make_budget
from erpnext.accounts.report.budget_variance_report.budget_variance_report import execute, get_period_date_ranges
from erpnext.tests.utils import make_restricted_user


class TestBudgetVarianceReport(IntegrationTestCase):
	def test_period_date_ranges_from_year_start_date(self):
		ranges = get_period_date_ranges("Quarterly", year_start_date="2026-04-01")

		self.assertEqual(ranges, [
			[getdate("2026-04-01"), getdate("2026-06-30")],
			[getdate("2026-07-01"), getdate("2026-09-30")],
			[getdate("2026-10-01"), getdate("2026-12-31")],
			[getdate("2027-01-01"), getdate("2027-03-31")],
		])

	def test_user_permissions(self):
		frappe.db.savepoint("before_test_budget_variance_user_permissions")
		self.addCleanup(frappe.db.rollback, save_point="before_test_budget_variance_user_permissions")
		make_budget(budget_against="Cost Center")

		def get_dimensions():
			data = execute(frappe._dict({
				"company": "_Test Company",
				"from_fiscal_year": "_Test Fiscal Year 2013",
				"to_fiscal_year": "_Test Fiscal Year 2013",
				"period": "Yearly",
				"budget_against": "Cost Center",
				"budget_against_filter": [],
			}))[1]
			return {row[0] for row in data}

		self.assertIn("_Test Cost Center - _TC", get_dimensions())

		make_restricted_user(self, ["Accounts User"], "Cost Center", "_Test Cost Center 2 - _TC")
		self.assertNotIn("_Test Cost Center - _TC", get_dimensions())
