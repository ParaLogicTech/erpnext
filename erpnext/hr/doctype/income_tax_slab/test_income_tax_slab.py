# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

import erpnext
from erpnext.hr.doctype.income_tax_slab.income_tax_slab import get_applicable_income_tax_slab


class TestIncomeTaxSlab(IntegrationTestCase):
	def test_applicable_income_tax_slab(self):
		company = erpnext.get_default_company()
		other_company = frappe.db.get_value("Company", {"name": ("!=", company)})

		# Old dates keep slabs made by other tests out of the way
		make_tax_slab("_Test Slab 1990", "1990-01-01", company)
		make_tax_slab("_Test Slab 1990 July", "1990-07-01", company)
		make_tax_slab("_Test Slab 1990 August Other Company", "1990-08-01", other_company)
		make_tax_slab("_Test Slab 1990 September Disabled", "1990-09-01", company, disabled=1)
		make_tax_slab("_Test Slab 1990 October Draft", "1990-10-01", company, submit=False)
		make_tax_slab("_Test Slab 1990 November Cancelled", "1990-11-01", company).cancel()

		self.assertIsNone(get_applicable_income_tax_slab("1989-12-31", company))
		self.assertEqual(get_applicable_income_tax_slab("1990-01-01", company), "_Test Slab 1990")
		self.assertEqual(get_applicable_income_tax_slab("1990-06-30", company), "_Test Slab 1990")
		self.assertEqual(get_applicable_income_tax_slab("1990-12-31", company), "_Test Slab 1990 July")
		self.assertEqual(get_applicable_income_tax_slab("1990-12-31", other_company), "_Test Slab 1990 August Other Company")


def make_tax_slab(name, effective_from, company, disabled=0, submit=True):
	tax_slab = frappe.get_doc({
		"doctype": "Income Tax Slab",
		"name": name,
		"effective_from": effective_from,
		"company": company,
		"disabled": disabled,
		"slabs": [{"from_amount": 0, "percent_deduction": 5}],
	})
	tax_slab.insert()
	if submit:
		tax_slab.submit()

	return tax_slab
