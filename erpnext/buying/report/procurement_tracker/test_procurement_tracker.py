# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate

from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt
from erpnext.buying.doctype.purchase_order.test_purchase_order import create_purchase_order
from erpnext.buying.report.procurement_tracker.procurement_tracker import execute
from erpnext.stock.doctype.material_request.material_request import make_purchase_order
from erpnext.stock.doctype.material_request.test_material_request import make_material_request
from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
from erpnext.tests.utils import make_restricted_user


class TestProcurementTracker(FrappeTestCase):
	def test_result_for_procurement_tracker(self):
		# Purchase Orders have no cost center field unless a site adds one (e.g. as an accounting dimension)
		filters = {
			"company": "_Test Procurement Company",
		}
		expected_data = self.generate_expected_data()
		report = execute(filters)

		row = next(d for d in report[1] if d.get("purchase_order") == expected_data["purchase_order"])
		self.assertEqual(expected_data, row)

		def get_purchase_orders(from_date, to_date):
			report = execute({**filters, "from_date": from_date, "to_date": to_date})
			return [d.get("purchase_order") for d in report[1]]

		today = getdate()
		self.assertIn(expected_data["purchase_order"], get_purchase_orders(add_days(today, -1), today))
		self.assertNotIn(expected_data["purchase_order"], get_purchase_orders(add_days(today, 1), add_days(today, 2)))
		self.assertNotIn(expected_data["purchase_order"], get_purchase_orders(add_days(today, -2), add_days(today, -1)))

	def test_user_permissions(self):
		order = self.generate_expected_data()["purchase_order"]
		request = make_material_request(
			company="_Test Procurement Company",
			warehouse="_Test Procurement Warehouse - _TPC",
			cost_center="Main - _TPC",
		).name
		other = create_purchase_order().name
		self.assertTrue({order, request, other} <= get_documents())

		# Material Requests and Purchase Orders each go by their own User Permissions
		make_restricted_user(self, ["Purchase User"], "Company", "_Test Company")
		documents = get_documents()
		self.assertIn(other, documents)
		self.assertNotIn(order, documents)
		self.assertNotIn(request, documents)

	def generate_expected_data(self):
		if not frappe.db.exists("Company", "_Test Procurement Company"):
			frappe.get_doc(dict(
				doctype="Company",
				company_name="_Test Procurement Company",
				abbr="_TPC",
				default_currency="INR",
				country="Pakistan",
				)).insert()
		warehouse = create_warehouse("_Test Procurement Warehouse", company="_Test Procurement Company")
		mr = make_material_request(company="_Test Procurement Company", warehouse=warehouse, cost_center="Main - _TPC")
		po = make_purchase_order(mr.name)
		po.supplier = "_Test Supplier"
		po.get("items")[0].cost_center = "Main - _TPC"
		po.submit()
		pr = make_purchase_receipt(po.name)
		pr.get("items")[0].cost_center = "Main - _TPC"
		pr.submit()
		date_obj = getdate()

		po.load_from_db()

		expected_data = {
			"material_request_date": date_obj,
			"cost_center": None,
			"project": None,
			"requesting_site": "_Test Procurement Warehouse - _TPC",
			"requestor": "Administrator",
			"material_request_no": mr.name,
			"item_code": "_Test Item",
			"quantity": 10.0,
			"unit_of_measurement": "_Test UOM",
			"status": "To Bill",
			"purchase_order_date": date_obj,
			"purchase_order": po.name,
			"supplier": "_Test Supplier",
			"estimated_cost": 0.0,
			"actual_cost": 0.0,
			"purchase_order_amt": po.net_total,
			"purchase_order_amt_in_company_currency": po.base_net_total,
			"expected_delivery_date": date_obj,
			"actual_delivery_date": date_obj,
		}

		return expected_data


def get_documents():
	return {d.get("purchase_order") or d.get("material_request_no") for d in execute({})[1]}
