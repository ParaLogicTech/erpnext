import frappe


def execute():
	"""Bins now have their warehouse's company, so Company User Permissions apply to them"""
	frappe.db.sql("""
		update `tabBin` b
		inner join `tabWarehouse` w on w.name = b.warehouse
		set b.company = w.company
		where ifnull(b.company, '') = ''
	""")
