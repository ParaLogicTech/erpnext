import frappe
from frappe.tests import IntegrationTestCase

from erpnext.crm.crm_api import get_customer_or_lead, search_customer, search_lead

TEST_USER = "crm_api_sales_user@example.com"


class TestCRMAPI(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("User", TEST_USER):
			user = frappe.get_doc({
				"doctype": "User",
				"email": TEST_USER,
				"first_name": "CRM API",
				"send_welcome_email": 0,
			}).insert()
			user.add_roles("Sales User")

	def setUp(self):
		frappe.db.savepoint("crm_api")
		self.addCleanup(frappe.db.rollback, save_point="crm_api")
		self.addCleanup(frappe.set_user, "Administrator")

	def test_customer_ranking(self):
		older = make_customer("_Test CRM Older", email_id="crm-api@example.com")
		newer = make_customer("_Test CRM Newer", email_id="crm-api@example.com")
		frappe.db.set_value("Customer", older, "creation", "2019-01-01")
		frappe.db.set_value("Customer", newer, "creation", "2020-01-01")

		# the oldest of equal matches wins
		self.assertEqual(search_customer(email_id="crm-api@example.com").name, older)

		# more matching fields win over age
		frappe.db.set_value("Customer", newer, "mobile_no", "03001234567")
		self.assertEqual(search_customer(email_id="crm-api@example.com", mobile_nos=["03001234567"]).name, newer)

		# an enabled customer wins over a disabled one with more matches
		frappe.db.set_value("Customer", newer, "disabled", 1)
		self.assertEqual(search_customer(email_id="crm-api@example.com", mobile_nos=["03001234567"]).name, older)

		# an exact customer id wins over everything else
		self.assertEqual(search_customer(customer_id=newer, email_id="crm-api@example.com").name, newer)

	def test_customer_type_filter(self):
		individual = make_customer("_Test CRM Individual", email_id="crm-api@example.com", customer_type="Individual")
		company = make_customer("_Test CRM Company", email_id="crm-api@example.com", customer_type="Company")
		frappe.db.set_value("Customer", company, "creation", "2019-01-01")

		# individuals are preferred over older companies
		self.assertEqual(search_customer(email_id="crm-api@example.com").name, individual)
		self.assertEqual(search_customer(email_id="crm-api@example.com", customer_type="Company").name, company)

	def test_nothing_to_search(self):
		make_customer("_Test CRM Blank", email_id="crm-api@example.com")
		self.assertIsNone(search_customer())
		self.assertIsNone(search_lead())
		self.assertIsNone(get_customer_or_lead())

	def test_lead_when_no_customer(self):
		lead = make_lead("crm-api-lead@example.com", company_name="CRM API Traders")

		result = get_customer_or_lead(email_id=" crm-api-lead@example.com ")
		self.assertEqual(result.party_type, "Lead")
		self.assertEqual(result.party, lead)
		self.assertEqual(result.party_name, frappe.db.get_value("Lead", lead, "lead_name") or "CRM API Traders")
		self.assertEqual(result.customer_type, "Company")

		customer = make_customer("_Test CRM Lead Customer", email_id="crm-api-lead@example.com")
		result = get_customer_or_lead(email_id="crm-api-lead@example.com")
		self.assertEqual(result.party_type, "Customer")
		self.assertEqual(result.party, customer)

	def test_lead_status_ranking(self):
		statuses = ["Open", "Interested", "Opportunity", "Converted", "Do Not Contact"]
		leads = {status: make_lead("crm-api-lead@example.com", status=status) for status in statuses}

		self.assertEqual(search_lead(email_id="crm-api-lead@example.com").name, leads["Converted"])

		frappe.db.set_value("Lead", leads["Converted"], "status", "Open")
		self.assertEqual(search_lead(email_id="crm-api-lead@example.com").name, leads["Opportunity"])

		frappe.db.set_value("Lead", leads["Opportunity"], "status", "Open")
		frappe.db.set_value("Lead", leads["Interested"], "status", "Open")
		# any other status ranks above Open
		self.assertEqual(search_lead(email_id="crm-api-lead@example.com").name, leads["Do Not Contact"])

	def test_lead_search_applies_user_permissions(self):
		frappe.get_doc({
			"doctype": "User Permission",
			"user": TEST_USER,
			"allow": "Territory",
			"for_value": "_Test Territory",
		}).insert()
		allowed = make_lead("crm-api-allowed@example.com", territory="_Test Territory", mobile_no="03001234567")
		make_lead("crm-api-hidden@example.com", territory="_Test Territory Rest Of The World")

		frappe.set_user(TEST_USER)

		self.assertIsNone(search_lead(email_id="crm-api-hidden@example.com"))
		# with a second condition, the restriction still applies to every condition
		self.assertIsNone(search_lead(email_id="crm-api-hidden@example.com", mobile_nos=["03009999999"]))
		self.assertEqual(
			search_lead(email_id="crm-api-hidden@example.com", mobile_nos=["03001234567"]).name,
			allowed,
		)

	def test_needs_customer_or_lead_read(self):
		frappe.set_user("Guest")
		self.assertRaises(frappe.PermissionError, get_customer_or_lead, email_id="crm-api@example.com")

		# Python callers can skip the check
		lead = make_lead("crm-api-lead@example.com")
		self.assertEqual(get_customer_or_lead(email_id="crm-api-lead@example.com", ignore_permissions=True).party, lead)


def make_customer(customer_name, customer_type="Company", **values):
	customer = frappe.get_doc({
		"doctype": "Customer",
		"customer_name": customer_name,
		"customer_type": customer_type,
		"customer_group": "_Test Customer Group",
		"territory": "_Test Territory",
	}).insert(ignore_permissions=True)

	if values:
		customer.db_set(values)

	return customer.name


def make_lead(email_id, status=None, **values):
	lead = frappe.get_doc({
		"doctype": "Lead",
		"lead_name": values.pop("lead_name", None) or "CRM API Lead",
		"company_name": values.pop("company_name", None),
		"territory": values.pop("territory", "_Test Territory"),
	}).insert(ignore_permissions=True)

	lead.db_set({"email_id": email_id, **values})
	if status:
		lead.db_set("status", status)

	return lead.name
