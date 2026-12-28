# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.tests.utils import make_test_records
from frappe.utils import cstr, flt, getdate, now_datetime

from erpnext.accounts.party import get_due_date
from erpnext.exceptions import PartyDisabled, PartyFrozen
from erpnext.selling.doctype.customer.customer import get_credit_limit, get_customer_outstanding
from erpnext.tests.utils import create_test_contact_and_address

test_ignore = ["Price List"]
test_dependencies = ["Payment Term", "Payment Terms Template"]
test_records = frappe.get_test_records("Customer")


class TestCustomer(IntegrationTestCase):
	def setUp(self):
		if not frappe.get_value("Item", "_Test Item"):
			make_test_records("Item")

	def tearDown(self):
		set_credit_limit("_Test Customer", "_Test Company", 0)

	def test_party_details(self):
		from erpnext.accounts.party import get_party_details

		create_test_contact_and_address()

		# Addresses and contacts are named by naming series in this fork
		contact = frappe.db.get_value("Contact", {"first_name": "_Test Contact for _Test Customer"})
		frappe.db.set_value("Contact", contact, "is_primary_contact", 1)

		to_check = {
			"selling_price_list": frappe.db.get_single_value("Selling Settings", "selling_price_list"),
			"customer_group": "_Test Customer Group",
			"contact_designation": None,
			"customer_address": frappe.db.get_value("Address", {"address_title": "_Test Address for Customer"}),
			"contact_department": None,
			"contact_email": "test_contact_customer@example.com",
			"contact_mobile": None,
			"contact_display": "_Test Contact for _Test Customer",
			"contact_person": contact,
			"territory": "_Test Territory",
			"contact_phone": "+91 0000000000",
			"customer_name": "_Test Customer",
		}

		details = get_party_details(party_type="Customer", party="_Test Customer", company="_Test Company")

		for key, value in to_check.items():
			# Empty values are returned as ""
			self.assertEqual(cstr(value), cstr(details.get(key)), key)

	def test_party_details_tax_category(self):
		from erpnext.accounts.party import get_party_details

		frappe.delete_doc_if_exists("Address", "_Test Address With Tax Category-Billing")
		frappe.delete_doc_if_exists("Address", "_Test Address With Tax Category-Shipping")

		# Tax Category without Address
		details = get_party_details(party_type="Customer", party="_Test Customer With Tax Category", company="_Test Company")
		self.assertEqual(details.get("tax_category"), "_Test Tax Category 1")

		billing_address = frappe.get_doc({
			"doctype": "Address",
			"address_title": "_Test Address With Tax Category",
			"tax_category": "_Test Tax Category 2",
			"address_type": "Billing",
			"address_line1": "Station Road",
			"city": "_Test City",
			"country": "India",
			"links": [dict(
				link_doctype="Customer",
				link_name="_Test Customer With Tax Category",
			)],
		}).insert()
		shipping_address = frappe.get_doc({
			"doctype": "Address",
			"address_title": "_Test Address With Tax Category",
			"tax_category": "_Test Tax Category 3",
			"address_type": "Shipping",
			"is_shipping_address": 1,
			"address_line1": "Station Road",
			"city": "_Test City",
			"country": "India",
			"links": [dict(
				link_doctype="Customer",
				link_name="_Test Customer With Tax Category",
			)],
		}).insert()

		settings = frappe.get_single("Accounts Settings")
		rollback_setting = settings.determine_address_tax_category_from

		# Tax Category from Billing Address
		settings.determine_address_tax_category_from = "Billing Address"
		settings.save()
		details = get_party_details(party_type="Customer", party="_Test Customer With Tax Category", company="_Test Company")
		self.assertEqual(details.get("tax_category"), "_Test Tax Category 2")

		# Tax Category from Shipping Address
		settings.determine_address_tax_category_from = "Shipping Address"
		settings.save()
		details = get_party_details(party_type="Customer", party="_Test Customer With Tax Category", company="_Test Company")
		self.assertEqual(details.get("tax_category"), "_Test Tax Category 3")

		# Rollback
		settings.determine_address_tax_category_from = rollback_setting
		settings.save()
		# The customer links to its primary addresses, so the test's addresses are force deleted
		frappe.delete_doc("Address", billing_address.name, force=1)
		frappe.delete_doc("Address", shipping_address.name, force=1)

	def test_rename(self):
		# delete communication linked to these 2 customers

		new_name = "_Test Customer 1 Renamed"
		for name in ("_Test Customer 1", new_name):
			frappe.db.sql("""delete from `tabComment`
				where reference_doctype=%s and reference_name=%s""",
				("Customer", name))

		# add comments
		comment = frappe.get_doc("Customer", "_Test Customer 1").add_comment("Comment", "Test Comment for Rename")

		# rename
		frappe.rename_doc("Customer", "_Test Customer 1", new_name)

		# check if customer renamed
		self.assertTrue(frappe.db.exists("Customer", new_name))
		self.assertFalse(frappe.db.exists("Customer", "_Test Customer 1"))

		# test that comment gets linked to renamed doc
		self.assertEqual(frappe.db.get_value("Comment", {
			"reference_doctype": "Customer",
			"reference_name": new_name,
			"content": "Test Comment for Rename",
		}), comment.name)

		# rename back to original
		frappe.rename_doc("Customer", new_name, "_Test Customer 1")

		frappe.db.rollback()

	def test_freezed_customer(self):
		make_test_records("Item")

		frappe.db.set_value("Customer", "_Test Customer", "is_frozen", 1)

		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

		so = make_sales_order(do_not_save=True)

		self.assertRaises(PartyFrozen, so.save)

		frappe.db.set_value("Customer", "_Test Customer", "is_frozen", 0)

		so.save()

	def test_delete_customer_contact(self):
		customer = frappe.get_doc(
			get_customer_dict("_Test Customer for delete")).insert(ignore_permissions=True)

		customer.mobile_no = "8989889890"
		customer.save()
		self.assertTrue(customer.customer_primary_contact)
		frappe.delete_doc("Customer", customer.name)

	def test_disabled_customer(self):
		make_test_records("Item")

		frappe.db.set_value("Customer", "_Test Customer", "disabled", 1)

		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

		so = make_sales_order(do_not_save=True)

		self.assertRaises(PartyDisabled, so.save)

		frappe.db.set_value("Customer", "_Test Customer", "disabled", 0)

		so.save()

	def test_duplicate_customer(self):
		frappe.db.sql("delete from `tabCustomer` where customer_name='_Test Customer 1'")

		if not frappe.db.get_value("Customer", "_Test Customer 1"):
			test_customer_1 = frappe.get_doc(
				get_customer_dict("_Test Customer 1")).insert(ignore_permissions=True)
		else:
			test_customer_1 = frappe.get_doc("Customer", "_Test Customer 1")

		duplicate_customer = frappe.get_doc(
			get_customer_dict("_Test Customer 1")).insert(ignore_permissions=True)

		self.assertEqual("_Test Customer 1", test_customer_1.name)
		self.assertEqual("_Test Customer 1 - 1", duplicate_customer.name)
		self.assertEqual(test_customer_1.customer_name, duplicate_customer.customer_name)

	def get_customer_outstanding_amount(self):
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
		outstanding_amt = get_customer_outstanding("_Test Customer", "_Test Company")

		# If outstanding is negative make a transaction to get positive outstanding amount
		if outstanding_amt > 0.0:
			return outstanding_amt

		item_qty = int((abs(outstanding_amt) + 200) / 100)
		make_sales_order(qty=item_qty)
		return get_customer_outstanding("_Test Customer", "_Test Company")

	def test_customer_credit_limit(self):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
		from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
		from erpnext.stock.doctype.delivery_note.test_delivery_note import create_delivery_note

		outstanding_amt = self.get_customer_outstanding_amount()
		credit_limit = get_credit_limit("_Test Customer", "_Test Company")

		if outstanding_amt <= 0.0:
			item_qty = int((abs(outstanding_amt) + 200) / 100)
			make_sales_order(qty=item_qty)

		if not credit_limit:
			set_credit_limit("_Test Customer", "_Test Company", outstanding_amt - 50)

		# Sales Order
		so = make_sales_order(do_not_submit=True)
		self.assertRaises(frappe.ValidationError, so.submit)

		# Delivery Note
		dn = create_delivery_note(do_not_submit=True)
		self.assertRaises(frappe.ValidationError, dn.submit)

		# Sales Invoice
		si = create_sales_invoice(do_not_submit=True)
		self.assertRaises(frappe.ValidationError, si.submit)

		if credit_limit > outstanding_amt:
			set_credit_limit("_Test Customer", "_Test Company", credit_limit)

		# Makes Sales invoice from Sales Order
		so.save(ignore_permissions=True)
		si = make_sales_invoice(so.name)
		si.save(ignore_permissions=True)
		self.assertRaises(frappe.ValidationError, make_sales_order)

	def test_customer_credit_limit_on_change(self):
		outstanding_amt = self.get_customer_outstanding_amount()
		customer = frappe.get_doc("Customer", "_Test Customer")
		customer.append("credit_limits", {"credit_limit": flt(outstanding_amt - 100), "company": "_Test Company"})

		""" define new credit limit for same company """
		customer.append("credit_limits", {"credit_limit": flt(outstanding_amt - 100), "company": "_Test Company"})
		self.assertRaises(frappe.ValidationError, customer.save)

	def test_customer_payment_terms(self):
		frappe.db.set_value(
			"Customer", "_Test Customer With Template", "payment_terms", "_Test Payment Term Template 3")

		due_date = get_due_date("2016-01-22", party_type="Customer", party="_Test Customer With Template")
		self.assertEqual(due_date, getdate("2016-02-21"))

		due_date = get_due_date("2017-01-22", party_type="Customer", party="_Test Customer With Template")
		self.assertEqual(due_date, getdate("2017-02-21"))

		frappe.db.set_value(
			"Customer", "_Test Customer With Template", "payment_terms", "_Test Payment Term Template 1")

		due_date = get_due_date("2016-01-22", party_type="Customer", party="_Test Customer With Template")
		self.assertEqual(due_date, getdate("2016-02-29"))

		due_date = get_due_date("2017-01-22", party_type="Customer", party="_Test Customer With Template")
		self.assertEqual(due_date, getdate("2017-02-28"))

		frappe.db.set_value("Customer", "_Test Customer With Template", "payment_terms", "")

		# No default payment term template attached
		due_date = get_due_date("2016-01-22", party_type="Customer", party="_Test Customer")
		self.assertEqual(due_date, getdate("2016-01-22"))

		due_date = get_due_date("2017-01-22", party_type="Customer", party="_Test Customer")
		self.assertEqual(due_date, getdate("2017-01-22"))


