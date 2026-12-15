import frappe

from erpnext.stock.stock_balance import update_bin_packed_qty_for_customers


def execute():
	"""Bins now count packages for external customers with no open Sales Order, and subtract them from projected qty"""
	item_warehouses = frappe.db.sql("""
		select distinct i.item_code, p.warehouse
		from `tabPacking Slip Item` i
		inner join `tabPacking Slip` p on p.name = i.parent
		where p.docstatus = 1 and p.status in ('In Stock', 'Rejected') and ifnull(p.warehouse, '') != ''
	""")

	update_bin_packed_qty_for_customers(item_warehouses)
