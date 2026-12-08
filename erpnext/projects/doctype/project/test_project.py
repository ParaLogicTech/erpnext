# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, flt, getdate, nowdate

from erpnext.projects.doctype.project.project import get_project_details_for_form, set_project_ready_to_close
from erpnext.projects.doctype.project.project_mappers import (
	get_billable_customers,
	make_delivery_note,
	make_material_request,
	make_payment_entry,
	make_proforma_invoice,
	make_quotation,
	make_sales_invoice,
	make_sales_order,
	make_stock_entry,
)
from erpnext.projects.doctype.task.test_task import create_task, make_service_template
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order as make_test_sales_order
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry as make_test_stock_entry
from erpnext.tests.utils import assert_raises_and_rollback, get_user_without_roles

test_records = frappe.get_test_records("Project")
test_ignore = ["Sales Order"]

COMPANY = "_Test Company"
CUSTOMER = "_Test Customer"
INSURANCE_COMPANY = "_Test Customer 1"
CLAIM_CUSTOMER = "_Test Customer 2"
WAREHOUSE = "_Test Warehouse - _TC"

STOCK_ITEM = "_Test Project Stock Item"
SERVICE_ITEM = "_Test Project Service Item"
EXCESS_ITEM = "_Test Project Insurance Excess"


