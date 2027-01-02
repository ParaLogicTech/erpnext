# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, add_months, flt, getdate, nowdate

from erpnext.controllers.transaction_controller import update_child_items

test_dependencies = ["Product Bundle"]


class TestQuotation(FrappeTestCase):
	def test_make_quotation_without_terms(self):
		quotation = make_quotation(do_not_save=1)
		self.assertFalse(quotation.get("payment_schedule"))

		quotation.insert()

		self.assertTrue(quotation.payment_schedule)

	def test_make_sales_order_terms_copied(self):
		from erpnext.selling.doctype.quotation.quotation import make_sales_order

		quotation = frappe.copy_doc(test_records[0])
		quotation.transaction_date = nowdate()
		quotation.valid_till = add_months(quotation.transaction_date, 1)
		quotation.insert()
		quotation.submit()

		sales_order = make_sales_order(quotation.name)

		self.assertTrue(sales_order.get("payment_schedule"))

	def test_make_sales_order_with_different_currency(self):
		from erpnext.selling.doctype.quotation.quotation import make_sales_order

		quotation = frappe.copy_doc(test_records[0])
		quotation.transaction_date = nowdate()
		quotation.valid_till = add_months(quotation.transaction_date, 1)
		quotation.insert()
		quotation.submit()

		sales_order = make_sales_order(quotation.name)
		sales_order.currency = "USD"
		sales_order.conversion_rate = 20.0
		sales_order.delivery_date = "2019-01-01"
		sales_order.naming_series = "_T-Quotation-"
		sales_order.transaction_date = nowdate()
		sales_order.insert()

		self.assertEqual(sales_order.currency, "USD")
		self.assertNotEqual(sales_order.currency, quotation.currency)

	def test_make_sales_order(self):
		from erpnext.selling.doctype.quotation.quotation import make_sales_order

		quotation = frappe.copy_doc(test_records[0])
		quotation.transaction_date = nowdate()
		quotation.valid_till = add_months(quotation.transaction_date, 1)
		quotation.insert()

		self.assertRaises(frappe.ValidationError, make_sales_order, quotation.name)
		quotation.submit()

		sales_order = make_sales_order(quotation.name)

		self.assertEqual(sales_order.doctype, "Sales Order")
		self.assertEqual(len(sales_order.get("items")), 1)
		self.assertEqual(sales_order.get("items")[0].doctype, "Sales Order Item")
		self.assertEqual(sales_order.get("items")[0].quotation, quotation.name)
		self.assertEqual(sales_order.customer, "_Test Customer")

		sales_order.delivery_date = "2014-01-01"
		sales_order.naming_series = "_T-Quotation-"
		sales_order.transaction_date = nowdate()
		sales_order.insert()

	def test_make_sales_order_with_terms(self):
		from erpnext.selling.doctype.quotation.quotation import make_sales_order

		quotation = frappe.copy_doc(test_records[0])
		quotation.transaction_date = nowdate()
		quotation.valid_till = add_months(quotation.transaction_date, 1)
		quotation.update(
			{"payment_terms_template": "_Test Payment Term Template"},
		)
		quotation.insert()

		self.assertRaises(frappe.ValidationError, make_sales_order, quotation.name)
		quotation.save()
		quotation.submit()

		self.assertEqual(quotation.payment_schedule[0].payment_amount, 500.00)
		self.assertEqual(getdate(quotation.payment_schedule[0].due_date), getdate(quotation.transaction_date))
		self.assertEqual(quotation.payment_schedule[1].payment_amount, 500.00)
		self.assertEqual(getdate(quotation.payment_schedule[1].due_date), getdate(add_days(quotation.transaction_date, 30)))

		sales_order = make_sales_order(quotation.name)

		self.assertEqual(sales_order.doctype, "Sales Order")
		self.assertEqual(len(sales_order.get("items")), 1)
		self.assertEqual(sales_order.get("items")[0].doctype, "Sales Order Item")
		self.assertEqual(sales_order.get("items")[0].quotation, quotation.name)
		self.assertEqual(sales_order.customer, "_Test Customer")

		sales_order.delivery_date = "2014-01-01"
		sales_order.naming_series = "_T-Quotation-"
		sales_order.transaction_date = nowdate()
		sales_order.insert()

		self.assertEqual(sales_order.payment_schedule[0].payment_amount, 500.00)
		self.assertEqual(sales_order.payment_schedule[0].due_date, getdate(quotation.transaction_date))
		self.assertEqual(sales_order.payment_schedule[1].payment_amount, 500.00)
		self.assertEqual(
			sales_order.payment_schedule[1].due_date, getdate(add_days(quotation.transaction_date, 30)),
		)

	def test_valid_till(self):
		from erpnext.selling.doctype.quotation.quotation import make_sales_order

		quotation = frappe.copy_doc(test_records[0])
		quotation.valid_till = add_days(quotation.transaction_date, -1)
		self.assertRaises(frappe.ValidationError, quotation.validate)

		quotation.valid_till = add_days(nowdate(), -1)
		quotation.insert()
		quotation.submit()
		self.assertRaises(frappe.ValidationError, make_sales_order, quotation.name)

	def test_create_quotation_with_margin(self):
		from erpnext.selling.doctype.quotation.quotation import make_sales_order
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note, make_sales_invoice
		from erpnext.selling.doctype.sales_order.test_sales_order import set_test_item_price

		# The price list rate is taken from the item's price on save
		set_test_item_price(self, "_Test Item Home Desktop 100", "_Test Price List", 1500)
		rate_with_margin = flt((1500 * 18.75) / 100 + 1500)

		quotation = frappe.copy_doc(test_records[0])
		quotation.items[0].update({"price_list_rate": 1500, "margin_type": "Percentage", "margin_rate_or_amount": 18.75})
		quotation.transaction_date = nowdate()
		quotation.valid_till = add_months(quotation.transaction_date, 1)
		quotation.insert()

		self.assertEqual(quotation.get("items")[0].rate, rate_with_margin)
		self.assertRaises(frappe.ValidationError, make_sales_order, quotation.name)
		quotation.submit()

		sales_order = make_sales_order(quotation.name)
		sales_order.naming_series = "_T-Quotation-"
		sales_order.transaction_date = "2016-01-01"
		sales_order.delivery_date = "2016-01-02"

		sales_order.insert()

		self.assertEqual(quotation.get("items")[0].rate, rate_with_margin)

		sales_order.submit()

		dn = make_delivery_note(sales_order.name)
		self.assertEqual(quotation.get("items")[0].rate, rate_with_margin)
		dn.save()

		si = make_sales_invoice(sales_order.name)
		self.assertEqual(quotation.get("items")[0].rate, rate_with_margin)
		si.save()

	def test_quotation_expiry(self):
		from erpnext.selling.doctype.quotation.quotation import set_expired_status

		quotation_item = [
			{
				"item_code": "_Test Item",
				"warehouse": "",
				"qty": 1,
				"rate": 500,
			},
		]

		yesterday = add_days(nowdate(), -1)
		expired_quotation = make_quotation(item_list=quotation_item, transaction_date=yesterday, do_not_submit=True)
		expired_quotation.valid_till = yesterday
		expired_quotation.save()
		expired_quotation.submit()
		set_expired_status()
		expired_quotation.reload()
		self.assertEqual(expired_quotation.status, "Expired")

	def test_available_qty(self):
		from erpnext.stock.tests.test_stock_availability import WAREHOUSE, make_availability_example

		example = make_availability_example()

		quotation = make_quotation(party_name=example.customer_y, item_code=example.item_code, qty=5,
			warehouse=WAREHOUSE, do_not_submit=True)
		self.assertEqual(quotation.items[0].available_qty, 45)

		quotation = make_quotation(party_name=example.customer_w, item_code=example.item_code, qty=5,
			warehouse=WAREHOUSE, do_not_submit=True)
		self.assertEqual(quotation.items[0].available_qty, 25)

	def test_stock_qty_refreshed_on_load(self):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
		from erpnext.stock.tests.test_stock_availability import WAREHOUSE, make_availability_example

		example = make_availability_example()
		quotation = make_quotation(party_name=example.customer_y, item_code=example.item_code, qty=5,
			warehouse=WAREHOUSE)
		make_stock_entry(item_code=example.item_code, target=WAREHOUSE, qty=10, basic_rate=100)

		quotation = frappe.get_doc("Quotation", quotation.name)
		quotation.run_method("onload")
		self.assertEqual(quotation.items[0].actual_qty, 110)
		self.assertEqual(quotation.items[0].available_qty, 55)
		quotation.save()

		quotation.set_is_lost(1)
		make_stock_entry(item_code=example.item_code, target=WAREHOUSE, qty=10, basic_rate=100)
		quotation = frappe.get_doc("Quotation", quotation.name)
		quotation.run_method("onload")
		self.assertEqual(quotation.items[0].actual_qty, 110)
		self.assertEqual(quotation.items[0].available_qty, 55)

	def test_update_child_items(self):
		quotation = make_quotation(qty=5, rate=100)
		first_row = quotation.items[0]

		data = json.dumps([
			{"item_code": first_row.item_code, "qty": 7, "rate": 150, "docname": first_row.name},
			{"item_code": "_Test Item 2", "qty": 2, "rate": 200},
		])
		update_child_items("Quotation", quotation.name, data)

		quotation.reload()
		self.assertEqual(len(quotation.items), 2)
		self.assertEqual(quotation.items[0].qty, 7)
		self.assertEqual(quotation.items[0].amount, 1050)
		self.assertEqual(quotation.items[1].item_code, "_Test Item 2")
		self.assertEqual(quotation.items[1].amount, 400)
		self.assertEqual(quotation.total, 1450)
		self.assertEqual(quotation.status, "Open")

		data = json.dumps([{"item_code": first_row.item_code, "qty": 7, "rate": 150, "docname": first_row.name}])
		update_child_items("Quotation", quotation.name, data)

		quotation.reload()
		self.assertEqual(len(quotation.items), 1)
		self.assertEqual(quotation.total, 1050)

	def test_update_child_items_updates_project(self):
		from erpnext.projects.doctype.project.test_project import create_project

		project = create_project()
		quotation = make_quotation(qty=5, rate=100, do_not_save=1)
		quotation.project = project.name
		quotation.insert()
		quotation.submit()
		self.assertEqual(project.db_get("pending_quotation_amount"), 500)

		row = quotation.items[0]
		data = json.dumps([{"item_code": row.item_code, "qty": 7, "rate": 150, "docname": row.name}])
		update_child_items("Quotation", quotation.name, data)
		self.assertEqual(project.db_get("pending_quotation_amount"), 1050)

	def test_update_child_items_after_ordered(self):
		quotation = make_quotation(qty=5, rate=100)
		first_row = quotation.items[0]

		data = json.dumps([
			{"item_code": first_row.item_code, "qty": 5, "rate": 100, "docname": first_row.name},
			{"item_code": "_Test Item 2", "qty": 2, "rate": 200},
		])
		update_child_items("Quotation", quotation.name, data)
		quotation.reload()

		so = make_sales_order_from_quotation(quotation.name, submit=False)
		so.items = [d for d in so.items if d.quotation_item == first_row.name]
		so.insert()
		so.submit()
		quotation.reload()
		second_row = quotation.items[1]
		self.assertEqual(quotation.items[0].ordered_qty, 5)

		data = json.dumps([
			{"item_code": first_row.item_code, "qty": 4, "rate": 100, "docname": first_row.name},
			{"item_code": second_row.item_code, "qty": 2, "rate": 200, "docname": second_row.name},
		])
		self.assertRaises(frappe.ValidationError, update_child_items, "Quotation", quotation.name, data)

		data = json.dumps([{"item_code": second_row.item_code, "qty": 2, "rate": 200, "docname": second_row.name}])
		self.assertRaises(frappe.ValidationError, update_child_items, "Quotation", quotation.name, data)

		data = json.dumps([{"item_code": first_row.item_code, "qty": 5, "rate": 100, "docname": first_row.name}])
		update_child_items("Quotation", quotation.name, data)
		quotation.reload()
		self.assertEqual(len(quotation.items), 1)


