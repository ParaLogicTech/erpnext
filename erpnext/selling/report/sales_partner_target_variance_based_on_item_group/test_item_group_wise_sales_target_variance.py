import frappe
from frappe.tests import IntegrationTestCase

from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.selling.report.sales_partner_target_variance_based_on_item_group.item_group_wise_sales_target_variance import (
	get_data_column,
)

PARTNER = "_Test Target Partner"
SALES_PERSON = "_Test Target Sales Person"
TERRITORY = "_Test Target Territory"
CUSTOMER = "_Test Target Customer"
DISTRIBUTION = "_Test Target Distribution"


class TestItemGroupWiseSalesTargetVariance(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_target_masters()

		cls.make_order("2019-02-10", qty=2, rate=100)
		cls.make_order("2019-05-10", qty=1, rate=50)
		# not counted: another item group, a draft, another year, another company
		cls.make_order("2019-05-11", qty=1, rate=900, item_code="_Test Item Inherit Group Item Tax Template 2")
		cls.make_order("2019-02-11", qty=1, rate=900, do_not_submit=1)
		cls.make_order("2020-02-10", qty=1, rate=900)
		cls.make_order("2019-02-12", qty=1, rate=900, company="_Test Company 2", warehouse="Stores - _TC2", currency="EUR")

	@classmethod
	def make_order(cls, transaction_date, do_not_submit=False, **kwargs):
		so = make_sales_order(customer=CUSTOMER, transaction_date=transaction_date, do_not_save=1, **kwargs)
		so.territory = TERRITORY
		so.sales_partner = PARTNER
		so.commission_rate = 0
		so.append("sales_team", {"sales_person": SALES_PERSON, "allocated_percentage": 100})
		so.insert()
		if not do_not_submit:
			so.submit()

	def get_report(self, partner_doctype, **filters):
		filters = frappe._dict({
			"company": "_Test Company",
			"fiscal_year": "_Test Fiscal Year 2019",
			"doctype": "Sales Order",
			"period": "Quarterly",
			"target_on": "Amount",
			**filters,
		})
		return get_data_column(filters, partner_doctype)

	def test_amount_variance(self):
		for partner_doctype, partner in [
			("Sales Partner", PARTNER),
			("Sales Person", SALES_PERSON),
			("Territory", TERRITORY),
		]:
			with self.subTest(partner_doctype=partner_doctype):
				columns, data = self.get_report(partner_doctype)

				self.assertEqual(columns[0]["options"], partner_doctype)
				self.assertEqual(columns[2]["fieldtype"], "Currency")

				row = get_row(data, partner_doctype, partner)
				# the distribution puts 30% of the target in each of the first three quarters
				self.assertEqual(
					[row["target_mar_2019"], row["mar_2019"], row["variance_mar_2019"]],
					[300, 200, 100],
				)
				self.assertEqual([row["target_jun_2019"], row["jun_2019"], row["variance_jun_2019"]], [300, 50, 250])
				# a quarter without sales still shows the whole target as variance
				self.assertEqual([row["target_sep_2019"], row["sep_2019"], row["variance_sep_2019"]], [300, 0, 300])
				self.assertEqual([row["target_dec_2019"], row["dec_2019"], row["variance_dec_2019"]], [100, 0, 100])
				self.assertEqual([row["total_target"], row["total_achieved"], row["total_variance"]], [1000, 250, 750])

	def test_quantity_variance(self):
		columns, data = self.get_report("Sales Partner", target_on="Quantity", period="Half-Yearly")

		self.assertEqual(columns[2]["fieldtype"], "Float")
		row = get_row(data, "Sales Partner", PARTNER)
		self.assertEqual([row["target_jun_2019"], row["jun_2019"], row["variance_jun_2019"]], [12, 3, 9])
		self.assertEqual([row["target_dec_2019"], row["dec_2019"], row["variance_dec_2019"]], [8, 0, 8])

	def test_without_company_filter(self):
		_columns, data = self.get_report("Sales Partner", company=None)
		self.assertEqual(get_row(data, "Sales Partner", PARTNER)["total_achieved"], 1150)

	def test_no_targets(self):
		columns, data = self.get_report("Sales Partner", fiscal_year="_Test Fiscal Year 2018")
		self.assertEqual(data, [])
		self.assertTrue(columns)

	def test_invalid_document_type(self):
		self.assertRaises(frappe.ValidationError, self.get_report, "Sales Partner", doctype="Journal Entry")


def get_row(data, partner_doctype, partner):
	return next(d for d in data if d[frappe.scrub(partner_doctype)] == partner and d["item_group"] == "_Test Item Group")


def make_target_masters():
	if not frappe.db.exists("Monthly Distribution", DISTRIBUTION):
		distribution = frappe.get_doc({
			"doctype": "Monthly Distribution",
			"distribution_id": DISTRIBUTION,
		})
		for month in ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October"]:
			distribution.append("percentages", {"month": month, "percentage_allocation": 10})
		for month in ["November", "December"]:
			distribution.append("percentages", {"month": month, "percentage_allocation": 0})
		distribution.insert()

	if not frappe.db.exists("Territory", TERRITORY):
		frappe.get_doc({
			"doctype": "Territory",
			"territory_name": TERRITORY,
			"parent_territory": "All Territories",
		}).insert()

	if not frappe.db.exists("Customer", CUSTOMER):
		frappe.get_doc({
			"doctype": "Customer",
			"customer_name": CUSTOMER,
			"customer_group": "_Test Customer Group",
			"territory": TERRITORY,
		}).insert()

	if not frappe.db.exists("Sales Person", SALES_PERSON):
		frappe.get_doc({
			"doctype": "Sales Person",
			"sales_person_name": SALES_PERSON,
			"parent_sales_person": "Sales Team",
		}).insert()

	if not frappe.db.exists("Sales Partner", PARTNER):
		frappe.get_doc({
			"doctype": "Sales Partner",
			"partner_name": PARTNER,
			"territory": TERRITORY,
			"commission_rate": 0,
		}).insert()

	for doctype, name in [("Sales Partner", PARTNER), ("Sales Person", SALES_PERSON), ("Territory", TERRITORY)]:
		doc = frappe.get_doc(doctype, name)
		doc.set("targets", [{
			"item_group": "_Test Item Group",
			"fiscal_year": "_Test Fiscal Year 2019",
			"target_amount": 1000,
			"target_qty": 20,
			"distribution_id": DISTRIBUTION,
		}])
		doc.save()
