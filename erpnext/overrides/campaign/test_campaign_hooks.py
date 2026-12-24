import frappe
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.projects.doctype.project.test_project import create_project
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order as make_test_sales_order


class TestCampaignHooks(IntegrationTestCase):
	def test_voucher_code_not_required(self):
		campaign = make_campaign()
		invoice = make_invoice(campaign=campaign, campaign_voucher_code="CODE1")
		self.assertEqual((invoice.campaign_voucher_code_required, invoice.campaign_voucher_code), (0, None))

		invoice = make_invoice(campaign_voucher_code="CODE1")
		self.assertIsNone(invoice.campaign_voucher_code)

	def test_voucher_code_required(self):
		campaign = make_campaign(voucher_code_required=1, voucher_code_regex="[A-Z]{3}[0-9]{2}")
		self.assertRaises(frappe.ValidationError, make_invoice, campaign=campaign)
		self.assertRaises(frappe.ValidationError, make_invoice, campaign=campaign, campaign_voucher_code="ABC123")
		self.assertRaises(frappe.ValidationError, make_invoice, campaign=campaign, campaign_voucher_code="ABC1")

		invoice = make_invoice(campaign=campaign, campaign_voucher_code="ABC12")
		self.assertEqual((invoice.campaign_voucher_code_required, invoice.campaign_voucher_code), (1, "ABC12"))

		# Codes may repeat unless the campaign checks for duplicates
		make_invoice(campaign=campaign, campaign_voucher_code="ABC12")

	def test_duplicate_voucher_code(self):
		campaign = make_campaign(voucher_code_required=1, validate_duplicate_voucher_code=1)
		draft = make_invoice(campaign=campaign, campaign_voucher_code="CODE1", do_not_submit=True)
		invoice = make_invoice(campaign=campaign, campaign_voucher_code="CODE1")
		self.assertRaises(frappe.ValidationError, draft.submit)
		self.assertRaises(frappe.ValidationError, make_invoice, campaign=campaign, campaign_voucher_code="CODE1")
		self.assertRaises(frappe.ValidationError, make_sales_order, campaign=campaign, campaign_voucher_code="CODE1")

		# Another campaign's code, and the code once its invoice is cancelled
		make_invoice(campaign=make_campaign(voucher_code_required=1, validate_duplicate_voucher_code=1), campaign_voucher_code="CODE1")
		invoice.cancel()
		make_invoice(campaign=campaign, campaign_voucher_code="CODE1")

	def test_credit_note(self):
		campaign = make_campaign(voucher_code_required=1, validate_duplicate_voucher_code=1)
		invoice = make_invoice(campaign=campaign, campaign_voucher_code="CODE1")

		credit_note = make_sales_return(invoice.name)
		credit_note.insert()
		credit_note.submit()
		self.assertEqual(credit_note.campaign_voucher_code, "CODE1")

		# The invoice still holds the code
		self.assertRaises(frappe.ValidationError, make_invoice, campaign=campaign, campaign_voucher_code="CODE1")

	def test_duplicate_voucher_code_in_project(self):
		campaign = make_campaign(voucher_code_required=1, validate_duplicate_voucher_code=1)
		project = create_project(campaign=campaign, campaign_voucher_code="CODE1")

		self.assertRaises(frappe.ValidationError, create_project, campaign=campaign, campaign_voucher_code="CODE1")
		self.assertRaises(frappe.ValidationError, make_invoice, campaign=campaign, campaign_voucher_code="CODE1")

		# The project's own orders and invoices use its code (a submitted order would need delivering before billing)
		make_sales_order(campaign=campaign, campaign_voucher_code="CODE1", project=project.name, do_not_submit=True)
		make_invoice(campaign=campaign, campaign_voucher_code="CODE1", project=project.name)

		# Another project's orders can't
		other_project = create_project()
		self.assertRaises(
			frappe.ValidationError,
			make_sales_order,
			campaign=campaign,
			campaign_voucher_code="CODE1",
			project=other_project.name,
		)

	def test_cancelled_project(self):
		campaign = make_campaign(voucher_code_required=1, validate_duplicate_voucher_code=1)
		project = create_project(campaign=campaign, campaign_voucher_code="CODE1")

		frappe.db.set_value("Project", project.name, "status", "Cancelled")
		create_project(campaign=campaign, campaign_voucher_code="CODE1")


def make_campaign(**kwargs):
	campaign = frappe.get_doc({
		"doctype": "Campaign",
		"campaign_name": "_Test Campaign " + frappe.generate_hash(length=8),
	})
	campaign.update(kwargs)
	campaign.insert()
	return campaign.name


def make_sales_order(do_not_submit=False, project=None, **kwargs):
	sales_order = make_test_sales_order(do_not_save=True)
	sales_order.update(kwargs)
	sales_order.project = project
	sales_order.insert()
	if not do_not_submit:
		sales_order.submit()

	return sales_order


def make_invoice(do_not_submit=False, project=None, **kwargs):
	invoice = create_sales_invoice(do_not_save=True)
	invoice.update(kwargs)
	invoice.project = project
	invoice.insert()
	if not do_not_submit:
		invoice.submit()

	return invoice
