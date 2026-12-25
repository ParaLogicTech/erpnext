# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class StockLedgerEntryDependency(Document):
	pass


def is_dependency_source(dependency, sle):
	"""Whether the dependency means this entry of its row, as a row can make several: accepted and rejected qty, the
	components of a bundle, or both sides of a transfer"""
	if dependency.dependent_item_code and sle.item_code != dependency.dependent_item_code:
		return False
	if dependency.dependent_warehouse and sle.warehouse != dependency.dependent_warehouse:
		return False
	if dependency.dependent_batch_no and sle.batch_no != dependency.dependent_batch_no:
		return False
	if dependency.dependency_qty_filter == "Positive" and sle.actual_qty <= 0:
		return False
	if dependency.dependency_qty_filter == "Negative" and sle.actual_qty >= 0:
		return False

	return True


def on_doctype_update():
	frappe.db.add_index("Stock Ledger Entry Dependency", [
		"dependent_voucher_detail_no", "dependent_voucher_type", "dependent_voucher_no",
	], index_name="dependency_key")
