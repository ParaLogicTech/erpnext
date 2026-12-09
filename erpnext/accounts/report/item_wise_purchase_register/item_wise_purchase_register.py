# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _

import erpnext
from erpnext.accounts.report.item_wise_sales_register.item_wise_sales_register import (
	get_common_columns,
	get_grouped_data,
	get_item_conditions,
	get_itemised_taxes,
	get_order_by,
	get_stock_uom_rate,
	get_with_descendants,
	set_tax_amounts,
)
from erpnext.permissions import get_report_match_conditions


def execute(filters=None):
	return _execute(filters)


def _execute(filters, additional_table_columns=None, additional_query_columns=None):
	filters = frappe._dict(filters or {})

	company_currency = erpnext.get_company_currency(filters.get("company"))

	item_list = get_items(filters, additional_query_columns)
	if not item_list:
		return [], []

	itemised_tax, tax_columns = get_itemised_taxes(item_list, "Purchase Invoice", "Purchase Taxes and Charges")
	purchase_receipt_map = get_purchase_receipts_against_purchase_order(item_list)

	data = []
	for d in item_list:
		if d.get("branch"):
			filters["has_branch"] = True

		row = frappe._dict({
			"item_code": d.item_code,
			"item_name": d.item_name,
			"item_group": d.item_group,
			"description": d.description,
			"invoice": d.parent,
			"posting_date": d.posting_date,
			"supplier": d.supplier,
			"supplier_name": d.supplier_name,
		})

		if additional_query_columns:
			for col in additional_query_columns:
				row.update({
					col: d.get(col),
				})

		row.update({
			"branch": d.branch,
			"cost_center": d.cost_center,
			"project": d.project,
			"warehouse": d.warehouse,
			"stock_qty": d.stock_qty,
			"stock_uom": d.stock_uom,
			"rate": get_stock_uom_rate(d),
			"amount": d.base_net_amount,
			"expense_account": d.expense_account,
			"purchase_order": d.purchase_order,
			"purchase_receipt": d.purchase_receipt or ", ".join(purchase_receipt_map.get(d.purchase_order_item, [])),
			"bill_no": d.bill_no,
			"bill_date": d.bill_date,
			"mode_of_payment": d.mode_of_payment,
			"payable_account": d.credit_to,
			"supplier_group": d.supplier_group,
			"company": d.company,
			"owner": d.owner,
			"currency": company_currency,
		})

		set_tax_amounts(row, itemised_tax.get(d.name, {}), tax_columns)
		data.append(row)

	columns = get_columns(tax_columns, additional_table_columns, filters)

	skip_total_row = 0
	if filters.get("group_by"):
		data = get_grouped_data(data, filters, tax_columns, "supplier")
		skip_total_row = 1

	return columns, data, None, None, None, skip_total_row


def get_columns(tax_columns, additional_table_columns, filters):
	group_by = filters.get("group_by")
	columns = []

	if group_by != "Item":
		columns += [
			{
				"label": _("Item Code"),
				"fieldname": "item_code",
				"fieldtype": "Link",
				"options": "Item",
				"width": 120,
			},
			{
				"label": _("Item Name"),
				"fieldname": "item_name",
				"fieldtype": "Data",
				"width": 120,
			},
		]

	if group_by not in ("Item", "Item Group"):
		columns.append({
			"label": _("Item Group"),
			"fieldname": "item_group",
			"fieldtype": "Link",
			"options": "Item Group",
			"width": 120,
		})

	columns += [
		{
			"label": _("Description"),
			"fieldname": "description",
			"fieldtype": "Data",
			"width": 150,
		},
		{
			"label": _("Invoice"),
			"fieldname": "invoice",
			"fieldtype": "Link",
			"options": "Purchase Invoice",
			"width": 120,
		},
		{
			"label": _("Posting Date"),
			"fieldname": "posting_date",
			"fieldtype": "Date",
			"width": 80,
		},
	]

	if group_by != "Supplier":
		columns += [
			{
				"label": _("Supplier"),
				"fieldname": "supplier",
				"fieldtype": "Link",
				"options": "Supplier",
				"width": 100,
			},
			{
				"label": _("Supplier Name"),
				"fieldname": "supplier_name",
				"fieldtype": "Data",
				"width": 150,
			},
		]

	if additional_table_columns:
		columns += additional_table_columns

	columns += get_common_columns(tax_columns, filters)

	columns += [
		{
			"label": _("Expense Account"),
			"fieldname": "expense_account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 120,
		},
		{
			"label": _("Purchase Order"),
			"fieldname": "purchase_order",
			"fieldtype": "Link",
			"options": "Purchase Order",
			"width": 100,
		},
		{
			"label": _("Purchase Receipt"),
			"fieldname": "purchase_receipt",
			"fieldtype": "Link",
			"options": "Purchase Receipt",
			"width": 100,
		},
		{
			"label": _("Bill No"),
			"fieldname": "bill_no",
			"fieldtype": "Data",
			"width": 100,
		},
		{
			"label": _("Bill Date"),
			"fieldname": "bill_date",
			"fieldtype": "Date",
			"width": 80,
		},
		{
			"label": _("Mode of Payment"),
			"fieldname": "mode_of_payment",
			"fieldtype": "Data",
			"width": 120,
		},
		{
			"label": _("Payable Account"),
			"fieldname": "payable_account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 130,
		},
	]

	if group_by not in ("Supplier", "Supplier Group"):
		columns.append({
			"label": _("Supplier Group"),
			"fieldname": "supplier_group",
			"fieldtype": "Link",
			"options": "Supplier Group",
			"width": 120,
		})

	columns.append({
		"label": _("Company"),
		"fieldname": "company",
		"fieldtype": "Link",
		"options": "Company",
		"width": 120,
	})

	return columns


