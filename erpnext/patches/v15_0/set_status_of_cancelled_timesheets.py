import frappe


def execute():
	# cancelling used to set the status after the row was saved, so cancelled timesheets kept "Submitted"
	frappe.db.sql("""
		update `tabTimesheet`
		set status = 'Cancelled'
		where docstatus = 2 and ifnull(status, '') != 'Cancelled'
	""")
