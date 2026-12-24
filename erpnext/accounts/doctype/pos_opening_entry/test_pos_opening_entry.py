# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import datetime

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_time, getdate, nowdate

from erpnext.accounts.doctype.pos_closing_entry.test_pos_closing_entry import (
	POS_PROFILE,
	make_opening_entry,
	make_test_pos_profile,
)
from erpnext.accounts.doctype.pos_opening_entry.pos_opening_entry import (
	get_pos_opening_entry,
	get_pos_profile_details,
)

POS_BRANCH = "_Test POS Opening Branch"


class TestPOSOpeningEntry(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_pos_opening")
		self.addCleanup(frappe.db.rollback, save_point="before_test_pos_opening")
		# POS Profile caches outlive the rollback
		self.addCleanup(frappe.clear_document_cache, "POS Profile", POS_PROFILE)

		if not frappe.db.exists("Branch", POS_BRANCH):
			frappe.get_doc({"doctype": "Branch", "branch": POS_BRANCH}).insert()
		self.profile = make_test_pos_profile(branch=POS_BRANCH)

	def test_period(self):
		opening = make_opening_entry(self.profile, 100, period_start_date=add_days(nowdate(), -3))
		# The start is when it's opened, and the end is set when it's closed
		self.assertEqual((getdate(opening.period_start_date), opening.period_end_date), (getdate(), None))
		self.assertTrue(opening.period_start_time)
		self.assertEqual((opening.company, opening.branch), (self.profile.company, POS_BRANCH))

		# An amendment keeps the original start
		opening.db_set({"period_start_date": add_days(nowdate(), -1), "period_start_time": "09:00:00"})
		opening.reload()
		opening.cancel()
		amended = frappe.copy_doc(opening)
		amended.docstatus = 0
		amended.amended_from = opening.name
		amended.insert()
		self.assertEqual(
			(getdate(amended.period_start_date), get_time(amended.period_start_time)),
			(getdate(add_days(nowdate(), -1)), get_time("09:00:00")),
		)

	def test_backdated_period(self):
		yesterday, two_days_ago = add_days(nowdate(), -1), add_days(nowdate(), -2)
		for values, message in (
			({"period_end_date": yesterday}, "Please enter Period Start Date"),
			({"period_start_date": two_days_ago}, "Please enter Period End Date"),
			({"period_start_date": nowdate(), "period_end_date": yesterday}, "Period Start Date must be in the past"),
			({"period_start_date": two_days_ago, "period_end_date": nowdate()}, "Period End Date must be in the past"),
			({"period_start_date": yesterday, "period_end_date": two_days_ago}, "Period End Date cannot be before Period Start Date"),
		):
			with self.subTest(values=values):
				self.assertRaisesRegex(frappe.ValidationError, message,
					make_opening_entry, self.profile, 0, is_backdated=1, **values)

		opening = make_opening_entry(self.profile, 0, is_backdated=1, period_start_date=two_days_ago, period_end_date=yesterday)
		self.assertEqual(
			(getdate(opening.period_start_date), get_time(opening.period_start_time), getdate(opening.period_end_date), get_time(opening.period_end_time)),
			(getdate(two_days_ago), datetime.time.min, getdate(yesterday), get_time(datetime.time.max)),
		)

	def test_pos_profile_details(self):
		self.assertEqual(get_pos_profile_details(None), {})

		self.profile.payments[1].exclude_in_pos_opening = 1
		self.profile.save()
		details = get_pos_profile_details(self.profile.name)
		self.assertEqual((details.company, details.branch), (self.profile.company, POS_BRANCH))
		self.assertEqual(details.balance_details, [{"mode_of_payment": "Cash", "type": "Cash"}])

	def test_cashier(self):
		# Inserting a User can commit in CI, which ends the test's savepoint, so an existing one is disabled
		frappe.db.set_value("User", "test1@example.com", "enabled", 0)
		self.assertRaisesRegex(frappe.ValidationError, "is disabled",
			make_opening_entry, self.profile, 0, user="test1@example.com")

		make_opening_entry(self.profile, 0)
		self.assertRaisesRegex(frappe.ValidationError, "already Open for Cashier",
			make_opening_entry, self.profile, 0)
		make_opening_entry(self.profile, 0, user="test@example.com")

	def test_cash_denominations(self):
		denominations = [{"denomination": 100, "count": 3}, {"denomination": 50, "count": 2}]
		self.assertRaisesRegex(frappe.ValidationError, "should match Total Cash",
			make_opening_entry, self.profile, 300, cash_denominations=denominations)

		opening = make_opening_entry(self.profile, 400, cash_denominations=denominations)
		self.assertEqual(opening.total_cash, 400)
		self.assertEqual([d.amount for d in opening.cash_denominations], [300, 100])

	def test_status_and_lookup(self):
		self.assertEqual(get_pos_opening_entry("Administrator", self.profile.name), {})
		self.assertIsNone(get_pos_opening_entry(None, self.profile.name))

		opening = make_opening_entry(self.profile, 0)
		self.assertEqual(opening.status, "Open")
		self.assertEqual(get_pos_opening_entry("Administrator", self.profile.name).name, opening.name)
		self.assertEqual(get_pos_opening_entry("test@example.com", self.profile.name), {})

		opening.cancel()
		self.assertEqual(opening.status, "Cancelled")
		self.assertEqual(get_pos_opening_entry("Administrator", self.profile.name), {})


def create_opening_entry(pos_profile, user):
	entry = frappe.new_doc("POS Opening Entry")
	entry.pos_profile = pos_profile.name
	entry.user = user
	entry.company = pos_profile.company
	entry.period_start_date = frappe.utils.get_datetime()

	balance_details = []
	for d in pos_profile.payments:
		balance_details.append(frappe._dict({"mode_of_payment": d.mode_of_payment}))

	entry.set("balance_details", balance_details)
	entry.submit()

	return entry.as_dict()
