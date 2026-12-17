import json

import frappe


def execute():
	"""Before model sync, which adds the unique index. The Bins kept are recalculated after it."""
	duplicates = frappe.db.sql("""
		select item_code, warehouse
		from `tabBin`
		group by item_code, warehouse
		having count(*) > 1
	""")

	for item_code, warehouse in duplicates:
		bins = frappe.get_all("Bin", filters={"item_code": item_code, "warehouse": warehouse},
			order_by="creation, name", pluck="name")
		frappe.db.delete("Bin", {"name": ("in", bins[1:])})

	if duplicates:
		frappe.db.set_global("bins_to_recalculate", json.dumps(duplicates))

	frappe.db.add_unique("Bin", ["item_code", "warehouse"], constraint_name="unique_item_warehouse")

	if frappe.db.has_index("tabBin", "item_code_warehouse_index"):
		frappe.db.sql_ddl("alter table `tabBin` drop index `item_code_warehouse_index`")