class TestCustomerContactsAndNotifications(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_customer")
		self.addCleanup(frappe.db.rollback, save_point="before_test_customer")

	def test_naming_by_customer_name(self):
		with patch.object(frappe.defaults, "get_global_default", return_value="Customer Name"):
			first = make_customer(customer_name="  _Test   Named Customer ")
			second = make_customer(customer_name="_Test Named Customer")
			third = make_customer(customer_name="_Test Named Customer")

		self.assertEqual((first.name, first.customer_name), ("_Test Named Customer", "_Test Named Customer"))
		self.assertEqual((second.name, third.name), ("_Test Named Customer - 1", "_Test Named Customer - 2"))

	def test_customer_group_selection(self):
		frappe.get_doc({
			"doctype": "Customer Group",
			"customer_group_name": "_Test Customer Group Locked",
			"parent_customer_group": "All Customer Groups",
			# Only group nodes can disable their selection
			"is_group": 1,
			"disable_selection": 1,
		}).insert()
		with self.assertRaises(frappe.ValidationError) as error:
			make_customer(customer_group="_Test Customer Group Locked")
		self.assertIn("not allowed to select", str(error.exception))

		# Only when it's selected, not when the group is locked later
		customer = make_customer()
		frappe.db.set_value("Customer Group", "_Test Customer Group", "disable_selection", 1)
		self.addCleanup(frappe.clear_document_cache, "Customer Group", "_Test Customer Group")
		customer.save()
		customer.customer_group = "_Test Customer Group Locked"
		self.assertRaises(frappe.ValidationError, customer.save)

	def test_customer_group_overrides(self):
		frappe.get_doc({
			"doctype": "Customer Group",
			"customer_group_name": "_Test Customer Group Cash",
			"parent_customer_group": "All Customer Groups",
			"customer_type": "Company",
			"cash_billing": "Yes",
			"is_goodwill_customer": "No",
		}).insert()

		customer = make_customer(customer_group="_Test Customer Group Cash", customer_type="Individual")
		self.assertEqual((customer.customer_type, customer.cash_billing, customer.is_goodwill_customer), ("Company", 1, 0))

		from erpnext.selling.doctype.customer.customer import get_customer_override_values
		out = get_customer_override_values(json.dumps({"customer_group": "_Test Customer Group Cash"}))
		self.assertEqual(out["values"], {"customer_type": "Company", "cash_billing": 1, "is_goodwill_customer": 0})

		customer.cash_billing = 0
		self.assertRaises(frappe.ValidationError, customer.save)

	def test_default_bank_account(self):
		bank = frappe.db.get_value("Bank", {}) or frappe.get_doc({"doctype": "Bank", "bank_name": "_Test Customer Bank"}).insert().name
		bank_account = frappe.get_doc({
			"doctype": "Bank Account",
			"account_name": "_Test Customer Bank Account",
			"bank": bank,
			"is_company_account": 0,
		}).insert(ignore_mandatory=True)
		with self.assertRaises(frappe.ValidationError) as error:
			make_customer(default_bank_account=bank_account.name)
		self.assertIn("is not a company bank account", str(error.exception))

	def test_duplicate_tax_ids(self):
		make_customer(tax_id="1234567-8")

		# A warning unless the settings say so
		make_customer(tax_id="1234567-8")
		with change_settings("Selling Settings", {"validate_duplicate_customer_ntn": 1}):
			self.assertRaises(frappe.ValidationError, make_customer, tax_id="1234567-8")

			# Unchanged tax ids of existing customers aren't checked again
			existing = frappe.get_last_doc("Customer", {"tax_id": "1234567-8"})
			existing.save()

			with change_settings("Selling Settings", {"role_allowed_to_duplicate_customer_ntn": "System Manager"}):
				make_customer(tax_id="1234567-8")

	def test_duplicate_mobile_no(self):
		make_customer(mobile_no="03001234567", customer_type="Individual")

		with change_settings("Selling Settings", {"validate_duplicate_customer_mobile": "For Individual Customers"}):
			self.assertRaises(frappe.ValidationError, make_customer, mobile_no="03001234567", customer_type="Individual")
			make_customer(mobile_no="03001234567", customer_type="Company")

		with change_settings("Selling Settings", {"validate_duplicate_customer_mobile": "For All Customers"}):
			self.assertRaises(frappe.ValidationError, make_customer, mobile_no="03001234567", customer_type="Company")

		with change_settings("Selling Settings", {"validate_duplicate_customer_email": "For All Customers"}):
			make_customer(email_id="duplicate_customer@example.com")
			self.assertRaises(frappe.ValidationError, make_customer, email_id="duplicate_customer@example.com")

	def test_primary_contact(self):
		customer = make_customer(contact_first_name="Ali", mobile_no="03001234567", mobile_no_2="03007654321", email_id="ali@example.com")
		contact = frappe.get_doc("Contact", customer.customer_primary_contact)
		self.assertEqual((contact.first_name, contact.mobile_no, contact.mobile_no_2, contact.email_id), ("Ali", "03001234567", "03007654321", "ali@example.com"))
		self.assertTrue(contact.has_link("Customer", customer.name))

		# Changes on the customer go to the contact
		customer.reload()
		customer.mobile_no = "03111234567"
		customer.save()
		self.assertEqual(frappe.db.get_value("Contact", contact.name, "mobile_no"), "03111234567")

		# And the contact's back to the customer when asked
		frappe.db.set_value("Contact", contact.name, "first_name", "Ahmed")
		customer.reload()
		customer.flags.pull_contact = True
		customer.save()
		self.assertEqual(frappe.db.get_value("Customer", customer.name, "contact_first_name"), "Ahmed")

		from erpnext.selling.doctype.customer.customer import get_customer_primary_contact, get_primary_contact_details
		self.assertEqual(get_primary_contact_details(contact.name)["mobile_no"], "03111234567")
		self.assertIn(contact.name, [d[0] for d in get_customer_primary_contact("Contact", "", "name", 0, 20, {"customer": customer.name})])

		# Without contact details, the customer's contact is the default one
		other = make_customer()
		self.assertIsNone(other.customer_primary_contact)

	def test_primary_address(self):
		customer = make_customer(address_line1="1 Mall Road", city="Lahore", country="Pakistan")
		address = frappe.get_doc("Address", customer.customer_primary_address)
		self.assertEqual((address.address_line1, address.city, address.country), ("1 Mall Road", "Lahore", "Pakistan"))
		self.assertIn("1 Mall Road", frappe.db.get_value("Customer", customer.name, "primary_address"))

		customer.reload()
		customer.city = "Karachi"
		customer.save()
		self.assertEqual(frappe.db.get_value("Address", address.name, "city"), "Karachi")

		from erpnext.selling.doctype.customer.customer import get_primary_address_details
		self.assertEqual(get_primary_address_details(address.name)["city"], "Karachi")

		# City and country are needed to make an address
		with self.assertRaises(frappe.ValidationError) as error:
			make_customer(address_line1="2 Mall Road")
		self.assertIn("mandatory to create address", str(error.exception))

	def test_default_primary_contact_and_address(self):
		customer = make_customer()
		contact = frappe.get_doc({
			"doctype": "Contact",
			"first_name": "Ali",
			"is_primary_contact": 1,
			"links": [{"link_doctype": "Customer", "link_name": customer.name}],
		}).insert()
		address = frappe.get_doc({
			"doctype": "Address",
			"address_line1": "1 Mall Road",
			"city": "Lahore",
			"country": "Pakistan",
			"is_primary_address": 1,
			"links": [{"link_doctype": "Customer", "link_name": customer.name}],
		}).insert()

		frappe.db.set_value("Customer", customer.name, {"customer_primary_contact": None, "customer_primary_address": None})
		customer.reload()
		customer.save()

		self.assertEqual((customer.customer_primary_contact, customer.customer_primary_address), (contact.name, address.name))
		self.assertEqual(
			frappe.db.get_value("Customer", customer.name, ["customer_primary_contact", "customer_primary_address"]),
			(contact.name, address.name),
		)
		self.assertEqual(customer.contact_first_name, "Ali")
		self.assertIn("1 Mall Road", customer.primary_address)

	def test_customer_from_lead(self):
		from crm.crm.doctype.lead.test_lead import make_lead

		lead = make_lead()
		contact = frappe.get_doc({
			"doctype": "Contact",
			"first_name": "_Test Lead Contact",
			"links": [{"link_doctype": "Lead", "link_name": lead.name}],
		}).insert()
		address = frappe.get_doc({
			"doctype": "Address",
			"address_title": "_Test Lead Address",
			"address_line1": "3 Mall Road",
			"city": "Lahore",
			"country": "Pakistan",
			"links": [{"link_doctype": "Lead", "link_name": lead.name}],
		}).insert()

		customer = make_customer(lead_name=lead.name)
		self.assertEqual(frappe.db.get_value("Lead", lead.name, ["customer", "status"]), (customer.name, "Converted"))
		self.assertTrue(frappe.get_doc("Contact", contact.name).has_link("Customer", customer.name))
		self.assertTrue(frappe.get_doc("Address", address.name).has_link("Customer", customer.name))

		# Deleting the customer unlinks the lead
		frappe.delete_doc("Customer", customer.name)
		self.assertEqual(frappe.db.get_value("Lead", lead.name, ["customer", "status"]), (None, "Interested"))

	def test_duplicate_credit_limit(self):
		customer = make_customer()
		customer.append("credit_limits", {"company": "_Test Company", "credit_limit": 1000})
		customer.append("credit_limits", {"company": "_Test Company", "credit_limit": 2000})
		with self.assertRaises(frappe.ValidationError) as error:
			customer.save()
		self.assertIn("already defined for the Company", str(error.exception))

	def test_mappers(self):
		from erpnext.selling.doctype.customer.customer import make_opportunity, make_quotation

		customer = make_customer(contact_first_name="Ali", email_id="ali@example.com")
		quotation = make_quotation(customer.name)
		self.assertEqual((quotation.quotation_to, quotation.party_name, quotation.contact_person), ("Customer", customer.name, customer.customer_primary_contact))

		opportunity = make_opportunity(customer.name)
		self.assertEqual((opportunity.opportunity_from, opportunity.party_name, opportunity.contact_person), ("Customer", customer.name, customer.customer_primary_contact))

	def test_internal_company_customer(self):
		from erpnext.selling.doctype.customer.customer import is_internal_company_customer

		# One customer per represented company
		customer = frappe.db.get_value("Customer", {"represents_company": "_Test Company 1"})
		if not customer:
			customer = make_customer(is_internal_customer=1, represents_company="_Test Company 1", companies=[{"company": "_Test Company"}]).name
		frappe.db.set_value("Customer", customer, "is_internal_customer", 1)
		self.addCleanup(frappe.clear_document_cache, "Customer", customer)
		self.assertEqual(is_internal_company_customer(customer, "_Test Company 1"), 1)
		self.assertEqual(is_internal_company_customer(customer, "_Test Company"), 0)
		self.assertEqual(is_internal_company_customer("_Test Customer", "_Test Company 1"), 0)
		self.assertEqual(is_internal_company_customer(None, "_Test Company 1"), 0)

	def test_birthday_notifications(self):
		from erpnext.selling.doctype.customer import customer as customer_module

		today = getdate()
		birthday = make_customer(date_of_birth=today.replace(year=1990))
		make_customer(date_of_birth="1990-01-01" if (today.month, today.day) != (1, 1) else "1990-01-02")

		self.assertTrue(birthday.validate_notification("Customer Birthday"))
		self.assertFalse(make_customer().validate_notification("Customer Birthday"))
		self.assertRaises(frappe.ValidationError, make_customer().validate_notification, "Customer Birthday", throw=True)
		self.assertEqual([d.name for d in customer_module.get_customers_for_birthday_notifications(today)], [birthday.name])
		self.assertEqual(str(customer_module.get_customer_birthday_scheduled_time("2030-01-01")), "2030-01-01 00:00:00")

		with patch.object(customer_module.Customer, "send_customer_birthday_notification") as send:
			customer_module.send_customer_birthday_notifications()
			send.assert_not_called()

			with patch.object(customer_module, "automated_customer_birthday_enabled", return_value=True), patch.object(frappe.db, "commit"):
				customer_module.send_customer_birthday_notifications()
				send.assert_called_once()

				# Once a day
				customer_module.send_customer_birthday_notifications()
				send.assert_called_once()

		with patch.object(customer_module.Customer, "run_method") as run_method:
			birthday.send_customer_birthday_notification()
		run_method.assert_called_once_with("notify_customer_birthday")

	def test_birthday_leap_day_and_disabled(self):
		from erpnext.selling.doctype.customer.customer import get_customers_for_birthday_notifications

		leap_day = make_customer(date_of_birth="1992-02-29")
		feb_28 = make_customer(date_of_birth="1990-02-28")
		disabled = make_customer(date_of_birth="1990-02-28", disabled=1)
		ours = {leap_day.name, feb_28.name, disabled.name}

		def birthdays(date):
			return {d.name for d in get_customers_for_birthday_notifications(date)} & ours

		# In a year without 29 February, on 28 February; disabled customers get none
		self.assertEqual(birthdays("2031-02-28"), {leap_day.name, feb_28.name})
		self.assertEqual(birthdays("2032-02-28"), {feb_28.name})
		self.assertEqual(birthdays("2032-02-29"), {leap_day.name})

	def test_birthday_notification_time(self):
		from erpnext.selling.doctype.customer import customer as customer_module

		with (
			patch.object(customer_module, "automated_customer_birthday_enabled", return_value=True),
			patch.object(customer_module, "now_datetime", return_value=now_datetime().replace(hour=0, minute=0)),
			patch.object(customer_module, "get_customer_birthday_scheduled_time", return_value=now_datetime().replace(hour=23)),
			patch.object(customer_module, "get_customers_for_birthday_notifications") as get_customers,
		):
			customer_module.send_customer_birthday_notifications()
		get_customers.assert_not_called()


def make_customer(**args):
	customer = frappe.get_doc({
		"doctype": "Customer",
		"customer_name": f"_Test Customer {frappe.generate_hash(length=8)}",
		"customer_group": "_Test Customer Group",
		"territory": "_Test Territory",
	})
	customer.update(args)
	customer.insert()
	return customer


def get_customer_dict(customer_name):
	return {
		 "customer_group": "_Test Customer Group",
		 "customer_name": customer_name,
		 "customer_type": "Individual",
		 "doctype": "Customer",
		 "territory": "_Test Territory",
	}


def set_credit_limit(customer, company, credit_limit):
	customer = frappe.get_doc("Customer", customer)
	existing_row = None
	for d in customer.credit_limits:
		if d.company == company:
			existing_row = d
			d.credit_limit = credit_limit
			d.db_update()
			break

	if not existing_row:
		customer.append("credit_limits", {
			"company": company,
			"credit_limit": credit_limit,
		})
		customer.credit_limits[-1].db_insert()
