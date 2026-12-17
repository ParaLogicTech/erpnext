import frappe
from frappe.utils import flt

from erpnext.stock.stock_balance import repost_stock, update_bin_qty
from erpnext.stock.utils import get_bin


def execute():
	duplicates = frappe.db.sql("""
		select item_code, warehouse
		from `tabBin`
		group by item_code, warehouse
		having count(*) > 1
	""")

	for item_code, warehouse in duplicates:
		bins = frappe.get_all("Bin", filters={"item_code": item_code, "warehouse": warehouse},
			order_by="creation, name", pluck="name")
		frappe.db.delete("Bin", {"name": ("in", bins[1:])})
		recalculate_bin(item_code, warehouse)

	frappe.db.add_unique("Bin", ["item_code", "warehouse"], constraint_name="unique_item_warehouse")

	if frappe.db.has_index("tabBin", "item_code_warehouse_index"):
		frappe.db.sql_ddl("alter table `tabBin` drop index `item_code_warehouse_index`")


def recalculate_bin(item_code, warehouse):
	repost_stock(item_code, warehouse, only_bin=True)

	last_sle = frappe.db.get_value("Stock Ledger Entry", {
		"item_code": item_code, "warehouse": warehouse, "is_cancelled": "No",
	}, ["valuation_rate", "stock_value"], order_by="posting_date desc, posting_time desc, creation desc", as_dict=True)
	last_sle = last_sle or frappe._dict()
	update_bin_qty(item_code, warehouse, {
		"valuation_rate": flt(last_sle.valuation_rate),
		"stock_value": flt(last_sle.stock_value),
	})

	bin = get_bin(item_code, warehouse)
	bin.update_reserved_qty_for_production()
	bin.update_reserved_qty_for_sub_contracting()
