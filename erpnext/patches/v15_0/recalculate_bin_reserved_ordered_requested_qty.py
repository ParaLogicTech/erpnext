import frappe

from erpnext.stock.stock_balance import get_indented_qty, get_ordered_qty, get_reserved_qty, update_bin_qty


def execute():
	"""Rows removed from submitted Sales and Purchase Orders with Update Items kept their item reserved or ordered.
	Recalculate reserved, ordered and requested qty of Bins holding any of them and of open orders and requests."""
	item_warehouses = set(frappe.db.sql("""
		select item_code, warehouse from `tabBin` where reserved_qty != 0 or ordered_qty != 0 or indented_qty != 0
		union
		select i.item_code, i.warehouse
		from `tabSales Order Item` i
		inner join `tabSales Order` so on so.name = i.parent
		where so.docstatus = 1 and so.status != 'Closed' and i.delivered_qty < i.qty
		union
		select i.item_code, i.warehouse
		from `tabBundled Item` i
		inner join `tabSales Order` so on so.name = i.parent
		where i.parenttype = 'Sales Order' and so.docstatus = 1 and so.status != 'Closed'
		union
		select i.item_code, i.warehouse
		from `tabPurchase Order Item` i
		inner join `tabPurchase Order` po on po.name = i.parent
		where po.docstatus = 1 and po.status not in ('Closed', 'Delivered') and i.received_qty < i.qty
		union
		select i.item_code, i.warehouse
		from `tabMaterial Request Item` i
		inner join `tabMaterial Request` mr on mr.name = i.parent
		where mr.docstatus = 1 and mr.status != 'Stopped' and i.ordered_qty < i.stock_qty
		union
		select i.item_code, mr.from_warehouse
		from `tabMaterial Request Item` i
		inner join `tabMaterial Request` mr on mr.name = i.parent
		where mr.material_request_type = 'Material Transfer' and mr.docstatus = 1 and mr.status != 'Stopped'
			and i.ordered_qty < i.stock_qty
	"""))

	for item_code, warehouse in item_warehouses:
		if not item_code or not warehouse:
			continue
		if not frappe.get_cached_value("Item", item_code, "is_stock_item"):
			continue

		update_bin_qty(item_code, warehouse, {
			"reserved_qty": get_reserved_qty(item_code, warehouse),
			"ordered_qty": get_ordered_qty(item_code, warehouse),
			"indented_qty": get_indented_qty(item_code, warehouse),
		})
