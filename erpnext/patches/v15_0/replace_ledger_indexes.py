import frappe
from frappe.database.utils import drop_index_if_exists

from erpnext.accounts.doctype.gl_entry.gl_entry import on_doctype_update as update_gl_entry_indexes
from erpnext.stock.doctype.stock_ledger_entry.stock_ledger_entry import on_doctype_update as update_sle_indexes


def execute():
	"""Before the patches that recalculate stock, which need the new batch index"""
	update_gl_entry_indexes()
	update_sle_indexes()

	# model sync doesn't add these while the old indexes, which start with the same fields, exist
	frappe.db.add_index("GL Entry", ["voucher_no"])
	frappe.db.add_index("GL Entry", ["against_voucher"])
	frappe.db.add_index("GL Entry", ["original_against_voucher"])
	frappe.db.add_index("Stock Ledger Entry", ["voucher_no"])

	drop_index_if_exists("tabGL Entry", "voucher_no_voucher_type_index")
	drop_index_if_exists("tabGL Entry", "against_voucher_against_voucher_type_index")
	drop_index_if_exists("tabGL Entry", "original_against_voucher_original_against_voucher_type_index")
	drop_index_if_exists("tabStock Ledger Entry", "voucher_no_voucher_type_index")
	drop_index_if_exists("tabStock Ledger Entry", "batch_no_item_code_warehouse_index")
