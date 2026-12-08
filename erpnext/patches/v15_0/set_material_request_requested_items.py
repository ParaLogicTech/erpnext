import frappe

from erpnext.stock.doctype.material_request.material_request import get_requested_items


def execute():
	"""Material Requests now list their item names, to show in the list view and the Purchase Order's dialog"""
	rows = frappe.db.sql("""
		select mr_item.parent, mr_item.item_name, mr_item.item_code
		from `tabMaterial Request Item` mr_item
		inner join `tabMaterial Request` mr on mr.name = mr_item.parent
		where mr_item.parenttype = 'Material Request'
			and ifnull(mr.requested_items, '') = ''
		order by mr_item.parent, mr_item.idx
	""", as_dict=1)

	item_names = {}
	for d in rows:
		item_names.setdefault(d.parent, []).append(d.item_name or d.item_code)

	frappe.db.bulk_update("Material Request", {
		name: {"requested_items": get_requested_items(names)} for name, names in item_names.items()
	}, chunk_size=1000, update_modified=False)
