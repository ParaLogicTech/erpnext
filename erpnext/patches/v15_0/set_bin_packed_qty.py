import frappe
from frappe.utils import flt

from erpnext.stock.stock_balance import update_bin_qty


def execute():
	# Running total of packed stock per item and warehouse, in the replay's order. Only pairs with packed entries.
	frappe.db.sql("""
		update `tabStock Ledger Entry` sle
		inner join (
			select name, sum(if(ifnull(packing_slip, '') != '', actual_qty, 0)) over (
				partition by item_code, warehouse
				order by posting_date, posting_time, creation, name
			) as total_packed_qty
			from `tabStock Ledger Entry`
			where ifnull(is_cancelled, 'No') = 'No'
				and (item_code, warehouse) in (
					select distinct item_code, warehouse
					from `tabStock Ledger Entry`
					where ifnull(packing_slip, '') != ''
				)
		) running on running.name = sle.name
		set sle.total_packed_qty_after_transaction = running.total_packed_qty
	""")

	packed_qtys = frappe.db.sql("""
		select item_code, warehouse, sum(actual_qty)
		from `tabStock Ledger Entry`
		where ifnull(packing_slip, '') != '' and ifnull(is_cancelled, 'No') = 'No'
		group by item_code, warehouse
	""")

	for item_code, warehouse, packed_qty in packed_qtys:
		if flt(packed_qty, 9):
			update_bin_qty(item_code, warehouse, {"packed_qty": packed_qty})
