import frappe

from erpnext.selling.doctype.sales_order.sales_order import get_item_mapper_for_delivery


def execute():
	"""Delivery Notes made from Pick Lists skipped the order's item mapper, so their rows lack the links it copies
	from the Sales Order row (quotation, service template, and the ones other apps add through the hook)"""
	mapper = {"Sales Order Item": get_item_mapper_for_delivery()}
	frappe.utils.call_hook_method("update_delivery_note_from_sales_order_mapper", mapper, "Delivery Note")

	so_item_meta = frappe.get_meta("Sales Order Item")
	dn_item_meta = frappe.get_meta("Delivery Note Item")
	link_fieldtypes = ("Link", "Data", "Dynamic Link")

	for source_field, target_field in mapper["Sales Order Item"]["field_map"].items():
		source_df = so_item_meta.get_field(source_field)
		target_df = dn_item_meta.get_field(target_field)
		if not source_df or not target_df:
			continue
		if source_df.fieldtype not in link_fieldtypes or target_df.fieldtype not in link_fieldtypes:
			continue

		# fieldnames come from the DocType meta
		frappe.db.sql(f"""
			update `tabDelivery Note Item` dni
			inner join `tabDelivery Note` dn on dn.name = dni.parent
			inner join `tabSales Order Item` soi on soi.name = dni.sales_order_item
			set dni.`{target_field}` = soi.`{source_field}`
			where ifnull(dn.pick_list, '') != ''
				and dn.docstatus < 2
				and ifnull(dni.`{target_field}`, '') = ''
				and ifnull(soi.`{source_field}`, '') != ''
		""")
