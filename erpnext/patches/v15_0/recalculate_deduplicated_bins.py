import json

import frappe

from erpnext.stock.stock_balance import repost_stock


def execute():
	bins = frappe.db.get_global("bins_to_recalculate")
	if not bins:
		return

	for item_code, warehouse in json.loads(bins):
		repost_stock(item_code, warehouse, only_bin=True)

	frappe.defaults.clear_default("bins_to_recalculate", parent="__global")
