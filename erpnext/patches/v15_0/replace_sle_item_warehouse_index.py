import frappe

from erpnext.stock.doctype.stock_ledger_entry.stock_ledger_entry import on_doctype_update


def execute():
	"""The new index starts with the same fields. Before the patches that recalculate stock, which need it"""
	on_doctype_update()

	if frappe.db.has_index("tabStock Ledger Entry", "item_code_warehouse_index"):
		frappe.db.sql_ddl("alter table `tabStock Ledger Entry` drop index `item_code_warehouse_index`")
