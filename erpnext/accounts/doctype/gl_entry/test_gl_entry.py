# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe.model.naming import parse_naming_series
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from erpnext.accounts.doctype.gl_entry.gl_entry import AccountsFrozen
from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry


class TestGLEntry(IntegrationTestCase):
	def test_round_off_entry(self):
		frappe.db.set_value("Company", "_Test Company", "round_off_account", "_Test Write Off - _TC")
		frappe.db.set_value("Company", "_Test Company", "round_off_cost_center", "_Test Cost Center - _TC")

		jv = make_journal_entry("_Test Account Cost for Goods Sold - _TC",
			"_Test Bank - _TC", 100, "_Test Cost Center - _TC", submit=False)

		jv.get("accounts")[0].debit = 100.01
		jv.flags.ignore_validate = True
		jv.submit()

		round_off_entry = frappe.db.sql("""select name from `tabGL Entry`
			where voucher_type='Journal Entry' and voucher_no = %s
			and account='_Test Write Off - _TC' and cost_center='_Test Cost Center - _TC'
			and debit = 0 and credit = '.01'""", jv.name)

		self.assertTrue(round_off_entry)

	def test_user_who_may_change_a_frozen_period_gets_a_warning(self):
		frozen_date, open_date = add_days(nowdate(), -3), add_days(nowdate(), -2)
		frappe.db.set_single_value("Accounts Settings", {
			"acc_frozen_upto": frozen_date,
			"frozen_accounts_modifier": "Accounts Manager",
		})

		frozen_entry = self.make_draft(frozen_date)
		self.assertEqual(self.count_warnings(frozen_entry.submit), 1)
		self.assertEqual(self.count_warnings(frozen_entry.cancel), 1)

		open_entry = self.make_draft(open_date)
		self.assertEqual(self.count_warnings(open_entry.submit), 0)
		self.assertEqual(self.count_warnings(open_entry.cancel), 0)

		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", None)
		self.assertRaises(AccountsFrozen, self.make_draft(frozen_date).submit)

	def make_draft(self, posting_date):
		return make_journal_entry("_Test Account Cost for Goods Sold - _TC", "_Test Bank - _TC", 100,
			"_Test Cost Center - _TC", posting_date=posting_date, submit=False)

	def count_warnings(self, method):
		frappe.clear_messages()
		# a new request
		frappe.local.request_cache.clear()
		method()
		return len([d for d in frappe.get_message_log() if d.get("title") == "Frozen Period"])
