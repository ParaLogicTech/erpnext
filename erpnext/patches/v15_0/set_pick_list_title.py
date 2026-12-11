import frappe

from erpnext.stock.doctype.pick_list.pick_list import get_pick_list_title


def execute():
	fields = ["name", "purpose", "customer", "customer_name", "material_request", "work_order"]
	for pick_list in frappe.get_all("Pick List", filters={"title": ["is", "not set"]}, fields=fields):
		frappe.db.set_value("Pick List", pick_list.name, "title", get_pick_list_title(pick_list), update_modified=False)