test_records = frappe.get_test_records("Quotation")


class TestQuotationStatusAndReminders(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("before_test_quotation")
		self.addCleanup(frappe.db.rollback, save_point="before_test_quotation")

	def test_dates(self):
		qtn = make_quotation(do_not_save=1)
		qtn.lead_time_days = -1
		self.assertRaises(frappe.ValidationError, qtn.insert)

		# Lead time sets the delivery date, or comes from it
		qtn.lead_time_days = 5
		qtn.insert()
		self.assertEqual(getdate(qtn.delivery_date), getdate(add_days(qtn.transaction_date, 5)))
		qtn.lead_time_days = 0
		qtn.delivery_date = add_days(qtn.transaction_date, 7)
		qtn.save()
		self.assertEqual(qtn.lead_time_days, 7)

		qtn.lead_time_days = 0
		qtn.delivery_date = add_days(qtn.transaction_date, -1)
		self.assertRaises(frappe.ValidationError, qtn.save)

	def test_approval_date(self):
		qtn = make_quotation(transaction_date=add_days(nowdate(), -5))
		self.assertIsNone(qtn.approval_date)

		from erpnext.selling.doctype.quotation.quotation import set_as_approved
		set_as_approved(qtn.name)
		qtn.reload()
		self.assertEqual((qtn.status, qtn.approval_date), ("Approved", getdate()))

		for approval_date, message in [(add_days(nowdate(), -6), "after Quotation Date"), (add_days(nowdate(), 1), "in the future")]:
			# A failed save keeps its new modified timestamp
			qtn.reload()
			qtn.approval_date = approval_date
			with self.assertRaises(frappe.ValidationError) as error:
				qtn.save()
			self.assertIn(message, str(error.exception))

		qtn.reload()
		qtn.approval_date = add_days(nowdate(), -2)
		qtn.save()

	def test_previous_orders(self):
		from erpnext.selling.doctype.quotation.quotation import get_previous_order_details
		from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

		first = make_quotation(qty=1, rate=100)
		so = make_sales_order_from_quotation(first.name)
		self.assertEqual(get_previous_order_details(so.name), {"previous_grand_total": so.rounded_total or so.grand_total, "previous_quotation": first.name})
		self.assertEqual(get_previous_order_details(None), {"previous_grand_total": 0, "previous_quotation": ""})
		self.assertRaises(frappe.ValidationError, get_previous_order_details, "_Test Missing Order")

		qtn = make_quotation(do_not_save=1)
		qtn.append("previous_orders", {"previous_sales_order": so.name})
		qtn.insert()
		self.assertEqual(qtn.previous_orders[0].previous_quotation, first.name)

		draft = make_sales_order(do_not_submit=True)
		other_currency = make_sales_order(currency="USD", conversion_rate=50, selling_price_list="_Test Price List Rest of the World")
		closed = make_sales_order()
		closed.db_set("status", "Closed")

		from erpnext.projects.doctype.project.test_project import create_project
		other_project = create_project().name

		for previous_orders, project, message in [
			([so.name, so.name], None, "entered twice"),
			([draft.name], None, "is not submitted"),
			([other_currency.name], None, "currency USD does not match"),
			([closed.name], None, "is Closed"),
			([so.name], other_project, "does not belong to Project"),
		]:
			qtn = make_quotation(do_not_save=1)
			qtn.project = project
			for sales_order in previous_orders:
				qtn.append("previous_orders", {"previous_sales_order": sales_order})
			with self.assertRaises(frappe.ValidationError) as error:
				qtn.insert()
			self.assertIn(message, str(error.exception))

	def test_lost(self):
		if not frappe.db.exists("Opportunity Lost Reason", "_Test Lost Reason"):
			frappe.get_doc({"doctype": "Opportunity Lost Reason", "lost_reason": "_Test Lost Reason"}).insert()

		qtn = make_quotation()
		qtn.set_is_lost(1, [{"lost_reason": "_Test Lost Reason"}], "Too expensive", lost_date=add_days(nowdate(), -1))
		qtn.reload()
		self.assertEqual((qtn.status, qtn.order_lost_reason, qtn.lost_date), ("Lost", "Too expensive", getdate(add_days(nowdate(), -1))))
		self.assertEqual([d.lost_reason for d in qtn.lost_reasons], ["_Test Lost Reason"])

		qtn.set_is_lost(0)
		qtn.reload()
		self.assertEqual((qtn.status, qtn.order_lost_reason, qtn.lost_date, qtn.lost_reasons), ("Open", None, None, []))

		# An ordered quotation can't be lost
		make_sales_order_from_quotation(qtn.name)
		qtn.reload()
		self.assertEqual(qtn.status, "Ordered")
		self.assertRaises(frappe.ValidationError, qtn.set_is_lost, 1)

	def test_lost_without_reasons(self):
		from crm.crm.doctype.opportunity.test_opportunity import make_opportunity

		from erpnext.overrides.opportunity.opportunity_hooks import make_quotation as make_quotation_from_opportunity

		opportunity = make_opportunity(
			company="_Test Company",
			opportunity_from="Customer",
			party_name="_Test Customer",
			items=[{"item_code": "_Test Item", "qty": 1}],
		)
		qtn = make_quotation_from_opportunity(opportunity.name)
		qtn.insert()
		qtn.submit()

		# The opportunity is marked lost with the quotation
		qtn.set_is_lost(1)
		self.assertEqual(frappe.db.get_value("Quotation", qtn.name, "status"), "Lost")
		self.assertEqual(frappe.db.get_value("Opportunity", opportunity.name, "status"), "Lost")

	def test_make_sales_invoice(self):
		from erpnext.selling.doctype.quotation.quotation import make_sales_invoice

		qtn = make_quotation(qty=4, rate=100)
		si = make_sales_invoice(qtn.name)
		self.assertEqual((si.customer, si.items[0].quotation, si.items[0].quotation_item), ("_Test Customer", qtn.name, qtn.items[0].name))
		si.items[0].qty = 3
		si.insert()
		si.submit()

		qtn.reload()
		self.assertEqual((qtn.status, qtn.items[0].ordered_qty), ("Ordered", 3))
		self.assertEqual(qtn.approval_date, getdate())

	def test_lead_quotation(self):
		from crm.crm.doctype.lead.test_lead import make_lead

		lead = make_lead(company_name="_Test Quotation Lead Company")
		qtn = make_quotation(do_not_save=1)
		qtn.quotation_to = "Lead"
		qtn.party_name = lead.name
		qtn.insert()
		self.assertEqual(qtn.customer_name, "_Test Quotation Lead Company")
		qtn.submit()
		# A quotation counts as an opportunity for the lead
		self.assertEqual(frappe.db.get_value("Lead", lead.name, "status"), "Opportunity")

		# Ordering needs a customer for the lead
		self.assertRaises(frappe.ValidationError, make_sales_order_from_quotation, qtn.name)
		frappe.db.set_value("Lead", lead.name, "customer", "_Test Customer 1")
		qtn.run_method("onload")
		self.assertEqual(qtn.get_onload().customer, "_Test Customer 1")
		self.assertEqual(make_sales_order_from_quotation(qtn.name, submit=False).customer, "_Test Customer 1")

		# Cancelling makes a lead without a customer Interested again
		frappe.db.set_value("Lead", lead.name, "customer", None)
		qtn.reload()
		qtn.cancel()
		self.assertEqual(frappe.db.get_value("Lead", lead.name, "status"), "Interested")

	def test_expiry(self):
		from erpnext.selling.doctype.quotation.quotation import make_sales_order, set_expired_status

		qtn = make_quotation(transaction_date=add_days(nowdate(), -10), do_not_save=1)
		qtn.valid_till = add_days(nowdate(), -1)
		qtn.insert()
		qtn.submit()
		self.assertEqual(qtn.status, "Expired")
		self.assertRaises(frappe.ValidationError, make_sales_order, qtn.name)

		open_qtn = make_quotation(do_not_save=1)
		open_qtn.valid_till = add_days(nowdate(), 1)
		open_qtn.insert()
		open_qtn.submit()
		frappe.db.set_value("Quotation", open_qtn.name, "valid_till", add_days(nowdate(), -1))
		set_expired_status()
		self.assertEqual(frappe.db.get_value("Quotation", open_qtn.name, "status"), "Expired")

		# Repeated quotations have no validity
		open_qtn.on_recurring(qtn, None)
		self.assertIsNone(open_qtn.valid_till)

	@change_settings("Selling Settings", {"quotation_reminder_days_after": 3, "quotation_reminder_time": "00:00:00"})
	def test_reminders(self):
		from erpnext.selling.doctype.quotation import quotation as quotation_module
		from erpnext.selling.doctype.quotation.quotation import (
			get_quotation_reminders_scheduled_time,
			get_quotations_for_reminder_notification,
			get_reminder_date_from_submission_date,
			get_submission_date_from_reminder_date,
			send_quotation_reminder_notifications,
		)

		qtn = make_quotation()
		frappe.db.set_value("Quotation", qtn.name, "submission_date", add_days(nowdate(), -3))
		qtn.reload()

		self.assertEqual(get_reminder_date_from_submission_date("2030-01-01"), getdate("2030-01-04"))
		self.assertEqual(get_submission_date_from_reminder_date("2030-01-04"), getdate("2030-01-01"))
		self.assertEqual(str(get_quotation_reminders_scheduled_time("2030-01-04")), "2030-01-04 00:00:00")
		self.assertEqual(get_quotations_for_reminder_notification(nowdate(), quotations=qtn.name), [qtn.name])

		self.assertTrue(qtn.validate_notification("Quotation Reminder"))
		self.assertTrue(qtn.validate_notification("Other"))
		self.assertIsNone(qtn.get_reminder_schedule())

		with patch.object(quotation_module, "automated_reminder_enabled", return_value=True):
			self.assertEqual(str(qtn.get_reminder_schedule()), f"{nowdate()} 00:00:00")
			qtn.run_method("onload")
			self.assertEqual(qtn.get_onload().can_notify, {"Quotation Delivery": True, "Quotation Reminder": True})

			with patch.object(quotation_module.Quotation, "send_quotation_reminder_notification") as send, patch.object(frappe.db, "commit"):
				send_quotation_reminder_notifications()
				send.assert_called_once()

				# Once a day
				send_quotation_reminder_notifications()
				send.assert_called_once()

		# Without a reminder notification, nothing is sent
		with patch.object(quotation_module.Quotation, "send_quotation_reminder_notification") as send:
			send_quotation_reminder_notifications()
		send.assert_not_called()

		# Only open quotations
		qtn.set_is_lost(1)
		qtn.reload()
		self.assertFalse(qtn.validate_notification("Quotation Reminder"))
		self.assertRaises(frappe.ValidationError, qtn.validate_notification, "Quotation Delivery", throw=True)
		self.assertEqual(get_quotations_for_reminder_notification(nowdate()), [])

		draft = make_quotation(do_not_submit=1)
		self.assertRaises(frappe.ValidationError, draft.validate_notification, "Quotation Reminder", throw=True)

	@change_settings("Selling Settings", {"quotation_reminder_days_after": 0})
	def test_reminders_off(self):
		from erpnext.selling.doctype.quotation.quotation import (
			get_quotations_for_reminder_notification,
			get_reminder_date_from_submission_date,
		)

		self.assertIsNone(get_reminder_date_from_submission_date(nowdate()))
		self.assertEqual(get_quotations_for_reminder_notification(nowdate()), [])

	def test_print_other_charges(self):
		qtn = make_quotation(do_not_save=1)
		qtn.append("taxes", {"charge_type": "Actual", "account_head": "_Test Account Shipping Charges - _TC", "description": "Shipping", "tax_amount": 10})
		qtn.insert()
		self.assertEqual(qtn.print_other_charges(qtn.name), [["Shipping", qtn.taxes[0].total]])


def make_sales_order_from_quotation(quotation, submit=True):
	from erpnext.selling.doctype.quotation.quotation import make_sales_order

	so = make_sales_order(quotation)
	so.delivery_date = add_days(nowdate(), 10)
	for d in so.items:
		d.delivery_date = so.delivery_date
	if submit:
		so.insert()
		so.submit()
	return so


def get_quotation_dict(party_name=None, item_code=None):
	if not party_name:
		party_name = "_Test Customer"
	if not item_code:
		item_code = "_Test Item"

	return {
		"doctype": "Quotation",
		"party_name": party_name,
		"items": [
			{
				"item_code": item_code,
				"qty": 1,
				"rate": 100,
			},
		],
	}


def make_quotation(**args):
	qo = frappe.new_doc("Quotation")
	args = frappe._dict(args)
	if args.transaction_date:
		qo.transaction_date = args.transaction_date

	qo.company = args.company or "_Test Company"
	qo.party_name = args.party_name or "_Test Customer"
	qo.currency = args.currency or "INR"
	if args.selling_price_list:
		qo.selling_price_list = args.selling_price_list

	if "warehouse" not in args:
		args.warehouse = "_Test Warehouse - _TC"

	if args.item_list:
		for item in args.item_list:
			qo.append("items", item)

	else:
		qo.append("items", {
			"item_code": args.item or args.item_code or "_Test Item",
			"warehouse": args.warehouse,
			"qty": args.qty or 10,
			"uom": args.uom or None,
			"rate": args.rate or 100,
		})

	qo.delivery_date = add_days(qo.transaction_date, 10)

	if not args.do_not_save:
		qo.insert()
		if not args.do_not_submit:
			qo.submit()

	return qo
