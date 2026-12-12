import frappe

from erpnext.selling.doctype.sales_order.sales_order import get_item_mapper_for_delivery
from erpnext.stock.doctype.pick_list.pick_list import get_pick_list_title


def execute():
	set_delivery_note_links_from_orders()
	set_customer_name_and_branch()
	set_project()
	set_stock_picked_qty()
	set_title()


def set_delivery_note_links_from_orders():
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


def set_customer_name_and_branch():
	"""Branch comes from the source documents, and only where they all have the same one"""
	frappe.db.sql("""
		update `tabPick List` p
		inner join `tabCustomer` c on c.name = p.customer
		set p.customer_name = c.customer_name
		where ifnull(p.customer_name, '') = ''
	""")

	frappe.db.sql("""
		update `tabPick List` p
		inner join (
			select i.parent, max(so.branch) as branch
			from `tabPick List Item` i
			inner join `tabSales Order` so on so.name = i.sales_order
			group by i.parent
			having count(distinct so.branch) = 1 and sum(ifnull(so.branch, '') = '') = 0
		) b on b.parent = p.name
		set p.branch = b.branch
		where ifnull(p.branch, '') = ''
	""")

	frappe.db.sql("""
		update `tabPick List` p
		inner join `tabMaterial Request` mr on mr.name = p.material_request
		set p.branch = mr.branch
		where ifnull(p.branch, '') = '' and ifnull(mr.branch, '') != ''
	""")


def set_project():
	"""From the source documents, and only where they all have the same one"""
	frappe.db.sql("""
		update `tabPick List` p
		inner join (
			select i.parent, max(so.project) as project
			from `tabPick List Item` i
			inner join `tabSales Order` so on so.name = i.sales_order
			group by i.parent
			having count(distinct so.project) = 1 and sum(ifnull(so.project, '') = '') = 0
		) b on b.parent = p.name
		set p.project = b.project
		where ifnull(p.project, '') = ''
	""")

	for source_doctype, link_field in (("Material Request", "material_request"), ("Work Order", "work_order")):
		# fieldnames come from this list
		frappe.db.sql(f"""
			update `tabPick List` p
			inner join `tab{source_doctype}` s on s.name = p.`{link_field}`
			set p.project = s.project
			where ifnull(p.project, '') = '' and ifnull(s.project, '') != ''
		""")


def set_stock_picked_qty():
	"""Picked Qty was in the stock UOM. It moves to Picked Qty (in Stock UOM), and Picked Qty becomes the row's UOM"""
	frappe.db.sql("""
		update `tabPick List Item`
		set stock_picked_qty = picked_qty,
			picked_qty = if(ifnull(conversion_factor, 0) = 0, picked_qty, picked_qty / conversion_factor)
		where ifnull(stock_picked_qty, 0) = 0 and ifnull(picked_qty, 0) != 0
	""")


def set_title():
	fields = ["name", "purpose", "customer", "customer_name", "material_request", "work_order"]
	for pick_list in frappe.get_all("Pick List", filters={"title": ["is", "not set"]}, fields=fields):
		frappe.db.set_value("Pick List", pick_list.name, "title", get_pick_list_title(pick_list), update_modified=False)
