import frappe
from crm.crm.doctype.opportunity.test_opportunity import make_opportunity
from crm.crm.doctype.sales_person.test_sales_person import make_sales_person
from frappe.tests import IntegrationTestCase

from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.accounts.utils import get_fiscal_year
from erpnext.hr.doctype.employee.test_employee import make_employee
from erpnext.overrides.sales_person.sales_person_hooks import SalesPersonERP, get_sales_person_commission_details
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order

test_dependencies = ["Monthly Distribution"]


class TestSalesPersonHooks(IntegrationTestCase):
	def test_employee(self):
		user = make_user_email()
		employee = make_employee(user)
		frappe.db.set_value("Employee", employee, {"designation": "Manager", "cell_number": "03001234567"})

		sales_person = make_sales_person(employee=employee)
		self.assertEqual(
			(sales_person.employee_name, sales_person.designation, sales_person.user_id, sales_person.contact_mobile, sales_person.contact_email),
			(user, "Manager", user, "03001234567", user),
		)
		self.assertEqual(sales_person.get_email_id(), user)

		# One sales person per employee
		self.assertRaises(frappe.ValidationError, make_sales_person, employee=employee)

		sales_person.employee = None
		sales_person.save()
		self.assertIsNone(sales_person.employee_name)
		self.assertIsNone(sales_person.get_email_id())

		frappe.db.set_value("Employee", employee, "user_id", None)
		sales_person = make_sales_person(employee=employee)
		self.assertRaises(frappe.ValidationError, sales_person.get_email_id)

	def test_targets(self):
		target = {
			"fiscal_year": get_fiscal_year(frappe.utils.nowdate(), company="_Test Company")[0],
			"distribution_id": "_Test Distribution",
		}
		self.assertRaises(frappe.ValidationError, make_sales_person, targets=[target])

		for field in ("target_qty", "target_alt_uom_qty", "target_amount"):
			sales_person = make_sales_person(targets=[{**target, field: 10}])
			self.assertEqual(sales_person.targets[0].get(field), 10)

	def test_commission_details(self):
		category = frappe.get_doc({
			"doctype": "Sales Commission Category",
			"commission_category_name": "_Test Commission Category " + frappe.generate_hash(length=8),
			"commission_rate": 2.5,
		}).insert()
		sales_person = make_sales_person(sales_commission_category=category.name)

		details = get_sales_person_commission_details(sales_person.name)
		self.assertEqual((details.sales_commission_category, details.commission_rate), (category.name, 2.5))
		self.assertEqual(get_sales_person_commission_details(make_sales_person().name).commission_rate, 0)
		self.assertEqual(get_sales_person_commission_details().commission_rate, 0)

	def test_dashboard_and_timeline(self):
		sales_person = make_sales_person().name
		sales_team = [
			{"sales_person": sales_person, "allocated_percentage": 50},
			{"sales_person": make_sales_person().name, "allocated_percentage": 50},
		]

		make_with_sales_team(create_sales_invoice, sales_team, qty=4, rate=100)
		make_with_sales_team(create_sales_invoice, sales_team, qty=10, rate=100, do_not_submit=True)
		make_with_sales_team(create_sales_invoice, sales_team, qty=10, rate=100).cancel()
		make_with_sales_team(make_sales_order, sales_team)
		make_opportunity(company="_Test Company", sales_person=sales_person)

		doc = frappe.get_doc("Sales Person", sales_person)
		doc.run_method("onload")
		info = doc.get_onload().dashboard_info
		# Submitted invoices only, at the sales person's share
		self.assertEqual((info["allocated_amount"], info["allocated_stock_qty"]), (200, 2))

		timeline = SalesPersonERP.get_timeline_data(sales_person)
		# All of them were made today: the opportunity, the sales order and the submitted and draft invoices
		self.assertEqual(list(timeline.values()), [4])


def make_user_email():
	return f"_test_sales_person_hooks_{frappe.generate_hash(length=8)}@example.com"


def make_with_sales_team(make_doc, sales_team, do_not_submit=False, **kwargs):
	doc = make_doc(do_not_save=True, **kwargs)
	doc.set("sales_team", sales_team)
	doc.insert()
	if not do_not_submit:
		doc.submit()

	return doc
