import frappe

from erpnext.stock.stock_balance import get_indented_qty, update_bin_qty, update_in_transit_qty


def execute():
	"""Bins now count stock sent and not received yet, and transfer requests at their source warehouse"""
	update_in_transit_qty(frappe.db.sql_list("""
		select distinct se.name
		from `tabStock Entry` se
		inner join `tabStock Entry Detail` sed on sed.parent = se.name
		where se.purpose = 'Send to Warehouse' and se.docstatus = 1 and se.transfer_status = 'In Transit'
			and ifnull(se.to_warehouse, '') != '' and sed.qty > sed.transferred_qty
	"""))

	requested_from = frappe.db.sql("""
		select distinct mr_item.item_code, mr.from_warehouse
		from `tabMaterial Request Item` mr_item
		inner join `tabMaterial Request` mr on mr.name = mr_item.parent
		where mr.material_request_type = 'Material Transfer' and mr.docstatus = 1 and mr.status != 'Stopped'
			and ifnull(mr.from_warehouse, '') != '' and mr_item.ordered_qty < mr_item.stock_qty
	""")
	for item_code, warehouse in requested_from:
		update_bin_qty(item_code, warehouse, {"indented_qty": get_indented_qty(item_code, warehouse)})
