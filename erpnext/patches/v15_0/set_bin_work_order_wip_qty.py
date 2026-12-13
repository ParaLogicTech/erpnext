import frappe

from erpnext.stock.stock_balance import get_planned_qty, update_bin_qty
from erpnext.stock.utils import get_bin


def execute():
	"""Bins now reserve what open Work Orders hold in their WIP warehouse: transferred materials not consumed yet,
	and finished goods produced there and not packed yet. Planned qty counts those finished goods until packed, and
	materials and planned qty are no longer reserved once production is done."""
	planned_bins = set(frappe.db.sql("""
		select item_code, warehouse from `tabBin` where planned_qty != 0
		union
		select production_item, fg_warehouse from `tabWork Order`
		where docstatus = 1 and status not in ('Stopped', 'Completed') and ifnull(fg_warehouse, '') != ''
	"""))

	reserved_bins = set(frappe.db.sql("""
		select item_code, warehouse from `tabBin` where reserved_qty_for_production != 0
		union
		select item.item_code, wo.wip_warehouse
		from `tabWork Order` wo
		inner join `tabWork Order Item` item on item.parent = wo.name
		where wo.docstatus = 1 and wo.status not in ('Stopped', 'Completed') and ifnull(wo.wip_warehouse, '') != ''
			and wo.skip_transfer = 0 and item.skip_transfer_for_manufacture = 0
			and item.transferred_qty > item.consumed_qty
		union
		select production_item, wip_warehouse from `tabWork Order`
		where docstatus = 1 and status not in ('Stopped', 'Completed') and ifnull(wip_warehouse, '') != ''
			and produce_fg_in_wip_warehouse = 1 and produced_qty > packed_qty + rejected_qty + reconciled_qty
	"""))

	for item_code, warehouse in planned_bins:
		update_bin_qty(item_code, warehouse, {"planned_qty": get_planned_qty(item_code, warehouse)})

	for item_code, warehouse in reserved_bins:
		get_bin(item_code, warehouse).update_reserved_qty_for_production()
