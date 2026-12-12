from collections import defaultdict

import frappe


def execute():
	branches = {}
	to_update = defaultdict(list)

	# parents come before their children in lft order, so each parent's branch is already final
	for w in frappe.get_all("Warehouse", fields=["name", "parent_warehouse", "branch"], order_by="lft"):
		branch = branches.get(w.parent_warehouse) or w.branch
		branches[w.name] = branch
		if branch != w.branch:
			to_update[branch].append(w.name)

	for branch, warehouses in to_update.items():
		frappe.db.set_value("Warehouse", {"name": ["in", warehouses]}, "branch", branch, update_modified=False)
