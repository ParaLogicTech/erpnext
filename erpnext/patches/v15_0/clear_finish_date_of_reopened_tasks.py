import frappe


def execute():
	frappe.db.sql("""
		update `tabTask`
		set finish_date = null
		where status != 'Completed' and finish_date is not null
	""")
