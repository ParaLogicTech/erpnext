import frappe
from frappe.model.utils.rename_field import rename_field


def execute():
	frappe.reload_doctype("Work Order Item")
	rename_field("Work Order Item", "available_qty_at_source_warehouse", "actual_qty")
	rename_field("Work Order Item", "available_qty_at_wip_warehouse", "wip_actual_qty")
