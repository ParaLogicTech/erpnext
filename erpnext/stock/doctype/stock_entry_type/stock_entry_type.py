# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint


class StockEntryType(Document):
	pass


@frappe.whitelist()
def get_stock_entry_type_details(
	stock_entry_type: str | None,
	company: str | None = None,
	is_opening: str | None = None,
	items: str | list | None = None,
):
	from erpnext.stock.doctype.stock_entry.stock_entry import get_item_expense_accounts

	if not stock_entry_type:
		frappe.throw(_("Stock Entry Type is mandatory"))

	doc = frappe.get_cached_doc("Stock Entry Type", stock_entry_type)
	out = frappe._dict({
		"parent": frappe._dict({
			"source_warehouse_type": doc.source_warehouse_type,
			"target_warehouse_type": doc.target_warehouse_type,
			"allow_expired_stock": doc.allow_expired_stock,
		}),
		"items": {},
	})

	if doc.is_opening:
		out.parent.is_opening = doc.is_opening
		is_opening = out.parent.is_opening
		if doc.posting_date:
			out.parent.posting_date = doc.posting_date

	out.parent.customer_provided = cint(doc.customer_provided == "Yes")

	items = frappe.parse_json(items)
	if items:
		out["items"] = get_item_expense_accounts(company, items, stock_entry_type=stock_entry_type, is_opening=is_opening)

	return out
