import frappe


def execute():
	# defaults only apply to new sites, and 0 means no limit
	if not frappe.db.sql("select 1 from tabSingles where doctype = 'Accounts Settings' and field = 'stock_accounting_repost_limit'"):
		frappe.db.set_single_value("Accounts Settings", "stock_accounting_repost_limit", 100)
