import frappe


def execute():
	"""Picked Qty was in the stock UOM. It moves to Picked Qty (in Stock UOM), and Picked Qty becomes the row's UOM"""
	frappe.db.sql("""
		update `tabPick List Item`
		set stock_picked_qty = picked_qty,
			picked_qty = if(ifnull(conversion_factor, 0) = 0, picked_qty, picked_qty / conversion_factor)
		where ifnull(stock_picked_qty, 0) = 0 and ifnull(picked_qty, 0) != 0
	""")
