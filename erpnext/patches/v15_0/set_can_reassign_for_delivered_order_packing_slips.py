import frappe


def execute():
	packing_slips = frappe.db.sql_list("""
		select distinct p.name
		from `tabPacking Slip Item` i
		inner join `tabPacking Slip` p on p.name = i.parent
		inner join `tabSales Order` so on so.name = i.sales_order
		where p.docstatus = 1 and p.status = 'In Stock' and p.can_reassign = 0 and so.delivery_status != 'To Deliver'
	""")

	for name in packing_slips:
		frappe.get_doc("Packing Slip", name).set_can_reassign(update=True)
