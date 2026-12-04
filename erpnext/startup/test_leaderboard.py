import frappe
from frappe.tests.utils import FrappeTestCase, change_settings
from frappe.utils import add_days, nowdate

from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.selling.doctype.customer.test_customer import make_customer
from erpnext.startup.leaderboard import get_all_customers, get_all_items, get_leaderboards
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry
from erpnext.tests.utils import get_user_with_roles


class TestLeaderboard(FrappeTestCase):
	def test_stock_value_needs_valuation_permission(self):
		self.addCleanup(frappe.set_user, "Administrator")
		args = {"date_range": frappe.as_json([add_days(nowdate(), -30), nowdate()]), "company": "_Test Company", "limit": 5}

		def get_item_fields():
			return [d.get("fieldname") if isinstance(d, dict) else d for d in get_leaderboards()["Item"]["fields"]]

		self.assertIn("available_stock_value", get_item_fields())
		get_all_items(field="available_stock_value", **args)

		stock_user = get_user_with_roles("test_leaderboard_stock_user@example.com", "Stock User")
		with change_settings("Stock Settings", {"restrict_stock_valuation_to_role": "Stock Manager"}):
			frappe.set_user(stock_user)
			self.assertNotIn("available_stock_value", get_item_fields())
			self.assertIn("available_stock_qty", get_item_fields())
			self.assertRaises(frappe.PermissionError, get_all_items, field="available_stock_value", **args)
			get_all_items(field="available_stock_qty", **args)
			frappe.set_user("Administrator")

	def test_stock_boards_count_the_company_stock_the_user_can_read(self):
		self.addCleanup(frappe.set_user, "Administrator")
		make_stock_entry(item_code="_Test Item", target="_Test Warehouse - _TC", qty=5, basic_rate=100)
		args = {"date_range": frappe.as_json([add_days(nowdate(), -30), nowdate()]), "field": "available_stock_qty"}

		company_qty = frappe.db.sql("""
			select sum(bin.actual_qty) from `tabBin` bin
			join `tabWarehouse` wh on wh.name = bin.warehouse
			where bin.item_code = '_Test Item' and wh.company = '_Test Company'
		""")[0][0]
		rows = {d["name"]: d["value"] for d in get_all_items(company="_Test Company", **args)}
		self.assertEqual(rows["_Test Item"], company_qty)

		# A disabled item doesn't take one of the rows asked for
		disabled_item = make_item("_Test Leaderboard Disabled Item", {"is_stock_item": 1}).name
		make_stock_entry(item_code=disabled_item, target="_Test Warehouse - _TC", qty=company_qty + 1000, basic_rate=1)
		frappe.db.set_value("Item", disabled_item, "disabled", 1)
		rows = get_all_items(company="_Test Company", limit=1, **args)
		self.assertEqual(len(rows), 1)
		self.assertNotEqual(rows[0]["name"], disabled_item)

		# Bins have no read permission for Accounts User
		accounts_user = get_user_with_roles("test_leaderboard_accounts_user@example.com", "Accounts User")
		frappe.set_user(accounts_user)
		fields = [d.get("fieldname") if isinstance(d, dict) else d for d in get_leaderboards()["Item"]["fields"]]
		self.assertNotIn("available_stock_qty", fields)
		self.assertRaises(frappe.PermissionError, get_all_items, company="_Test Company", **args)

	def test_sales_boards_skip_rows_without_item(self):
		si = create_sales_invoice(do_not_save=1)
		si.append("items", {
			"item_name": "_Test Leaderboard Free Text Line",
			"description": "_Test Leaderboard Free Text Line",
			"uom": "Nos",
			"qty": 1,
			"rate": 100,
			"income_account": "Sales - _TC",
			"cost_center": "_Test Cost Center - _TC",
		})
		si.insert()
		si.submit()

		date_range = frappe.as_json([add_days(nowdate(), -30), nowdate()])
		for field in ("total_sales_amount", "total_qty_sold"):
			rows = get_all_items(date_range=date_range, company="_Test Company", field=field)
			self.assertTrue(rows)
			self.assertTrue(all(d["name"] for d in rows))

	def test_sales_boards_skip_opening_invoices(self):
		customer = make_customer().name
		item = make_item("_Test Leaderboard Opening Item", {"is_stock_item": 0}).name
		si = create_sales_invoice(customer=customer, item_code=item, do_not_save=1)
		si.is_opening = "Yes"
		si.insert()
		si.submit()

		date_range = frappe.as_json([add_days(nowdate(), -30), nowdate()])
		args = {"date_range": date_range, "company": "_Test Company", "limit": 1000}

		for field in ("total_sales_amount", "total_qty_sold"):
			self.assertNotIn(customer, [d["name"] for d in get_all_customers(field=field, **args)])
			self.assertNotIn(item, [d["name"] for d in get_all_items(field=field, **args)])

		# Opening invoices are still owed
		self.assertIn(customer, [d["name"] for d in get_all_customers(field="outstanding_amount", **args)])