class TestProject(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_item(STOCK_ITEM, {"is_stock_item": 1})
		make_item(SERVICE_ITEM, {"is_stock_item": 0})
		make_item(EXCESS_ITEM, {"is_stock_item": 0})

	def setUp(self):
		make_test_stock_entry(item_code=STOCK_ITEM, target=WAREHOUSE, qty=50, basic_rate=60)

	def test_new_project(self):
		project = create_project()

		self.assertEqual(project.title, project.project_name)
		self.assertEqual(project.customer_name, frappe.get_cached_value("Customer", CUSTOMER, "customer_name"))
		self.assertEqual(project.tasks_status, "No Tasks")
		self.assertEqual(project.billing_status, "Not Applicable")
		self.assertEqual(project.delivery_status, "Not Applicable")
		self.assertEqual(project.procurement_status, "Not Applicable")
		self.assertEqual(project.total_billable_amount, 0)

		project.project_name = project.project_name + " Renamed"
		project.save()
		self.assertEqual(project.title, project.project_name)

	def test_save_again_after_insert_when_named_by_project_name(self):
		previous_naming_by = frappe.defaults.get_global_default("project_naming_by")
		frappe.defaults.set_global_default("project_naming_by", "Project Name")
		self.addCleanup(frappe.defaults.set_global_default, "project_naming_by", previous_naming_by)

		project = create_project()
		self.assertEqual(project.name, project.project_name)
		project.save()

	def test_tasks_status_and_percent_complete(self):
		project = create_project(percent_complete_method="Task Completion")

		task1 = create_task(f"{project.name} Task 1", project=project.name)
		task2 = create_task(f"{project.name} Task 2", project=project.name)

		project.reload()
		project.save()
		self.assertEqual(project.tasks_status, "To Assign")
		self.assertEqual(project.percent_complete, 0)

		task1.status = "Working"
		task1.save()
		project.reload()
		project.save()
		self.assertEqual(project.tasks_status, "In Progress")

		task1.status = "Completed"
		task1.save()
		project.reload()
		project.save()
		self.assertEqual(project.percent_complete, 50)

		# Can't be ready to close while a task is incomplete
		self.assertRaises(frappe.ValidationError, set_project_ready_to_close, project.name)

		task2.status = "Completed"
		task2.save()
		project.reload()
		project.save()
		self.assertEqual(project.tasks_status, "Completed")
		self.assertEqual(project.percent_complete, 100)

		set_project_ready_to_close(project.name)
		project.reload()
		self.assertEqual(project.ready_to_close, 1)
		self.assertTrue(project.ready_to_close_dt)

	def test_sales_order_billing_and_delivery(self):
		project = create_project()

		so = make_project_sales_order(project, [
			{"item_code": STOCK_ITEM, "qty": 2, "rate": 100},
			{"item_code": SERVICE_ITEM, "qty": 1, "rate": 500},
		])

		project.reload()
		self.assertEqual(project.billing_status, "Not Billed")
		self.assertEqual(project.delivery_status, "Not Delivered")
		self.assertEqual(project.to_bill, 1)
		self.assertEqual(project.to_deliver, 1)
		self.assertEqual(project.total_billable_amount, so.grand_total)
		self.assertEqual(project.first_sales_order_date, getdate(so.transaction_date))
		self.assertEqual(project.total_sales_amount, 700)

		# Customer can't change once there are sales transactions
		project.customer = "_Test Customer 2"
		self.assertRaises(frappe.ValidationError, project.save)
		project.reload()

		# Invoicing undelivered stock items isn't allowed, and the message lists the Sales Orders
		with self.assertRaises(frappe.ValidationError) as cm:
			make_sales_invoice(project.name)
		self.assertIn(so.name, str(cm.exception))

		dn = make_delivery_note(project.name)
		self.assertEqual(dn.project, project.name)
		self.assertEqual(dn.customer, CUSTOMER)
		self.assertEqual([(d.item_code, d.qty) for d in dn.items], [(STOCK_ITEM, 2)])
		dn.insert()
		dn.submit()

		project.reload()
		self.assertEqual(project.delivery_status, "Fully Delivered")
		self.assertEqual(project.to_deliver, 0)
		self.assertEqual(project.billing_status, "Not Billed")
		self.assertEqual(project.material_cost_of_sales, 120)

		si = make_sales_invoice(project.name)
		self.assertEqual(si.project, project.name)
		self.assertEqual(si.bill_to, CUSTOMER)
		self.assertEqual(sorted((d.item_code, d.qty) for d in si.items), [(SERVICE_ITEM, 1), (STOCK_ITEM, 2)])
		self.assertTrue(all(d.delivery_note for d in si.items if d.item_code == STOCK_ITEM))
		si.insert()
		si.submit()

		project.reload()
		self.assertEqual(project.billing_status, "Fully Billed")
		self.assertEqual(project.to_bill, 0)
		self.assertEqual(project.total_billed_amount, si.base_grand_total)
		self.assertEqual(project.final_invoice_date, getdate(si.posting_date))

		si.cancel()
		project.reload()
		self.assertEqual(project.billing_status, "Not Billed")
		self.assertEqual(project.total_billed_amount, 0)

	@change_settings("Projects Settings", {"validate_ready_to_close": 1})
	def test_billing_requires_ready_to_close(self):
		project = create_project()
		make_project_sales_order(project, [{"item_code": SERVICE_ITEM, "qty": 1, "rate": 500}])

		self.assertRaises(frappe.ValidationError, make_sales_invoice, project.name)

		set_project_ready_to_close(project.name)
		si = make_sales_invoice(project.name)
		si.insert()
		si.submit()

		project.reload()
		self.assertEqual(project.billing_status, "Fully Billed")

	def test_make_sales_order_from_project(self):
		project = create_project(bill_to="_Test Customer 2", expected_delivery_date=add_days(nowdate(), 5))

		so = make_sales_order(project.name)
		self.assertEqual(so.project, project.name)
		self.assertEqual(so.company, COMPANY)
		self.assertEqual(so.customer, CUSTOMER)
		self.assertEqual(so.bill_to, "_Test Customer 2")
		self.assertEqual(getdate(so.delivery_date), getdate(project.expected_delivery_date))

		self.assertEqual(
			[d["customer"] for d in get_billable_customers(project.name)],
			[],
		)

		so.append("items", {
			"item_code": SERVICE_ITEM, "qty": 1, "rate": 100, "delivery_date": so.delivery_date, "warehouse": WAREHOUSE,
		})
		so.insert()
		so.submit()

		self.assertEqual(
			[d["customer"] for d in get_billable_customers(project.name)],
			["_Test Customer 2"],
		)

	def test_ready_to_close_with_pending_material_request(self):
		project = create_project()

		mr = frappe.get_doc({
			"doctype": "Material Request",
			"material_request_type": "Material Issue",
			"company": COMPANY,
			"project": project.name,
			"schedule_date": nowdate(),
			"items": [{
				"item_code": STOCK_ITEM, "qty": 3, "warehouse": WAREHOUSE, "schedule_date": nowdate(),
				"uom": "Nos",
			}],
		}).insert()
		mr.submit()

		project.reload()
		project.save()
		self.assertEqual(project.delivery_status, "Not Delivered")
		self.assertRaises(frappe.ValidationError, set_project_ready_to_close, project.name)

		# Issue the materials against the project
		ste = make_stock_entry(project.name, "Material Issue")
		self.assertEqual(ste.project, project.name)
		self.assertEqual([(d.item_code, d.qty, d.material_request) for d in ste.items], [(STOCK_ITEM, 3, mr.name)])
		ste.insert()
		ste.submit()

		project.reload()
		project.save()
		self.assertEqual(project.delivery_status, "Fully Delivered")
		self.assertEqual(project.total_consumed_material_cost, 180)
		self.assertEqual(project.total_cost, 180)
		self.assertEqual(project.gross_margin, -180)

		set_project_ready_to_close(project.name)

		# Returning unused consumables
		receipt = make_stock_entry(project.name, "Material Receipt")
		self.assertEqual([(d.item_code, d.qty) for d in receipt.items], [(STOCK_ITEM, 0)])

		self.assertRaises(frappe.ValidationError, make_stock_entry, project.name, "Material Transfer")

	def test_advance_payment(self):
		project = create_project()

		pe = make_payment_entry(project.name, bank_amount=1000)
		self.assertEqual(pe.project, project.name)
		self.assertEqual(pe.party, CUSTOMER)
		self.assertEqual(pe.payment_type, "Receive")
		self.assertEqual(pe.paid_amount, 1000)
		pe.reference_no = "1"
		pe.reference_date = nowdate()
		pe.insert()
		pe.submit()

		project.reload()
		project.save()
		self.assertEqual(project.advance_received_amount, 1000)

		# Customer can't change once an advance is received
		project.customer = "_Test Customer 2"
		self.assertRaises(frappe.ValidationError, project.save)
		project.reload()

		# Advance from another customer
		other_pe = make_payment_entry(project.name, customer="_Test Customer 2", bank_amount=100)
		other_pe.reference_no = "2"
		other_pe.reference_date = nowdate()
		other_pe.insert()
		assert_raises_and_rollback(self, frappe.ValidationError, other_pe.submit)

	def test_insurance_depreciation_validations(self):
		def make_insurance_project(**args):
			return create_project(do_not_save=True, insurance_company=INSURANCE_COMPANY, **args)

		project = make_insurance_project(default_depreciation_percentage=101)
		self.assertRaises(frappe.ValidationError, project.insert)

		project = make_insurance_project(default_underinsurance_percentage=101)
		self.assertRaises(frappe.ValidationError, project.insert)

		project = make_insurance_project(non_standard_depreciation=[
			{"depreciation_item_code": STOCK_ITEM, "depreciation_percentage": 150},
		])
		self.assertRaises(frappe.ValidationError, project.insert)

		project = make_insurance_project(non_standard_depreciation=[
			{"depreciation_item_code": STOCK_ITEM, "depreciation_percentage": 50},
			{"depreciation_item_code": STOCK_ITEM, "depreciation_percentage": 60},
		])
		self.assertRaises(frappe.ValidationError, project.insert)

		project = make_insurance_project(non_standard_underinsurance=[
			{"underinsurance_item_code": STOCK_ITEM, "underinsurance_percentage": 5},
			{"underinsurance_item_code": STOCK_ITEM, "underinsurance_percentage": 6},
		])
		self.assertRaises(frappe.ValidationError, project.insert)

		project = make_insurance_project(
			default_depreciation_percentage=10,
			insurance_excess_amount=100,
			non_standard_underinsurance=[{"underinsurance_item_code": STOCK_ITEM, "underinsurance_percentage": 5}],
		)
		project.insert()
		project.reload()

		# Without an insurance company, depreciation and excess are cleared
		project.insurance_company = None
		project.save()
		self.assertEqual(project.default_depreciation_percentage, 0)
		self.assertEqual(project.insurance_excess_amount, 0)
		self.assertEqual(project.non_standard_underinsurance, [])

	def test_insurance_depreciation_billing(self):
		project = create_project(
			insurance_company=INSURANCE_COMPANY,
			bill_to=INSURANCE_COMPANY,
			default_depreciation_percentage=20,
			non_standard_depreciation=[{"depreciation_item_code": SERVICE_ITEM, "depreciation_percentage": 50}],
		)

		make_project_sales_order(project, [
			{"item_code": STOCK_ITEM, "qty": 1, "rate": 100},
			{"item_code": SERVICE_ITEM, "qty": 1, "rate": 500},
		], bill_to=INSURANCE_COMPANY)
		delivery = make_delivery_note(project.name)
		delivery.insert()
		delivery.submit()

		self.assertEqual(
			[d["customer"] for d in get_billable_customers(project.name)],
			[CUSTOMER, INSURANCE_COMPANY],
		)

		# Insurance company pays after depreciation
		insurance_invoice = make_sales_invoice(project.name, bill_to=INSURANCE_COMPANY)
		self.assertEqual(insurance_invoice.depreciation_type, "After Depreciation Amount")
		self.assertEqual(get_item_depreciation(insurance_invoice), {STOCK_ITEM: 20, SERVICE_ITEM: 50})

		# The customer pays the depreciation
		customer_invoice = make_sales_invoice(project.name, bill_to=CUSTOMER, bill_to_filter=CUSTOMER)
		self.assertEqual(customer_invoice.bill_to, CUSTOMER)
		self.assertEqual(customer_invoice.depreciation_type, "Depreciation Amount Only")
		self.assertEqual(get_item_depreciation(customer_invoice), {STOCK_ITEM: 20, SERVICE_ITEM: 50})
		self.assertLess(customer_invoice.grand_total, insurance_invoice.grand_total)

	def test_billing_through_proforma_invoice(self):
		project = create_project()
		make_project_sales_order(project, [
			{"item_code": STOCK_ITEM, "qty": 2, "rate": 100},
			{"item_code": SERVICE_ITEM, "qty": 1, "rate": 500},
		])
		delivery = make_delivery_note(project.name)
		delivery.insert()
		delivery.submit()

		# Delivered stock items come from the Delivery Note, services from the Sales Order
		proforma = make_proforma_invoice(project.name)
		self.assertEqual(sorted((d.item_code, d.qty, bool(d.delivery_note)) for d in proforma.items),
			[(SERVICE_ITEM, 1, False), (STOCK_ITEM, 2, True)])
		proforma.insert()
		proforma.submit()

		# A later order is billed with the proforma, and what the proforma has isn't billed twice
		make_project_sales_order(project, [{"item_code": SERVICE_ITEM, "qty": 1, "rate": 200}])
		self.assertEqual([(d.item_code, d.rate) for d in make_proforma_invoice(project.name).items], [(SERVICE_ITEM, 200)])

		invoice = make_sales_invoice(project.name)
		self.assertEqual(sorted((d.item_code, d.rate, d.proforma_invoice) for d in invoice.items), [
			(SERVICE_ITEM, 200, None),
			(SERVICE_ITEM, 500, proforma.name),
			(STOCK_ITEM, 100, proforma.name),
		])
		self.assertEqual(invoice.total, 900)
		invoice.insert()
		invoice.submit()

		proforma.reload()
		project.reload()
		self.assertEqual(proforma.billing_status, "Billed")
		self.assertEqual(project.billing_status, "Fully Billed")

	def test_insurance_excess_billing(self):
		self.enterContext(change_settings("Projects Settings", {"insurance_excess_item": EXCESS_ITEM}))
		project = create_project(
			insurance_company=INSURANCE_COMPANY,
			bill_to=INSURANCE_COMPANY,
			insurance_excess_amount=100,
			additional_insurance_excess_amount=50,
		)
		make_project_sales_order(project, [{"item_code": SERVICE_ITEM, "qty": 1, "rate": 500}], bill_to=INSURANCE_COMPANY)

		def make_invoice(bill_to, currency="INR", price_list="_Test Price List"):
			target = frappe.new_doc("Sales Invoice")
			target.currency = currency
			target.selling_price_list = price_list
			return make_sales_invoice(project.name, target_doc=target, bill_to=bill_to, bill_to_filter=bill_to)

		# The insurance company's invoice takes the excess off
		insurance_invoice = make_invoice(INSURANCE_COMPANY)
		self.assertEqual(get_excess_rates(insurance_invoice), [-100, -50])
		self.assertEqual(insurance_invoice.total, 350)
		insurance_invoice.insert()
		insurance_invoice.submit()

		# Until the customer pays the excess, the project isn't fully billed
		project.reload()
		self.assertEqual(project.billing_status, "Partly Billed")

		# The excess is in company currency, so an invoice in another currency gets it converted
		usd_invoice = make_invoice(CUSTOMER, currency="USD", price_list="_Test Price List Rest of the World")
		self.assertEqual(usd_invoice.currency, "USD")
		self.assertAlmostEqual(get_excess_rates(usd_invoice)[0] * usd_invoice.conversion_rate, 100,
			delta=usd_invoice.conversion_rate / 100)

		# The customer is billed the excess, here only the first part
		customer_invoice = make_invoice(CUSTOMER)
		self.assertEqual(get_excess_rates(customer_invoice), [100, 50])
		customer_invoice.items = customer_invoice.items[:1]
		customer_invoice.insert()
		customer_invoice.submit()

		# The next invoice bills the balance, and no more than the total excess
		customer_invoice = make_invoice(CUSTOMER)
		self.assertEqual(get_excess_rates(customer_invoice), [50])
		customer_invoice.items[0].rate = 60
		customer_invoice.insert()
		assert_raises_and_rollback(self, frappe.ValidationError, customer_invoice.submit)

		customer_invoice.reload()
		customer_invoice.items[0].rate = 50
		customer_invoice.save()
		customer_invoice.submit()

		project.reload()
		self.assertEqual(project.billing_status, "Fully Billed")

		# Nothing is left to take off a later insurance invoice
		self.assertEqual(get_excess_rates(make_invoice(INSURANCE_COMPANY)), [])

	def test_service_template_documents(self):
		template = make_service_template(
			sales_items=[{"applicable_item_code": SERVICE_ITEM, "applicable_qty": 1}],
			consumable_items=[{"applicable_item_code": STOCK_ITEM, "applicable_qty": 2}],
		)
		claim_template = make_service_template(claim_customer=CLAIM_CUSTOMER,
			sales_items=[{"applicable_item_code": SERVICE_ITEM, "applicable_qty": 3}])
		project = create_project(expected_delivery_date=add_days(nowdate(), 5), service_templates=[
			{"service_template": template.name},
			{"service_template": claim_template.name},
		])
		template_row, claim_row = project.service_templates

		# Quotations get the templates' items, and a claim template's only when billed to its claim customer
		quotation = make_quotation(project.name)
		self.assertEqual([(d.item_code, d.qty, d.service_template_detail) for d in quotation.items],
			[(SERVICE_ITEM, 1, template_row.name)])
		claim_quotation = make_quotation(project.name, bill_to=CLAIM_CUSTOMER)
		self.assertEqual([(d.item_code, d.qty, d.service_template_detail) for d in claim_quotation.items],
			[(SERVICE_ITEM, 3, claim_row.name)])

		# A template already quoted isn't quoted again
		quotation.items[0].update({"rate": 100, "warehouse": WAREHOUSE})
		quotation.insert()
		quotation.submit()
		self.assertEqual(make_quotation(project.name).items, [])

		# Material Requests get the consumables, once
		material_request = make_material_request(project.name)
		self.assertEqual(material_request.material_request_type, "Material Issue")
		self.assertEqual([(d.item_code, d.qty, d.service_template_detail) for d in material_request.items],
			[(STOCK_ITEM, 2, template_row.name)])
		for d in material_request.items:
			d.warehouse = WAREHOUSE
		material_request.insert()
		material_request.submit()

		project.reload()
		self.assertEqual([d.has_material_request for d in project.service_templates], [1, 0])
		self.assertEqual(make_material_request(project.name).items, [])

	def test_project_type_mandatory_fields(self):
		project_type = make_project_type("_Test Project Type Bill To", bill_to_mandatory=1)
		project = create_project(project_type=project_type, do_not_save=True)
		self.assertRaises(frappe.ValidationError, project.insert)

		project.bill_to = "_Test Customer 2"
		project.insert()

	def test_warranty_claim_denied_reason(self):
		project = create_project()
		project.warranty_claim_denied = 1
		self.assertRaises(frappe.ValidationError, project.save)

		project.reload()
		project.warranty_claim_denied = 1
		project.warranty_claim_denied_reason = "Not covered"
		project.save()

	def test_project_details_for_forms(self):
		project = create_project()

		frappe.set_user(get_user_without_roles())
		self.assertRaises(frappe.PermissionError, get_project_details_for_form, project.name, "Sales Invoice")
		frappe.set_user("Administrator")

		self.assertRaises(frappe.ValidationError, get_project_details_for_form, project.name, "Item")

		# Users who make invoices get the details their form needs, even for a Project they can't open
		frappe.set_user(get_invoice_user())
		self.assertFalse(frappe.has_permission("Project", "read"))
		self.assertEqual(get_project_details_for_form(project.name, "Sales Invoice").customer, CUSTOMER)
		frappe.set_user("Administrator")


def get_invoice_user():
	email = "test_invoice_user@example.com"
	if not frappe.db.exists("User", email):
		frappe.get_doc({
			"doctype": "User",
			"email": email,
			"first_name": "Test Invoice User",
			"send_welcome_email": 0,
		}).insert(ignore_permissions=True)

	frappe.get_doc("User", email).add_roles("Invoice User")
	return email


def make_project(project_details):
	args = frappe._dict(project_details)

	if frappe.db.exists("Project", args.project_name):
		return frappe.get_doc("Project", args.project_name)

	project = frappe.get_doc({
		"doctype": "Project",
		"project_name": args.project_name,
		"status": "Open",
		"expected_start_date": args.start_date,
		"project_date": args.start_date,
	})
	project.insert()

	return project


def create_project(**args):
	args = frappe._dict(args)
	do_not_save = args.pop("do_not_save", False)

	project = frappe.new_doc("Project")
	project.update({
		"project_name": f"_Test Project {frappe.generate_hash(length=8)}",
		"status": "Open",
		"company": COMPANY,
		"customer": CUSTOMER,
		"expected_start_date": nowdate(),
	})
	project.update(args)

	if not do_not_save:
		project.insert()

	return project


def make_project_sales_order(project, items, bill_to=None):
	so = make_test_sales_order(item_list=items, do_not_save=True)
	so.project = project.name
	so.bill_to = bill_to
	for d in so.items:
		d.warehouse = WAREHOUSE
		d.delivery_date = so.delivery_date

	so.insert()
	so.submit()
	return so


def make_project_type(name, **args):
	if frappe.db.exists("Project Type", name):
		return name

	doc = frappe.new_doc("Project Type")
	doc.project_type = name
	doc.update(args)
	doc.insert()
	return doc.name


def get_excess_rates(invoice):
	return [d.rate for d in invoice.items if d.item_code == EXCESS_ITEM]


def get_item_depreciation(invoice):
	return {d.item_code: flt(d.depreciation_percentage) for d in invoice.items if d.item_code in (STOCK_ITEM, SERVICE_ITEM)}
