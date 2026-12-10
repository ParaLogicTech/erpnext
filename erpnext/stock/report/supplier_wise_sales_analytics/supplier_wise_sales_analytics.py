# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.utils import flt

from erpnext.permissions import get_report_match_conditions, has_valuation_read_permission


def execute(filters=None):
	# Amounts are the stock value (cost) of the goods going out
	show_amounts = has_valuation_read_permission()
	columns = get_columns(show_amounts)
	consumed_details = get_consumed_details(filters)
	supplier_details = get_suppliers_details(filters)
	material_transfer_vouchers = get_material_transfer_vouchers()
	data = []

	for item_code, suppliers in supplier_details.items():
		consumed_qty = consumed_amount = delivered_qty = delivered_amount = 0.0
		total_qty = total_amount = 0.0
		if consumed_details.get(item_code):
			for cd in consumed_details.get(item_code):

				if (cd.voucher_no not in material_transfer_vouchers):
					if cd.voucher_type in ["Delivery Note", "Sales Invoice"]:
						delivered_qty += abs(flt(cd.actual_qty))
						delivered_amount += abs(flt(cd.stock_value_difference))
					elif cd.voucher_type != "Delivery Note":
						consumed_qty += abs(flt(cd.actual_qty))
						consumed_amount += abs(flt(cd.stock_value_difference))

			if consumed_qty or consumed_amount or delivered_qty or delivered_amount:
				total_qty += delivered_qty + consumed_qty
				total_amount += delivered_amount + consumed_amount

				row = [cd.item_code, cd.item_name, cd.description, cd.stock_uom]
				for qty, amount in (
					(consumed_qty, consumed_amount),
					(delivered_qty, delivered_amount),
					(total_qty, total_amount),
				):
					row.append(qty)
					if show_amounts:
						row.append(amount)

				row.append(",".join(list(set(suppliers))))
				data.append(row)

	return columns, data


def get_columns(show_amounts):
	columns = [_("Item") + ":Link/Item:100"] + [_("Item Name") + "::100"] + \
	[_("Description") + "::150"] + [_("UOM") + ":Link/UOM:90"]

	for qty_label, amount_label in (
		(_("Consumed Qty"), _("Consumed Amount")),
		(_("Delivered Qty"), _("Delivered Amount")),
		(_("Total Qty"), _("Total Amount")),
	):
		columns.append(qty_label + ":Float:110")
		if show_amounts:
			columns.append(amount_label + ":Currency:130")

	columns.append(_("Supplier(s)") + "::250")
	return columns


def get_conditions(filters):
	conditions = ""
	values = []

	if filters.get("from_date") and filters.get("to_date"):
		conditions = "and sle.posting_date>=%s and sle.posting_date<=%s"
		values = [filters.get("from_date"), filters.get("to_date")]

	conditions += get_match_condition("Stock Ledger Entry", "sle")
	return conditions, values


def get_consumed_details(filters):
	conditions, values = get_conditions(filters)
	consumed_details = {}

	for d in frappe.db.sql("""select sle.item_code, i.item_name, i.description,
		i.stock_uom, sle.actual_qty, sle.stock_value_difference,
		sle.voucher_no, sle.voucher_type
		from `tabStock Ledger Entry` sle, `tabItem` i
		where sle.item_code=i.name and sle.actual_qty < 0 %s""" % conditions, values, as_dict=1):
			consumed_details.setdefault(d.item_code, []).append(d)

	return consumed_details


def get_suppliers_details(filters):
	item_supplier_map = {}
	supplier = filters.get("supplier")

	for d in frappe.db.sql("""select pr.supplier, pri.item_code from
		`tabPurchase Receipt` pr, `tabPurchase Receipt Item` pri
		where pr.name=pri.parent and pr.docstatus=1 and
		pri.item_code=(select name from `tabItem` where
			is_stock_item=1 and name=pri.item_code) {0}""".format(get_match_condition("Purchase Receipt", "pr")), as_dict=1):
			item_supplier_map.setdefault(d.item_code, []).append(d.supplier)

	for d in frappe.db.sql("""select pr.supplier, pri.item_code from
		`tabPurchase Invoice` pr, `tabPurchase Invoice Item` pri
		where pr.name=pri.parent and pr.docstatus=1 and
		ifnull(pr.update_stock, 0) = 1 and pri.item_code=(select name from `tabItem`
			where is_stock_item=1 and name=pri.item_code) {0}""".format(get_match_condition("Purchase Invoice", "pr")), as_dict=1):
			if d.item_code not in item_supplier_map:
				item_supplier_map.setdefault(d.item_code, []).append(d.supplier)

	if supplier:
		invalid_items = []
		for item_code, suppliers in item_supplier_map.items():
			if supplier not in suppliers:
				invalid_items.append(item_code)

		for item_code in invalid_items:
			del item_supplier_map[item_code]

	return item_supplier_map


def get_match_condition(doctype, alias):
	match_conditions = get_report_match_conditions(doctype, alias=alias)
	return f" and {match_conditions}" if match_conditions else ""


def get_material_transfer_vouchers():
	return frappe.db.sql_list("""select name from `tabStock Entry` where
		purpose='Material Transfer' and docstatus=1""")
