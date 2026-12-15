import frappe

from erpnext.stock.stock_balance import get_reserved_qty, update_bin_qty


def execute():
	"""Orders delivered within the under-delivery allowance kept their undelivered remainder reserved"""
	item_warehouses = set(frappe.db.sql("""
		select i.item_code, i.warehouse
		from `tabSales Order Item` i
		inner join `tabSales Order` so on so.name = i.parent
		where so.docstatus = 1 and so.status != 'Closed' and so.delivery_status != 'To Deliver'
			and i.delivered_qty < i.qty
		union
		select i.item_code, i.warehouse
		from `tabBundled Item` i
		inner join `tabSales Order` so on so.name = i.parent
		where i.parenttype = 'Sales Order' and so.docstatus = 1 and so.status != 'Closed'
			and so.delivery_status != 'To Deliver'
	"""))

	for item_code, warehouse in item_warehouses:
		if not item_code or not warehouse:
			continue
		if not frappe.get_cached_value("Item", item_code, "is_stock_item"):
			continue

		update_bin_qty(item_code, warehouse, {"reserved_qty": get_reserved_qty(item_code, warehouse)})
