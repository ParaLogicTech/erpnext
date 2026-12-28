# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt


from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, change_settings
from frappe.utils import add_days, nowdate

from erpnext.accounts.doctype.bank_account.test_bank_account import make_test_bank_account
from erpnext.accounts.doctype.payment_request import payment_request
from erpnext.accounts.doctype.payment_request.payment_request import (
	PaymentRequest,
	get_reference_document_details,
	make_payment_entry,
	make_payment_order,
	make_payment_request,
)
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.setup.utils import get_exchange_rate
from erpnext.tests.utils import get_user_without_roles

test_dependencies = ["Currency Exchange", "Journal Entry", "Contact", "Address"]

payment_gateway = {
	"doctype": "Payment Gateway",
	"gateway": "_Test Gateway",
}

payment_method = [
	{
		"doctype": "Payment Gateway Account",
		"company": "_Test Company",
		"is_default": 1,
		"payment_gateway": "_Test Gateway",
		"payment_account": "_Test Bank - _TC",
		"currency": "INR",
	},
	{
		"doctype": "Payment Gateway Account",
		"company": "_Test Company",
		"payment_gateway": "_Test Gateway",
		"payment_account": "_Test Bank USD - _TC",
		"currency": "USD",
	},
]


def submit_payment_request(reference_doctype, reference_name, **kwargs):
	kwargs.setdefault("contact_email", "test_payment_request@example.com")
	pr = make_payment_request(dt=reference_doctype, dn=reference_name, mute_notification=1, **kwargs)
	pr.insert()
	pr.submit()
	return pr


class TestPaymentRequest(IntegrationTestCase):
	def setUp(self):
		if not frappe.db.get_value("Payment Gateway", payment_gateway["gateway"], "name"):
			frappe.get_doc(payment_gateway).insert(ignore_permissions=True)

		for method in payment_method:
			if not frappe.db.get_value("Payment Gateway Account", {"payment_gateway": method["payment_gateway"],
				"currency": method["currency"]}, "name"):
				frappe.get_doc(method).insert(ignore_permissions=True)

	def test_payment_request_linkings(self):
		so_inr = make_sales_order(currency="INR")
		pr = make_payment_request(dt="Sales Order", dn=so_inr.name, recipient_id="saurabh@erpnext.com")

		self.assertEqual(pr.reference_doctype, "Sales Order")
		self.assertEqual(pr.reference_name, so_inr.name)
		self.assertEqual(pr.currency, "INR")

		conversion_rate = get_exchange_rate("USD", "INR")

		si_usd = create_sales_invoice(currency="USD", conversion_rate=conversion_rate)
		pr = make_payment_request(dt="Sales Invoice", dn=si_usd.name, recipient_id="saurabh@erpnext.com")

		self.assertEqual(pr.reference_doctype, "Sales Invoice")
		self.assertEqual(pr.reference_name, si_usd.name)
		self.assertEqual(pr.currency, "USD")

	def test_payment_entry(self):
		frappe.db.set_value("Company", "_Test Company",
			"exchange_gain_loss_account", "_Test Exchange Gain/Loss - _TC")
		frappe.db.set_value("Company", "_Test Company", "write_off_account", "_Test Write Off - _TC")
		frappe.db.set_value("Company", "_Test Company", "cost_center", "_Test Cost Center - _TC")

		so_inr = make_sales_order(currency="INR")
		pr = submit_payment_request("Sales Order", so_inr.name)
		pe = pr.create_payment_entry(submit=True)

		so_inr = frappe.get_doc("Sales Order", so_inr.name)

		self.assertEqual(so_inr.advance_paid, 1000)

		si_usd = create_sales_invoice(customer="_Test Customer USD", debit_to="_Test Receivable USD - _TC",
			currency="USD", conversion_rate=50)

		pr = submit_payment_request("Sales Invoice", si_usd.name, payment_gateway="_Test Gateway")

		pe = pr.create_payment_entry(submit=True)

		expected_gle = dict((d[0], d) for d in [
			["_Test Receivable USD - _TC", 0, 5000, si_usd.name],
			[pr.payment_account, 6290.0, 0, None],
			["_Test Exchange Gain/Loss - _TC", 0, 1290, None],
		])

		gl_entries = frappe.db.sql("""select account, debit, credit, against_voucher
			from `tabGL Entry` where voucher_type='Payment Entry' and voucher_no=%s
			order by account asc""", pe.name, as_dict=1)

		self.assertTrue(gl_entries)

		for _i, gle in enumerate(gl_entries):
			self.assertEqual(expected_gle[gle.account][0], gle.account)
			self.assertEqual(expected_gle[gle.account][1], gle.debit)
			self.assertEqual(expected_gle[gle.account][2], gle.credit)
			self.assertEqual(expected_gle[gle.account][3], gle.against_voucher)

	def test_status(self):
		si_usd = create_sales_invoice(customer="_Test Customer USD", debit_to="_Test Receivable USD - _TC",
			currency="USD", conversion_rate=50)

		pr = submit_payment_request("Sales Invoice", si_usd.name, payment_gateway="_Test Gateway")

		pe = pr.create_payment_entry(submit=True)
		pr.load_from_db()

		self.assertEqual(pr.status, "Paid")

		pe.cancel()
		pr.load_from_db()

		self.assertEqual(pr.status, "Requested")

	def test_multiple_payment_entries_against_sales_order(self):
		# Make Sales Order, grand_total = 1000
		so = make_sales_order()

		# Payment Request amount = 200
		pr1 = make_payment_request(dt="Sales Order", dn=so.name,
			contact_email="test_payment_request@example.com", return_doc=1)
		pr1.grand_total = 200
		pr1.submit()

		# Make a 2nd Payment Request
		pr2 = make_payment_request(dt="Sales Order", dn=so.name,
			contact_email="test_payment_request@example.com", return_doc=1)

		self.assertEqual(pr2.grand_total, 800)

		# Try to make Payment Request more than SO amount, should give validation
		pr2.grand_total = 900
		self.assertRaises(frappe.ValidationError, pr2.save)


