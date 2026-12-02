# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate

from erpnext.accounts.report.budget_variance_report.budget_variance_report import get_period_date_ranges


class TestBudgetVarianceReport(FrappeTestCase):
	def test_period_date_ranges_from_year_start_date(self):
		ranges = get_period_date_ranges("Quarterly", year_start_date="2026-04-01")

		self.assertEqual(ranges, [
			[getdate("2026-04-01"), getdate("2026-06-30")],
			[getdate("2026-07-01"), getdate("2026-09-30")],
			[getdate("2026-10-01"), getdate("2026-12-31")],
			[getdate("2027-01-01"), getdate("2027-03-31")],
		])