def get_items(filters, additional_query_columns):
	if additional_query_columns:
		additional_query_columns = ", " + ", ".join(additional_query_columns)
	else:
		additional_query_columns = ""

	conditions = get_conditions(filters)
	if match_conditions := get_report_match_conditions("Purchase Invoice", alias="inv"):
		conditions += f" and {match_conditions}"

	order_by = get_order_by(filters, {
		"Supplier": "inv.supplier",
		"Supplier Group": "s.supplier_group",
	})

	return frappe.db.sql(f"""
		select
			item.name, item.parent, item.item_code, item.item_name, item.item_group, item.description,
			item.cost_center, ifnull(nullif(item.project, ''), inv.project) as project, item.warehouse,
			item.expense_account, item.purchase_order, item.purchase_order_item, item.purchase_receipt,
			item.qty, item.uom, item.stock_qty, item.stock_uom, item.base_net_rate, item.base_net_amount,
			inv.posting_date, inv.company, inv.base_net_total, inv.branch, inv.supplier, inv.supplier_name,
			s.supplier_group, inv.bill_no, inv.bill_date, inv.mode_of_payment, inv.credit_to, inv.owner
			{additional_query_columns}
		from `tabPurchase Invoice` inv
		inner join `tabPurchase Invoice Item` item on item.parent = inv.name
		left join `tabSupplier` s on s.name = inv.supplier
		where inv.docstatus = 1 {conditions}
		order by {order_by}
	""", filters, as_dict=1)


def get_conditions(filters):
	conditions = ""

	if filters.get("company"):
		conditions += " and inv.company = %(company)s"

	if filters.get("from_date"):
		conditions += " and inv.posting_date >= %(from_date)s"
	if filters.get("to_date"):
		conditions += " and inv.posting_date <= %(to_date)s"

	if filters.get("supplier"):
		conditions += " and inv.supplier = %(supplier)s"

	if filters.get("supplier_group"):
		filters.supplier_groups = get_with_descendants("Supplier Group", filters.supplier_group)
		conditions += " and s.supplier_group in %(supplier_groups)s"

	if filters.get("owner"):
		conditions += " and inv.owner = %(owner)s"

	conditions += get_item_conditions(filters)
	return conditions


def get_purchase_receipts_against_purchase_order(item_list):
	purchase_receipt_map = {}
	purchase_order_items = list({d.purchase_order_item for d in item_list if d.purchase_order_item and not d.purchase_receipt})

	if purchase_order_items:
		for d in frappe.db.sql("""
			select distinct parent, purchase_order_item
			from `tabPurchase Receipt Item`
			where docstatus = 1 and purchase_order_item in %s
		""", [purchase_order_items], as_dict=1):
			purchase_receipt_map.setdefault(d.purchase_order_item, []).append(d.parent)

	return purchase_receipt_map
