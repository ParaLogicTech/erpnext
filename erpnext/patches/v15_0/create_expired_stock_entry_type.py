import frappe


def execute():
	name = "Expired Stock Write Off"
	if frappe.db.exists("Stock Entry Type", name):
		return

	frappe.get_doc({
		"doctype": "Stock Entry Type",
		"name": name,
		"purpose": "Material Issue",
		"allow_expired_stock": 1,
		"not_demand": 1,
		"disabled": 1,
	}).insert(ignore_permissions=True)
