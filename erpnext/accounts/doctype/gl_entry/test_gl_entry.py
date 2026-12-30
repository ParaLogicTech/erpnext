# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from unittest.mock import patch

import frappe
from frappe.model.naming import parse_naming_series
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from erpnext.accounts.doctype.accounting_period.test_accounting_period import create_accounting_period
from erpnext.accounts.doctype.gl_entry.gl_entry import AccountsFrozen
from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry


class TestGLEntry(FrappeTestCase):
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
		frappe.db.set_value("Company", "_Test Company", "accounts_frozen_till_date", frozen_date)
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", "Accounts Manager")

		frozen_entry = self.make_draft(frozen_date)
		self.assertEqual(self.count_warnings(frozen_entry.submit), 1)
		self.assertEqual(self.count_warnings(frozen_entry.cancel), 1)

		open_entry = self.make_draft(open_date)
		self.assertEqual(self.count_warnings(open_entry.submit), 0)
		self.assertEqual(self.count_warnings(open_entry.cancel), 0)

		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", None)
		self.assertRaises(AccountsFrozen, self.make_draft(frozen_date).submit)

	def test_accounts_are_frozen_per_company(self):
		frozen_date = add_days(nowdate(), -3)
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", None)
		frappe.db.set_value("Company", "_Test Company 1", "accounts_frozen_till_date", frozen_date)

		self.make_draft(frozen_date).submit()

		frappe.db.set_value("Company", "_Test Company", "accounts_frozen_till_date", add_days(frozen_date, -1))
		self.make_draft(frozen_date).submit()

		frappe.db.set_value("Company", "_Test Company", "accounts_frozen_till_date", frozen_date)
		self.assertRaises(AccountsFrozen, self.make_draft(frozen_date).submit)

	def test_saving_a_draft_in_a_frozen_or_closed_period_warns(self):
		frozen_date, open_date = add_days(nowdate(), -3), add_days(nowdate(), -2)
		frappe.db.set_value("Company", "_Test Company", "accounts_frozen_till_date", frozen_date)
		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", None)

		draft = self.make_draft(open_date)
		self.assertEqual(self.get_draft_warnings(draft.save), [])

		draft.posting_date = frozen_date
		warnings = self.get_draft_warnings(draft.save)
		self.assertEqual(len(warnings), 1)
		self.assertIn("frozen up to", warnings[0])
		self.assertIn("can't be submitted", warnings[0])

		with patch.object(draft, "makes_ledger_entries", return_value=False):
			self.assertEqual(self.get_draft_warnings(draft.save), [])

		frappe.db.set_single_value("Accounts Settings", "frozen_accounts_modifier", "Accounts Manager")
		self.assertIn("role allows", self.get_draft_warnings(draft.save)[0])
		self.assertEqual(self.get_draft_warnings(draft.submit), [])

		period = create_accounting_period(period_name="_Test Closed Period", start_date=open_date, end_date=open_date)
		period.closed_documents[0].document_type = "Journal Entry"
		period.insert()
		self.addCleanup(frappe.local.cache.pop, "get_closed_accounting_period", None)
		self.addCleanup(period.delete)
		frappe.local.cache.pop("get_closed_accounting_period", None)
		draft = self.make_draft(open_date)
		warnings = self.get_draft_warnings(draft.save)
		self.assertIn(period.name, warnings[0])
		self.assertIn("can't be submitted", warnings[0])

	def get_draft_warnings(self, method):
		frappe.clear_messages()
		method()
		return [d.message for d in frappe.get_message_log() if d.get("title") == "Closed or Frozen Period"]

	def make_draft(self, posting_date):
		return make_journal_entry("_Test Account Cost for Goods Sold - _TC", "_Test Bank - _TC", 100,
			"_Test Cost Center - _TC", posting_date=posting_date, submit=False)

	def count_warnings(self, method):
		frappe.clear_messages()
		# a new request
		frappe.local.request_cache.clear()
		method()
		return len([d for d in frappe.get_message_log() if d.get("title") == "Frozen Period"])
