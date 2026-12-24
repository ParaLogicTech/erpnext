import json

import frappe
from frappe.model.utils.user_settings import sync_user_settings


def execute():
	"""Saved with a user's list even if they never chose it. Sorting by modified is slow without its index"""
	# changes that are only in the cache yet
	sync_user_settings()

	settings = frappe.db.sql("""
		select user, doctype, data
		from `__UserSettings`
		where doctype in ('GL Entry', 'Stock Ledger Entry') and data like '%%modified%%'
	""", as_dict=True)

	for row in settings:
		data = json.loads(row.data)
		# some old settings aren't a dict
		if not isinstance(data, dict) or not remove_modified_sorting(data):
			continue

		frappe.db.sql("""
			update `__UserSettings`
			set data = %s
			where user = %s and doctype = %s
		""", (json.dumps(data), row.user, row.doctype))

		frappe.cache.hdel("_user_settings", f"{row.doctype}::{row.user}")


def remove_modified_sorting(data):
	changed = False
	for view in data.values():
		if not isinstance(view, dict):
			continue

		if view.get("sort_by") == "modified":
			del view["sort_by"]
			view.pop("sort_order", None)
			changed = True

		if "`modified`" in (view.get("order_by") or ""):
			del view["order_by"]
			changed = True

	return changed
