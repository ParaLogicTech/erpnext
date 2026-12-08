import frappe

from erpnext.setup.doctype.item_default_rule.item_default_rule import get_item_default_values


def execute():
	"""Material Request rows now store their supplier: rows of purchase requests still to order get their item's
	default supplier, so they can be ordered by supplier"""
	rows = frappe.db.sql("""
		select mr_item.name, mr_item.item_code, mr.company
		from `tabMaterial Request Item` mr_item
		inner join `tabMaterial Request` mr on mr.name = mr_item.parent
		where mr.docstatus < 2
			and mr.material_request_type = 'Purchase'
			and mr.status != 'Stopped'
			and ifnull(mr_item.supplier, '') = ''
			and mr_item.ordered_qty < mr_item.stock_qty
	""", as_dict=1)

	rows_by_item = {}
	for d in rows:
		rows_by_item.setdefault((d.item_code, d.company), []).append(d.name)

	rows_by_supplier = {}
	for (item_code, company), names in rows_by_item.items():
		if not frappe.db.exists("Item", item_code):
			continue

		# The Item's own, else its rules': only rules that set a supplier are matched, to keep it fast for many items
		item = frappe.get_cached_doc("Item", item_code)
		supplier = item.default_supplier or get_item_default_values(item, {"company": company},
			fieldname="default_supplier").get("default_supplier")
		if supplier:
			rows_by_supplier.setdefault(supplier, []).extend(names)

	for supplier, names in rows_by_supplier.items():
		supplier_name = frappe.db.get_value("Supplier", supplier, "supplier_name")
		for i in range(0, len(names), 1000):
			frappe.db.sql("update `tabMaterial Request Item` set supplier = %s, supplier_name = %s where name in %s",
				(supplier, supplier_name, names[i:i + 1000]))