class TestPaymentRequestValidations(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_payment_request")
		self.addCleanup(frappe.db.rollback, save_point="before_test_payment_request")

	def test_bank_account(self):
		company_account = make_test_bank_account("_Test PR Company Bank", company="_Test Company",
			gl_account="_Test Bank - _TC")
		supplier_account = make_test_bank_account("_Test PR Supplier Bank", party_type="Supplier", party="_Test Supplier")

		pr = frappe.new_doc("Payment Request")
		pr.update({"company": "_Test Company", "party_type": "Supplier", "party": "_Test Supplier"})
		for bank_account in (company_account, supplier_account):
			pr.bank_account = bank_account
			pr.validate_bank_account()

		# Another party's account
		pr.party = "_Test Supplier 1"
		self.assertRaises(frappe.ValidationError, pr.validate_bank_account)

		# Another company's account
		pr.update({"company": "_Test Company 1", "bank_account": company_account})
		self.assertRaises(frappe.ValidationError, pr.validate_bank_account)

	def test_reference_document(self):
		so = make_sales_order(do_not_submit=True)
		self.assertRaises(frappe.ValidationError, make_payment_request, dt="Sales Order")
		self.assertRaises(frappe.ValidationError, make_payment_request, dt="Quotation", dn="_Test Quotation")

		# The reference document must be submitted
		pr = make_test_payment_request("Sales Order", so.name)
		self.assertRaises(frappe.ValidationError, pr.insert)

		so.submit()
		pr = make_test_payment_request("Sales Order", so.name)
		pr.party = "_Test Customer 1"
		self.assertRaises(frappe.ValidationError, pr.insert)

		pr = make_test_payment_request("Sales Order", so.name)
		pr.company = "_Test Company 1"
		self.assertRaises(frappe.ValidationError, pr.insert)

		pr = make_test_payment_request("Sales Order", so.name)
		pr.reference_doctype = "Quotation"
		self.assertRaises(frappe.ValidationError, pr.insert)

	def test_project_mismatch(self):
		from erpnext.projects.doctype.project.test_project import create_project

		so = make_sales_order(do_not_save=True)
		so.project = create_project().name
		so.insert()
		so.submit()

		pr = make_test_payment_request("Sales Order", so.name)
		pr.project = create_project().name
		with self.assertRaises(frappe.ValidationError) as error:
			pr.insert()
		self.assertIn(pr.project, str(error.exception))
		self.assertIn(so.project, str(error.exception))

	def test_project_reference(self):
		from erpnext.projects.doctype.project.test_project import create_project

		project = create_project(customer="_Test Customer")
		so = make_sales_order(do_not_save=True)
		so.project = project.name
		so.insert()
		so.submit()

		pr = make_test_payment_request("Project", project.name)
		self.assertEqual((pr.party_type, pr.party, pr.project, pr.payment_request_type), ("Customer", "_Test Customer", project.name, "Inward"))
		pr.grand_total = 300
		pr.insert()
		pr.submit()
		self.assertEqual(pr.status, "Requested")

		# A Project's request is paid by its own Payment Entries
		pe = pr.create_payment_entry(submit=True)
		self.assertEqual((pe.payment_request, pe.received_amount_after_tax), (pr.name, 300))
		pr.reload()
		self.assertEqual(pr.status, "Paid")

		pr = make_test_payment_request("Project", project.name)
		pr.party_type = "Supplier"
		pr.party = "_Test Supplier"
		self.assertRaises(frappe.ValidationError, pr.insert)

	def test_amount(self):
		so = make_sales_order(qty=1, rate=100)

		pr = make_test_payment_request("Sales Order", so.name)
		self.assertEqual(pr.grand_total, 100)
		for amount in (-10, 150):
			pr.grand_total = amount
			self.assertRaises(frappe.ValidationError, pr.insert)

		pr.grand_total = 60
		pr.insert()
		pr.submit()

		# Only the rest can be requested
		pr = make_test_payment_request("Sales Order", so.name)
		self.assertEqual(pr.grand_total, 40)
		pr.grand_total = 50
		self.assertRaises(frappe.ValidationError, pr.insert)

	def test_contact(self):
		so = make_sales_order()
		pr = make_payment_request(dt="Sales Order", dn=so.name, mute_notification=1)
		pr.contact_email = pr.contact_mobile = None
		self.assertRaises(frappe.ValidationError, pr.insert)

		pr.contact_email = "not an email"
		self.assertRaises(frappe.ValidationError, pr.insert)

		pr.contact_email = None
		pr.contact_mobile = "+923001234567"
		pr.insert()

	def test_expiry_date(self):
		so = make_sales_order()
		allowed = frappe._dict({"expiry_date_allowed": 1, "expiry_time_allowed": 1})

		with patch.object(payment_request, "get_payment_gateway_account_details", return_value=allowed):
			pr = make_test_payment_request("Sales Order", so.name)
			pr.expiry_date = add_days(nowdate(), -1)
			self.assertRaises(frappe.ValidationError, pr.insert)

			pr.expiry_date = nowdate()
			pr.expiry_time = "00:00:00"
			self.assertRaises(frappe.ValidationError, pr.insert)

			pr.expiry_date = add_days(nowdate(), 1)
			pr.transaction_date = add_days(nowdate(), 2)
			self.assertRaises(frappe.ValidationError, pr.insert)

			pr.transaction_date = nowdate()
			pr.insert()
			self.assertEqual(str(pr.expiry_date), add_days(nowdate(), 1))

		# Without a gateway that supports it, there's no expiry
		pr.save()
		self.assertEqual((pr.expiry_date, pr.expiry_time), (None, None))

	def test_mandatory_cost_center(self):
		so = make_sales_order()
		pr = make_test_payment_request("Sales Order", so.name)
		pr.cost_center = None
		pr.insert()

		with change_settings("Accounts Settings", {"cost_center_mandatory_in_entry_of_bs_account": 1}):
			self.assertRaises(frappe.ValidationError, pr.submit)

	def test_pos(self):
		so = make_sales_order()
		pr = make_test_payment_request("Sales Order", so.name)
		pr.is_pos = 1
		with patch.object(payment_request, "get_pos_profile", return_value=None):
			self.assertRaises(frappe.ValidationError, pr.insert)

	def test_outward_request(self):
		po = create_purchase_order(rate=100, qty=2)
		pr = make_test_payment_request("Purchase Order", po.name)
		self.assertEqual((pr.payment_request_type, pr.party_type, pr.party, pr.grand_total), ("Outward", "Supplier", "_Test Supplier", 200))
		pr.mode_of_payment = "Cash"
		pr.insert()
		pr.submit()
		self.assertEqual(pr.status, "Initiated")

		order = make_payment_order(pr.name)
		self.assertEqual(order.payment_order_type, "Payment Request")
		self.assertEqual([(d.reference_name, d.amount, d.supplier, d.payment_request, d.account) for d in order.references], [
			(po.name, 200, "_Test Supplier", pr.name, pr.payment_account),
		])

	def test_reference_document_details(self):
		so = make_sales_order(qty=1, rate=100)
		details = get_reference_document_details("Sales Order", so.name)

		self.assertEqual((details.party_type, details.party, details.company, details.grand_total), ("Customer", "_Test Customer", "_Test Company", 100))
		self.assertEqual(details.subject, f"Payment Request for {so.name}")
		self.assertEqual(PaymentRequest.get_reference_document_details(frappe.get_doc("Quotation", {"docstatus": ["<", 2]})), {})

	def test_notifications(self):
		so = make_sales_order()
		pr = make_test_payment_request("Sales Order", so.name)
		pr.mute_notification = 0
		pr.insert()

		self.assertFalse(pr.validate_notification("Payment Link"))
		self.assertRaises(frappe.ValidationError, pr.validate_notification, "Payment Link", throw=True)
		self.assertTrue(pr.validate_notification("Other"))

		pr.submit()
		with patch.object(PaymentRequest, "run_method") as run_method:
			pr.trigger_payment_request_notification()
		self.assertEqual([c.args[0] for c in run_method.call_args_list], ["notify_payment_request"])

		pr.payment_url = "https://pay.example.com/1"
		self.assertTrue(pr.validate_notification("Payment Link"))
		with patch.object(PaymentRequest, "run_method") as run_method:
			pr.trigger_payment_request_notification()
		self.assertEqual([c.args[0] for c in run_method.call_args_list], ["notify_payment_request", "notify_payment_url"])

		# Muted requests don't send the link
		pr.mute_notification = 1
		self.assertFalse(pr.validate_notification("Payment Link"))
		self.assertRaises(frappe.ValidationError, pr.validate_notification, "Payment Link", throw=True)
		with patch.object(PaymentRequest, "run_method") as run_method:
			pr.trigger_payment_request_notification()
		run_method.assert_not_called()

		# Received and error notifications
		self.assertFalse(pr.validate_notification("Payment Received"))
		self.assertFalse(pr.validate_notification("Payment Error"))
		pr.payment_entry_creation_failed = 1
		self.assertTrue(pr.validate_notification("Payment Error"))
		with patch.object(PaymentRequest, "run_method") as run_method:
			pr.trigger_payment_error_notification()
		run_method.assert_called_once_with("notify_payment_error")

		self.assertEqual(pr.get_notification_attachment()[0]["name"], so.name)
		self.assertEqual(pr.get_notification_attachment("Payment Received"), [])

		# Draft and outward requests send none
		draft = make_test_payment_request("Sales Order", make_sales_order().name)
		self.assertFalse(draft.validate_notification("Payment Link"))
		self.assertRaises(frappe.ValidationError, draft.validate_notification, "Payment Received", throw=True)

	def test_payment_authorized(self):
		so = make_sales_order(qty=1, rate=100)
		pr = make_test_payment_request("Sales Order", so.name)
		pr.mode_of_payment = "Cash"
		pr.make_sales_invoice = 1
		pr.insert()
		pr.submit()

		self.assertEqual(pr.on_payment_authorized(None), None)
		self.assertEqual(pr.on_payment_authorized("Pending"), None)

		# The gateway commits after each step
		with patch.object(frappe.db, "commit"), patch.object(PaymentRequest, "run_method") as run_method:
			pr.on_payment_authorized("Completed", reference_no="GATEWAY-1", amount=100)

		self.assertEqual(pr.status, "Paid")
		pe = frappe.get_doc("Payment Entry", {"payment_request": pr.name})
		self.assertEqual((pe.docstatus, pe.reference_no, pe.paid_amount), (1, "GATEWAY-1", 100))
		self.assertIn("notify_payment_received", [c.args[0] for c in run_method.call_args_list])
		self.assertTrue(frappe.db.exists("Sales Invoice Item", {"sales_order": so.name, "docstatus": 1}))
		self.assertEqual(pr.get_notification_attachment("Payment Received")[0]["name"], pe.name)

		# Paid requests can't be paid again, or cancelled while paid
		with (
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
			patch.object(PaymentRequest, "run_method") as run_method,
		):
			self.assertRaises(frappe.ValidationError, pr.on_payment_authorized, "Authorized")
		self.assertEqual(frappe.db.get_value("Payment Request", pr.name, "payment_entry_creation_failed"), 1)
		run_method.assert_any_call("notify_payment_error")
		self.assertRaises(frappe.ValidationError, frappe.get_doc("Payment Request", pr.name).cancel)

	def test_make_payment_entry(self):
		so = make_sales_order(qty=1, rate=100)
		pr = make_test_payment_request("Sales Order", so.name)
		pr.mode_of_payment = "Cash"
		pr.insert()
		pr.submit()

		pe = make_payment_entry(pr.name)
		self.assertEqual((pe.docstatus, pe.payment_request, pe.received_amount, pe.reference_no), (0, pr.name, 100, None))
		self.assertIn(pr.name, pe.remarks)

		# Cancelling a request that isn't paid
		pr.cancel()
		self.assertEqual(frappe.db.get_value("Payment Request", pr.name, "status"), "Cancelled")

	def test_payment_authorized_without_permissions(self):
		# A payment gateway confirms the payment as a user who can't open the order, payments or invoices
		so = make_sales_order(qty=1, rate=100)
		pr = make_test_payment_request("Sales Order", so.name)
		pr.mode_of_payment = "Cash"
		pr.make_sales_invoice = 1
		pr.insert()
		pr.submit()

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(get_user_without_roles())
		with patch.object(frappe.db, "commit"), patch.object(PaymentRequest, "run_method"):
			pr.on_payment_authorized("Completed", reference_no="GATEWAY-1", amount=100)

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Payment Entry", {"payment_request": pr.name}, "docstatus"), 1)
		self.assertTrue(frappe.db.exists("Sales Invoice Item", {"sales_order": so.name, "docstatus": 1}))


def make_test_payment_request(reference_doctype, reference_name):
	return make_payment_request(
		dt=reference_doctype,
		dn=reference_name,
		contact_email="test_payment_request@example.com",
		mute_notification=1,
	)
