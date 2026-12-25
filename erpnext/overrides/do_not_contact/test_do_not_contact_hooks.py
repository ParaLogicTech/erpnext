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
		invoice.db_set({"bill_to": self.customer, "contact_mobile": OTHER})

		self.assertEqual(
			get_blocked_recipients([NUMBER, OTHER], "SMS", "Sales Invoice", invoice.name), [NUMBER],
		)

	def test_supplier_of_customer_order(self):
		order = create_purchase_order(do_not_submit=True)
		order.db_set({"customer": self.customer, "contact_mobile": OTHER})

		self.assertEqual(
			get_blocked_recipients([NUMBER, OTHER], "SMS", "Purchase Order", order.name), [NUMBER],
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
	frappe.get_doc({
		"doctype": "Contact",
		"first_name": customer.customer_name,
		"phone_nos": [{"phone": mobile_no, "is_primary_mobile_no": 1}],
		"links": [{"link_doctype": "Customer", "link_name": customer.name}],
	}).insert()
	return customer.name
