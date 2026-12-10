# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.utils import cint, flt

from erpnext import get_default_currency
from erpnext.permissions import get_report_match_conditions
from erpnext.setup.utils import get_exchange_rate


def execute(filters=None):
	qty_list = get_quantity_list(filters.item)
	data = get_quote_list(filters.item, qty_list)
	columns = get_columns(qty_list)
	return columns, data


def get_quote_list(item, qty_list):
	out = []
	if not item:
		return []

	suppliers = []
	price_data = []
	company_currency = get_default_currency()
	float_precision = cint(frappe.db.get_default("float_precision")) or 2
	# Get the list of suppliers
	for root in get_quotation_items(item):
		ip = frappe._dict({
			"supplier": root.supplier,
			"qty": root.qty,
			"parent": root.parent,
			"rate": root.rate,
		})
		price_data.append(ip)
		suppliers.append(root.supplier)

	# Add a row for each supplier
	for root in set(suppliers):
		supplier_currency = frappe.db.get_value("Supplier", root, "default_currency")
		if supplier_currency:
			exchange_rate = get_exchange_rate(supplier_currency, company_currency)
		else:
			exchange_rate = 1

		row = frappe._dict({
			"supplier_name": root,
		})
		for col in qty_list:
			# Get the quantity for this row
			for item_price in price_data:
				if str(item_price.qty) == col.key and item_price.supplier == root:
					row[col.key] = flt(item_price.rate * exchange_rate, float_precision)
					row[col.key + "QUOTE"] = item_price.parent
					break
				else:
					row[col.key] = ""
					row[col.key + "QUOTE"] = ""
		out.append(row)

	return out


def get_quotation_items(item):
	conditions = ""
	if match_conditions := get_report_match_conditions("Supplier Quotation", alias="sq"):
		conditions = f"and {match_conditions}"

	return frappe.db.sql(f"""
		select sqi.parent, sqi.qty, sqi.rate, sq.supplier
		from `tabSupplier Quotation Item` sqi
		inner join `tabSupplier Quotation` sq on sq.name = sqi.parent
		where sqi.item_code = %s and sq.docstatus < 2 {conditions}
	""", item, as_dict=1)


def get_quantity_list(item):
	out = []

	if item:
		qty_list = sorted({d.qty for d in get_quotation_items(item)})

		for qty in qty_list:
			col = frappe._dict({
				"key": str(qty),
				"label": "Qty: " + str(int(qty)),
			})
			out.append(col)

	return out


def get_columns(qty_list):
	columns = [{
		"fieldname": "supplier_name",
		"label": "Supplier",
		"fieldtype": "Link",
		"options": "Supplier",
		"width": 200,
	}]

	for qty in qty_list:
		columns.append({
			"fieldname": qty.key,
			"label": qty.label,
			"fieldtype": "Currency",
			"options": "currency",
			"width": 80,
		})
		columns.append({
			"fieldname": qty.key + "QUOTE",
			"label": "Quotation",
			"fieldtype": "Link",
			"options": "Supplier Quotation",
			"width": 90,
		})

	return columns
