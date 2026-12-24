# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe.tests import IntegrationTestCase

test_records = frappe.get_test_records("Cost Center")


class TestCostCenter(IntegrationTestCase):
	def test_parent_from_another_company_is_refused(self):
		cost_center = frappe.get_doc({
			"doctype": "Cost Center",
			"cost_center_name": "_Test Other Company Cost Center",
			"company": "_Test Company 1",
			"parent_cost_center": "_Test Company - _TC",
		})
		self.assertRaisesRegex(frappe.ValidationError, "belongs to another company", cost_center.insert)

		cost_center.parent_cost_center = get_root_cost_center("_Test Company 1")
		cost_center.insert()
		self.assertEqual(cost_center.company, "_Test Company 1")

	def test_company_change(self):
		from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry

		def move_to_other_company(cost_center):
			doc = frappe.get_doc("Cost Center", cost_center)
			doc.company = "_Test Company 1"
			doc.parent_cost_center = get_root_cost_center("_Test Company 1")
			doc.save()

		create_cost_center(cost_center_name="_Test Company Change With GL")
		make_journal_entry("_Test Account Cost for Goods Sold - _TC", "_Test Bank - _TC", 100,
			cost_center="_Test Company Change With GL - _TC", submit=True)
		self.assertRaisesRegex(frappe.ValidationError, "GL entries exist",
			move_to_other_company, "_Test Company Change With GL - _TC")

		create_cost_center(cost_center_name="_Test Company Change Group", is_group=1)
		create_cost_center(cost_center_name="_Test Company Change Child", parent_cost_center="_Test Company Change Group - _TC")
		self.assertRaisesRegex(frappe.ValidationError, "child cost centers of another company",
			move_to_other_company, "_Test Company Change Group - _TC")

		create_cost_center(cost_center_name="_Test Company Change Empty Group", is_group=1)
		move_to_other_company("_Test Company Change Empty Group - _TC")
		self.assertEqual(frappe.db.get_value("Cost Center", "_Test Company Change Empty Group - _TC", "company"), "_Test Company 1")


def create_cost_center(**args):
	args = frappe._dict(args)
	if args.cost_center_name:
		company = args.company or "_Test Company"
		company_abbr = frappe.db.get_value("Company", company, "abbr")
		cc_name = args.cost_center_name + " - " + company_abbr
		if not frappe.db.exists("Cost Center", cc_name):
			cc = frappe.new_doc("Cost Center")
			cc.company = args.company or "_Test Company"
			cc.cost_center_name = args.cost_center_name
			cc.is_group = args.is_group or 0
			cc.parent_cost_center = args.parent_cost_center or get_root_cost_center(company)
			cc.insert()


def get_root_cost_center(company):
	return frappe.db.get_value("Cost Center", {"company": company, "parent_cost_center": ("is", "not set")})
