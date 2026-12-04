import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext.stock.dashboard.item_dashboard import get_data
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry


class TestItemDashboard(FrappeTestCase):
	def test_dashboard_shows_quantities_only(self):
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=5, basic_rate=100)
		args = {"item_code": "_Test Item", "warehouse": "_Test Warehouse - _TC"}

		row = get_data(**args)[0]
		self.assertTrue(row.actual_qty)
		self.assertNotIn("valuation_rate", row)

		self.assertTrue(get_data(sort_by="projected_qty", **args))
		self.assertRaises(frappe.ValidationError, get_data, sort_by="stock_value", **args)
