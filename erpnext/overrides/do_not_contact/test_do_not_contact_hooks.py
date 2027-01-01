import frappe
from crm.crm.doctype.lead.test_lead import make_lead
from frappe.tests.utils import FrappeTestCase
from frappe.utils.blocked_recipients import get_blocked_recipients

from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order

NUMBER = "03001118001"
OTHER = "03001118002"


class TestDoNotContactHooks(FrappeTestCase):
	def setUp(self):
		self.customer = make_do_not_contact_customer(NUMBER)

	def test_customer_messages(self):
		invoice = create_sales_invoice(customer=self.customer, do_not_submit=True)
		invoice.db_set("contact_mobile", OTHER)
		insurer = "03001118003"

		self.assertEqual(
			get_blocked_recipients([NUMBER, OTHER, insurer], "SMS", "Sales Invoice", invoice.name), [NUMBER, OTHER],
		)

		frappe.db.set_value("Customer", self.customer, "do_not_contact", 0)
		self.assertFalse(get_blocked_recipients([NUMBER, OTHER], "SMS", "Sales Invoice", invoice.name))

	def test_other_customer_in_document(self):
		invoice = create_sales_invoice(customer="_Test Customer", do_not_submit=True)
		invoice.db_set({"bill_to": self.customer, "contact_person": None, "contact_mobile": OTHER})

		self.assertEqual(
			get_blocked_recipients([NUMBER, OTHER], "SMS", "Sales Invoice", invoice.name), [NUMBER, OTHER],
		)

	def test_contact_of_bill_to(self):
		insurer, insurer_number = "_Test Customer 1", OTHER

		# contact of an insurer that can be contacted
		invoice = create_sales_invoice(customer=self.customer, do_not_submit=True)
		for contact_person in (make_contact(insurer, insurer_number), None):
			invoice.db_set({
				"bill_to": insurer, "contact_person": contact_person, "contact_mobile": insurer_number,
			})
			self.assertEqual(
				get_blocked_recipients([NUMBER, insurer_number], "SMS", "Sales Invoice", invoice.name), [NUMBER],
			)

		# contact of a bill to that can't
		invoice = create_sales_invoice(customer="_Test Customer", do_not_submit=True)
		invoice.db_set({"bill_to": self.customer, "contact_person": None, "contact_mobile": NUMBER})
		self.assertEqual(get_blocked_recipients([NUMBER], "SMS", "Sales Invoice", invoice.name), [NUMBER])

		# the customer's contact was selected instead
		contact = make_contact("_Test Customer", OTHER)
		invoice.db_set({"contact_person": contact, "contact_mobile": OTHER})
		self.assertFalse(get_blocked_recipients([OTHER], "SMS", "Sales Invoice", invoice.name))

	def test_supplier_of_customer_order(self):
		customer_contact = "03001118004"
		order = create_purchase_order(do_not_submit=True)
		order.db_set({
			"customer": self.customer, "contact_mobile": OTHER, "customer_contact_mobile": customer_contact,
		})

		self.assertEqual(
			get_blocked_recipients([NUMBER, OTHER, customer_contact], "SMS", "Purchase Order", order.name),
			[NUMBER, customer_contact],
		)

	def test_lead_of_customer(self):
		lead = make_lead(mobile_no=NUMBER, customer=self.customer)
		self.assertEqual(get_blocked_recipients([NUMBER], "SMS", "Lead", lead.name), [NUMBER])


def make_do_not_contact_customer(mobile_no):
	customer = frappe.get_doc({
		"doctype": "Customer",
		"customer_name": f"_Test Do Not Contact {frappe.generate_hash(length=6)}",
		"customer_group": "_Test Customer Group",
		"territory": "_Test Territory",
		"do_not_contact": 1,
	}).insert()
	make_contact(customer.name, mobile_no)
	return customer.name


def make_contact(customer, mobile_no):
	return frappe.get_doc({
		"doctype": "Contact",
		"first_name": f"_Test Do Not Contact {frappe.generate_hash(length=6)}",
		"phone_nos": [{"phone": mobile_no, "is_primary_mobile_no": 1}],
		"links": [{"link_doctype": "Customer", "link_name": customer}],
	}).insert().name
