# Copyright (c) 2026, ParaLogic and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.accounts.doctype.journal_entry.test_journal_entry import make_journal_entry
from erpnext.accounts.doctype.tax_rule.test_tax_rule import make_tax_rule
from erpnext.accounts.party import (
	DuplicatePartyAccountError,
	PartyDisabled,
	PartyFrozen,
	_get_contact_details,
	get_dashboard_info,
	get_default_price_list,
	get_goodwill_account_details,
	get_party_account,
	get_party_account_details,
	get_party_cost_center,
	get_party_details,
	get_party_details_for_form,
	get_party_name,
	get_payment_terms_template,
	get_timeline_data,
	set_party_name_in_list,
	set_taxes,
	validate_party_frozen_disabled,
)
from erpnext.tests.utils import get_user_without_roles

COMPANY = "_Test Company"
CUSTOMER = "_Test Party Customer"
CUSTOMER_GROUP = "_Test Customer Group"
TRANSACTION_TYPE = "_Test Party Transaction Type"


class TestParty(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_party")
		self.addCleanup(frappe.db.rollback, save_point="before_test_party")
		self.addCleanup(clear_caches)
		clear_caches()

		self.customer = frappe.get_doc({
			"doctype": "Customer", "customer_name": CUSTOMER, "customer_group": CUSTOMER_GROUP, "territory": "_Test Territory",
		}).insert()

	def test_party_account(self):
		# Company default, or the company's account for the currency
		self.assertEqual(get_party_account("Customer", CUSTOMER, COMPANY), "Debtors - _TC")
		company = frappe.get_doc("Company", COMPANY)
		company.append("receivable_accounts", {"account_currency": "USD", "party_account": "_Test Receivable USD - _TC"}).db_insert()
		clear_caches()
		self.assertEqual(get_party_account("Customer", CUSTOMER, COMPANY, currency="USD"), "_Test Receivable USD - _TC")
		self.customer.db_set("default_currency", "USD")
		clear_caches()
		self.assertEqual(get_party_account("Customer", CUSTOMER, COMPANY), "_Test Receivable USD - _TC")
		self.customer.db_set("default_currency", None)

		# Customer Group, then Customer
		group = frappe.get_doc("Customer Group", CUSTOMER_GROUP)
		group.append("accounts", {"company": COMPANY, "account": "_Test Receivable - _TC"}).db_insert()
		clear_caches()
		self.assertEqual(get_party_account("Customer", CUSTOMER, COMPANY), "_Test Receivable - _TC")
		self.customer.append("accounts", {"company": COMPANY, "account": "Debtors - _TC"})
		self.customer.save()
		clear_caches()
		self.assertEqual(get_party_account("Customer", CUSTOMER, COMPANY), "Debtors - _TC")

		# Transaction Type: its account of the party's account type
		transaction_type = make_transaction_type([
			{"company": COMPANY, "account": "Creditors - _TC"},
			{"company": COMPANY, "account": "_Test Receivable - _TC"},
		])
		# A row without an account is skipped
		transaction_type.append("accounts", {"company": COMPANY, "idx": 0}).db_insert()
		clear_caches()
		self.assertEqual(get_party_account("Customer", CUSTOMER, COMPANY, transaction_type=TRANSACTION_TYPE), "_Test Receivable - _TC")
		self.assertEqual(get_party_account("Supplier", "_Test Supplier", COMPANY, transaction_type=TRANSACTION_TYPE), "Creditors - _TC")

		self.assertEqual(get_party_account("Letter of Credit", None, COMPANY), "Letters of Credit - _TC")
		self.assertRaises(frappe.ValidationError, get_party_account, "Customer", CUSTOMER, None)

	def test_party_account_from_gl_history(self):
		company = frappe.get_doc("Company", COMPANY)
		company.append("receivable_accounts", {"account_currency": "USD", "party_account": "_Test Receivable USD - _TC"}).db_insert()
		post_for_customer(CUSTOMER, 100)
		clear_caches()

		# Entries already made in INR keep the INR account
		self.assertEqual(get_party_account("Customer", CUSTOMER, COMPANY, currency="USD"), "Debtors - _TC")

		self.customer.append("accounts", {"company": COMPANY, "account": "_Test Receivable USD - _TC"})
		self.assertRaisesRegex(frappe.ValidationError, "already been made in currency INR", self.customer.save)

	def test_party_account_validations(self):
		for accounts, currency, error in [
			([{"company": COMPANY, "account": "Debtors - _TC"}, {"company": COMPANY, "account": "_Test Receivable - _TC"}], None, "only be 1 Account per Company"),
			([{"company": "_Test Company 1", "account": "Debtors - _TC"}], None, "does not belong to Company"),
			([{"company": COMPANY, "account": "_Test Receivable USD - _TC"}], "EUR", "Billing currency must be"),
		]:
			customer = frappe.get_doc("Customer", CUSTOMER)
			customer.default_currency = currency
			customer.set("accounts", accounts)
			self.assertRaisesRegex(frappe.ValidationError, error, customer.save)

		self.assertTrue(issubclass(DuplicatePartyAccountError, frappe.ValidationError))

	def test_party_account_details_and_cost_center(self):
		self.assertEqual(get_party_account_details("Customer", CUSTOMER, COMPANY, get_price_list=1), {
			"account": "Debtors - _TC", "cost_center": None, "party_account_currency": "INR", "price_list": "Standard Selling",
		})

		frappe.db.set_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account", 1)
		clear_caches()
		self.customer.append("accounts", {"company": COMPANY, "account": "Debtors - _TC", "cost_center": "_Test Cost Center - _TC"})
		self.customer.save()
		clear_caches()
		self.assertEqual(get_party_cost_center("Customer", CUSTOMER, COMPANY), "_Test Cost Center - _TC")

		# Transaction Type: a cost center without an account, or with the party's type of account
		make_transaction_type([
			{"company": COMPANY, "account": "Creditors - _TC", "cost_center": "_Test Cost Center 2 - _TC"},
		])
		self.assertEqual(get_party_cost_center("Customer", CUSTOMER, COMPANY, transaction_type=TRANSACTION_TYPE), "_Test Cost Center - _TC")
		self.assertEqual(get_party_cost_center("Supplier", None, COMPANY, transaction_type=TRANSACTION_TYPE), "_Test Cost Center 2 - _TC")
		frappe.get_doc("Transaction Type", TRANSACTION_TYPE).append("accounts", {
			"company": COMPANY, "cost_center": "Main - _TC",
		}).db_insert()
		clear_caches()
		self.assertEqual(get_party_cost_center("Customer", CUSTOMER, COMPANY, transaction_type=TRANSACTION_TYPE), "Main - _TC")
		# A later row for the party's account without a cost center doesn't clear it
		frappe.get_doc("Transaction Type", TRANSACTION_TYPE).append("accounts", {
			"company": COMPANY, "account": "Debtors - _TC",
		}).db_insert()
		clear_caches()
		self.assertEqual(get_party_cost_center("Customer", CUSTOMER, COMPANY, transaction_type=TRANSACTION_TYPE), "Main - _TC")

		details = get_party_account_details("Customer", CUSTOMER, COMPANY)
		self.assertEqual((details.account, details.cost_center), ("Debtors - _TC", "_Test Cost Center - _TC"))

		frappe.db.set_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account", 0)
		clear_caches()
		self.assertIsNone(get_party_cost_center("Customer", CUSTOMER, COMPANY))

	def test_goodwill(self):
		self.assertIsNone(get_goodwill_account_details(CUSTOMER, None))
		self.assertEqual(get_goodwill_account_details(CUSTOMER, COMPANY), {"account": None, "cost_center": None})
		frappe.db.set_value("Company", COMPANY, "default_goodwill_account", "_Test Write Off - _TC")
		clear_caches()
		self.assertEqual(get_goodwill_account_details(CUSTOMER, COMPANY).account, "_Test Write Off - _TC")

		self.customer.is_goodwill_customer = 1
		self.customer.append("goodwill_accounts", {"company": COMPANY, "account": "Sales Expenses - _TC", "cost_center": "Main - _TC"})
		self.customer.save()
		clear_caches()
		self.assertEqual(get_goodwill_account_details(CUSTOMER, COMPANY), {"account": "Sales Expenses - _TC", "cost_center": "Main - _TC"})

		details = get_party_details("Customer", CUSTOMER, company=COMPANY, doctype="Sales Invoice", posting_date="2033-01-01")
		self.assertEqual((details.is_goodwill_invoice, details.write_off_account, details.write_off_cost_center), (1, "Sales Expenses - _TC", "Main - _TC"))

	def test_party_details(self):
		self.customer.db_set("account_manager", "_Test Sales Person")
		self.customer.db_set("payment_terms", "_Test Payment Term Template")
		clear_caches()

		details = get_party_details("Customer", CUSTOMER, company=COMPANY, doctype="Sales Order", posting_date="2033-01-01")
		self.assertEqual((details.customer_name, details.debit_to, details.currency, details.selling_price_list), (CUSTOMER, "Debtors - _TC", "INR", "Standard Selling"))
		self.assertEqual(details.payment_terms_template, "_Test Payment Term Template")
		self.assertEqual((details.sales_person, details.sales_team[0].sales_person, details.sales_team[0].allocated_percentage), ("_Test Sales Person", "_Test Sales Person", 100))
		self.assertIn("customer_credit_limit", details)

		# Billed to a Letter of Credit
		loc = frappe.get_doc({"doctype": "Letter of Credit", "letter_of_credit_number": "_TP-LC-1"}).insert()
		details = get_party_details("Supplier", "_Test Supplier", company=COMPANY, letter_of_credit=loc.name, doctype="Purchase Invoice")
		self.assertEqual(details.credit_to, "Letters of Credit - _TC")

	def test_party_details_permission(self):
		def make_address_and_contact(customer):
			links = [{"link_doctype": "Customer", "link_name": customer}]
			address = frappe.get_doc({
				"doctype": "Address", "address_title": customer, "address_line1": "_Test Line", "city": "Lagos", "country": "Nigeria",
				"is_primary_address": 1, "is_shipping_address": 1, "links": links,
			}).insert()
			contact = frappe.get_doc({"doctype": "Contact", "first_name": customer, "is_primary_contact": 1, "links": links}).insert()
			return {"party_address": address.name, "shipping_address": address.name, "contact_person": contact.name}

		own = make_address_and_contact(CUSTOMER)
		others = make_address_and_contact("_Test Customer")
		project = frappe.get_doc({"doctype": "Project", "project_name": "_Test Party Project", "customer": CUSTOMER}).insert()

		user = get_user_without_roles()
		frappe.share.add("Customer", CUSTOMER, user, read=1)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(user)

		# The customer with its own address and contact, which need no Address or Contact permission
		details = get_party_details_for_form("Customer", CUSTOMER, company=COMPANY, **own)
		self.assertEqual((details.customer_name, details.contact_person), (CUSTOMER, own["contact_person"]))

		# Not another customer, as the party or the bill-to
		self.assertRaises(frappe.PermissionError, get_party_details_for_form, "Customer", "_Test Customer", company=COMPANY)
		self.assertRaises(frappe.PermissionError, get_party_details_for_form, "Customer", CUSTOMER, company=COMPANY, bill_to="_Test Customer")

		# Another customer's address and contact are replaced with the customer's own
		details = get_party_details_for_form("Customer", CUSTOMER, company=COMPANY, **others)
		self.assertEqual(
			(details.customer_address, details.shipping_address_name, details.contact_person),
			(own["party_address"], own["shipping_address"], own["contact_person"]),
		)

		# Documents save through the plain function, which doesn't check
		self.assertEqual(get_party_details("Customer", CUSTOMER, company=COMPANY, bill_to="_Test Customer").bill_to_name, "_Test Customer")

		# A bill-to customer the user can read, with its address and contact
		frappe.set_user("Administrator")
		frappe.share.add("Customer", "_Test Customer", user, read=1)
		frappe.set_user(user)
		details = get_party_details_for_form("Customer", CUSTOMER, company=COMPANY, bill_to="_Test Customer", **others)
		self.assertEqual(details.contact_person, others["contact_person"])

		# The project goes by the form rule (get_project_details_for_form), so one the user can't open is accepted
		self.assertFalse(frappe.has_permission("Project", "read", project.name))
		self.assertEqual(get_party_details_for_form("Customer", CUSTOMER, company=COMPANY, project=project.name).customer_name, CUSTOMER)

	def test_price_list_and_payment_terms(self):
		self.assertEqual(get_default_price_list("Customer", CUSTOMER), "Standard Selling")
		self.assertEqual(get_default_price_list("Supplier", "_Test Supplier"), frappe.db.get_single_value("Buying Settings", "buying_price_list"))

		settings = frappe.get_doc("Selling Settings")
		settings.append("price_lists", {"currency": "INR", "default_price_list": "_Test Price List India"}).db_insert()
		clear_caches()
		self.assertEqual(get_default_price_list("Customer", CUSTOMER, currency="INR"), "_Test Price List India")
		self.assertEqual(get_default_price_list("Customer", CUSTOMER, currency="EUR"), "Standard Selling")

		frappe.db.set_value("Customer Group", CUSTOMER_GROUP, {"default_price_list": "_Test Price List", "payment_terms": "_Test Payment Term Template 1"})
		clear_caches()
		self.assertEqual(get_default_price_list("Customer", CUSTOMER), "_Test Price List")
		self.assertEqual(get_payment_terms_template("Customer", CUSTOMER), "_Test Payment Term Template 1")
		self.customer.db_set("default_price_list", "_Test Price List 2")
		clear_caches()
		self.assertEqual(get_default_price_list("Customer", CUSTOMER), "_Test Price List 2")

		self.assertIsNone(get_payment_terms_template("Employee", "_T-Employee-00001"))
		frappe.db.set_value("Company", COMPANY, "payment_terms", "_Test Payment Term Template 3")
		clear_caches()
		self.assertEqual(get_payment_terms_template("Supplier", "_Test Supplier", COMPANY), "_Test Payment Term Template 3")

	def test_contact_details(self):
		contact = frappe.get_doc({
			"doctype": "Contact", "first_name": "_Test Party Contact", "email_ids": [{"email_id": "party.contact@example.com", "is_primary": 1}],
			"phone_nos": [{"phone": "+920000000001", "is_primary_mobile_no": 1}], "links": [{"link_doctype": "Customer", "link_name": CUSTOMER}],
		}).insert()

		details = _get_contact_details(contact.name)
		self.assertEqual((details.contact_mobile, details.contact_email), ("+920000000001", "party.contact@example.com"))
		self.assertEqual(_get_contact_details(contact.name, prefix="billing_").billing_contact_mobile, "+920000000001")

		# The project's contact numbers for its contact person
		project = frappe._dict({"contact_person": contact.name, "contact_mobile": "+920000000002", "contact_phone": None, "contact_email": "project@example.com"})
		details = _get_contact_details(contact.name, project=project)
		self.assertEqual((details.contact_mobile, details.contact_email), ("+920000000002", "project@example.com"))
		project.contact_person = "_Test Other Contact"
		self.assertEqual(_get_contact_details(contact.name, project=project).contact_mobile, "+920000000001")

	def test_party_names(self):
		self.assertIsNone(get_party_name("Customer", None))
		self.assertEqual(get_party_name("Letter of Credit", "_TP-LC"), "_TP-LC")
		self.assertEqual(get_party_name("Customer", CUSTOMER), CUSTOMER)

		employee = frappe.db.get_value("Employee", {}, ["name", "employee_name"], as_dict=1)
		entries = [
			frappe._dict({"party_type": "Customer", "party": CUSTOMER}),
			frappe._dict({"party_type": "Employee", "party": employee.name}),
			frappe._dict({"party_type": "Supplier", "party": "_Test Supplier"}),
			frappe._dict({"party_type": "", "party": ""}),
		]
		set_party_name_in_list(entries)
		self.assertEqual([d.get("party_name") for d in entries], [CUSTOMER, employee.employee_name, "_Test Supplier", None])

		# Names looked up for parties named by Naming Series
		self.customer.db_set("customer_name", "_Test Party Customer Name")
		frappe.db.set_single_value("Selling Settings", "cust_master_name", "Naming Series")
		frappe.db.set_single_value("Buying Settings", "supp_master_name", "Naming Series")
		frappe.db.set_value("Supplier", "_Test Supplier", "supplier_name", "_Test Supplier Name")
		clear_caches()
		set_party_name_in_list(entries)
		self.assertEqual([d.get("party_name") for d in entries], ["_Test Party Customer Name", employee.employee_name, "_Test Supplier Name", None])

	def test_frozen_and_disabled(self):
		validate_party_frozen_disabled("Customer", CUSTOMER)
		self.customer.db_set("is_frozen", 1)
		clear_caches()
		self.assertRaises(PartyFrozen, validate_party_frozen_disabled, "Customer", CUSTOMER)
		self.customer.db_set("disabled", 1)
		clear_caches()
		self.assertRaises(PartyDisabled, validate_party_frozen_disabled, "Customer", CUSTOMER)

		loc = frappe.get_doc({"doctype": "Letter of Credit", "letter_of_credit_number": "_TP-LC-2"}).insert()
		validate_party_frozen_disabled("Letter of Credit", loc.name)
		loc.db_set("disabled", 1)
		clear_caches()
		self.assertRaises(PartyDisabled, validate_party_frozen_disabled, "Letter of Credit", loc.name)

	def test_taxes(self):
		# Tax Rules from other tests match a customer without an address
		frappe.db.delete("Tax Rule", {"company": COMPANY})

		self.assertIsNone(set_taxes(None, CUSTOMER, "Customer"))
		self.assertIsNone(set_taxes(COMPANY, CUSTOMER, "Customer"))
		frappe.db.set_value("Sales Taxes and Charges Template", "_Test Tax 1 - _TC", "is_default", 1)
		self.assertEqual(set_taxes(COMPANY, CUSTOMER, "Customer"), "_Test Tax 1 - _TC")
		self.assertEqual(set_taxes(COMPANY, CUSTOMER, "Customer", doctype="Sales Order"), "_Test Tax 1 - _TC")
		# Without a sales tax number, no default taxes
		self.assertIsNone(set_taxes(COMPANY, CUSTOMER, "Customer", has_stin=0))
		self.assertIsNone(set_taxes(COMPANY, "_Test Supplier", "Supplier"))

		# A missing has_stin counts as 1
		make_tax_rule(company=COMPANY, has_stin="No", sales_tax_template="_Test Tax 2 - _TC", save=1)
		self.assertEqual(set_taxes(COMPANY, CUSTOMER, "Customer", has_stin=0), "_Test Tax 2 - _TC")
		for has_stin in (None, 1):
			self.assertEqual(set_taxes(COMPANY, CUSTOMER, "Customer", has_stin=has_stin), "_Test Tax 1 - _TC")

	def test_dashboard_info(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		# Without invoices, the default company
		self.assertEqual([d["company"] for d in get_dashboard_info("Customer", CUSTOMER)], [frappe.defaults.get_global_default("company")])

		create_sales_invoice(customer=CUSTOMER, rate=300)
		post_for_customer(CUSTOMER, 50)
		info = get_dashboard_info("Customer", CUSTOMER)
		self.assertEqual([(d["company"], d["currency"], d["billing_this_year"], d["total_unpaid"]) for d in info], [(COMPANY, "INR", 300, 350)])

	def test_timeline_data_for_the_last_year(self):
		before = sum(get_timeline_data("Customer", CUSTOMER).values())
		for creation in (frappe.utils.now_datetime(), frappe.utils.add_years(frappe.utils.now_datetime(), -2)):
			log = frappe.get_doc({"doctype": "Activity Log", "subject": "_Test Timeline", "reference_doctype": "Customer",
				"reference_name": CUSTOMER})
			log.name = frappe.generate_hash(length=10)
			log.creation = log.modified = creation
			log.db_insert()

		self.assertEqual(sum(get_timeline_data("Customer", CUSTOMER).values()), before + 1)


def post_for_customer(customer, amount):
	jv = make_journal_entry("Debtors - _TC", "Sales - _TC", amount, posting_date="2033-01-10", save=False)
	jv.accounts[0].update({"party_type": "Customer", "party": customer})
	jv.submit()
	return jv


def make_transaction_type(accounts):
	doc = frappe.get_doc({"doctype": "Transaction Type", "transaction_type_name": TRANSACTION_TYPE, "selling": 1, "buying": 1, "accounts": accounts}).insert()
	clear_caches()
	return doc


def clear_caches():
	for doctype, name in [
		("Customer", CUSTOMER), ("Customer Group", CUSTOMER_GROUP), ("Company", COMPANY), ("Supplier", "_Test Supplier"),
		("Transaction Type", TRANSACTION_TYPE), ("Selling Settings", "Selling Settings"), ("Buying Settings", "Buying Settings"),
		("Accounts Settings", "Accounts Settings"),
	]:
		frappe.clear_document_cache(doctype, name)

	for namespace in ("party_gle_currency", "party_gle_account", "party_account_currency"):
		frappe.local.cache.pop(namespace, None)
