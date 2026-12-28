import frappe
from frappe.tests import IntegrationTestCase

from erpnext.regional.united_arab_emirates.setup import make_custom_fields
from erpnext.setup.setup_wizard.operations.company_setup import create_email_digest
from erpnext.setup.setup_wizard.setup_wizard import setup_company


class TestCompanySetup(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# the UAE country setup adds these fields, and its ALTER TABLE would commit the test's company
		make_custom_fields()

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

	def setup_company(self, country, abbr, currency, chart_of_accounts):
		company = f"_Test {country} Setup"
		setup_company(frappe._dict({
			"company_name": company,
			"company_abbr": abbr,
			"currency": currency,
			"country": country,
			"chart_of_accounts": chart_of_accounts,
			"domain": "Manufacturing",
			"fy_start_date": "2051-07-01",
			"fy_end_date": "2052-06-30",
		}))
		self.assertEqual(frappe.db.get_value("Company", company, ["country", "default_currency", "chart_of_accounts"]),
			(country, currency, chart_of_accounts))
		return company

	def get_tax_templates(self, company):
		templates = {}
		for doctype in ("Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"):
			for name in frappe.get_all(doctype, {"company": company}, pluck="name"):
				templates.setdefault(doctype, {})[name] = [(d.account_head, d.rate) for d in frappe.get_doc(doctype, name).taxes]
		return templates

	def test_pakistan_company(self):
		company = self.setup_company("Pakistan", "_TPS", "PKR", "Standard")

		self.assertEqual(frappe.db.get_value("Fiscal Year", "2051-2052", ["year_start_date", "year_end_date"]),
			(frappe.utils.getdate("2051-07-01"), frappe.utils.getdate("2052-06-30")))
		self.assertEqual(frappe.db.get_value("Account", "GST - _TPS", ["parent_account", "account_type", "tax_rate"]),
			("Duties and Taxes - _TPS", "Tax", 18))

		taxes = {"Pakistan Tax - _TPS": [("GST - _TPS", 18)]}
		self.assertEqual(self.get_tax_templates(company), {
			"Sales Taxes and Charges Template": taxes,
			"Purchase Taxes and Charges Template": taxes,
		})
		self.assertTrue(frappe.db.exists("Custom Role", {"report": "FBR Sales Tax Report"}))
		self.assertTrue(frappe.db.exists("Department", {"company": company, "department_name": "Accounts"}))

	def test_uae_company(self):
		company = self.setup_company("United Arab Emirates", "_TUS", "AED", "U.A.E - Chart of Accounts")

		taxes = {
			"UAE VAT 5% - _TUS": [("VAT 5% - _TUS", 5)],
			"UAE VAT Zero - _TUS": [("VAT Zero - _TUS", 0)],
			"UAE VAT Exempted - _TUS": [("VAT Exempted - _TUS", 0)],
			"UAE Excise 50% - _TUS": [("Excise 50% - _TUS", 50)],
			"UAE Excise 100% - _TUS": [("Excise 100% - _TUS", 100)],
		}
		self.assertEqual(self.get_tax_templates(company), {
			"Sales Taxes and Charges Template": taxes,
			"Purchase Taxes and Charges Template": taxes,
		})
		self.assertTrue(frappe.db.exists("Custom Role", {"report": "UAE VAT 201"}))
