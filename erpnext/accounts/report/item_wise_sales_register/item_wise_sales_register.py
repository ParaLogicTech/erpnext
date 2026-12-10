# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json

import frappe
from frappe import _
from frappe.utils import cstr, flt
from frappe.utils.nestedset import get_descendants_of
from frappe.utils.xlsxutils import handle_html

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
	get_accounting_dimensions,
	get_dimension_with_children,
)
from erpnext.accounts.report.financial_statements import get_cost_centers_with_children
from erpnext.permissions import get_report_match_conditions


def execute(filters=None):
	return _execute(filters)


def _execute(filters, additional_table_columns=None, additional_query_columns=None):
	filters = frappe._dict(filters or {})

	company_currency = erpnext.get_company_currency(filters.get("company"))

	item_list = get_items(filters, additional_query_columns)
	if not item_list:
		return [], []

	itemised_tax, tax_columns = get_itemised_taxes(item_list)
	mode_of_payment_map = get_mode_of_payment_map(item_list)
	delivery_note_map = get_delivery_notes_against_sales_order(item_list)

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
			"customer": d.bill_to,
			"customer_name": d.bill_to_name,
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
			"income_account": d.income_account,
			"sales_order": d.sales_order,
			"delivery_note": d.delivery_note or ", ".join(delivery_note_map.get(d.sales_order_item, [])),
			"mode_of_payment": ", ".join(mode_of_payment_map.get(d.parent, [])),
			"receivable_account": d.debit_to,
			"customer_group": d.customer_group,
			"territory": d.territory,
			"company": d.company,
			"owner": d.owner,
			"currency": company_currency,
		})

		set_tax_amounts(row, itemised_tax.get(d.name, {}), tax_columns)
		data.append(row)

	columns = get_columns(tax_columns, additional_table_columns, filters)

	skip_total_row = 0
	if filters.get("group_by"):
		data = get_grouped_data(data, filters, tax_columns, "customer")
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
			"options": "Sales Invoice",
			"width": 120,
		},
		{
			"label": _("Posting Date"),
			"fieldname": "posting_date",
			"fieldtype": "Date",
			"width": 80,
		},
	]

	if group_by != "Customer":
		columns += [
			{
				"label": _("Customer"),
				"fieldname": "customer",
				"fieldtype": "Link",
				"options": "Customer",
				"width": 100,
			},
			{
				"label": _("Customer Name"),
				"fieldname": "customer_name",
				"fieldtype": "Data",
				"width": 150,
			},
		]

	if additional_table_columns:
		columns += additional_table_columns

	columns += get_common_columns(tax_columns, filters)

	columns += [
		{
			"label": _("Income Account"),
			"fieldname": "income_account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 120,
		},
		{
			"label": _("Sales Order"),
			"fieldname": "sales_order",
			"fieldtype": "Link",
			"options": "Sales Order",
			"width": 100,
		},
		{
			"label": _("Delivery Note"),
			"fieldname": "delivery_note",
			"fieldtype": "Link",
			"options": "Delivery Note",
			"width": 100,
		},
		{
			"label": _("Mode of Payment"),
			"fieldname": "mode_of_payment",
			"fieldtype": "Data",
			"width": 120,
		},
		{
			"label": _("Receivable Account"),
			"fieldname": "receivable_account",
			"fieldtype": "Link",
			"options": "Account",
			"width": 130,
		},
	]

	if group_by not in ("Customer", "Customer Group"):
		columns.append({
			"label": _("Customer Group"),
			"fieldname": "customer_group",
			"fieldtype": "Link",
			"options": "Customer Group",
			"width": 120,
		})

	if group_by != "Territory":
		columns.append({
			"label": _("Territory"),
			"fieldname": "territory",
			"fieldtype": "Link",
			"options": "Territory",
			"width": 80,
		})

	columns.append({
		"label": _("Company"),
		"fieldname": "company",
		"fieldtype": "Link",
		"options": "Company",
		"width": 120,
	})

	return columns


def get_common_columns(tax_columns, filters):
	columns = []

	if filters.get("has_branch"):
		columns.append({
			"label": _("Branch"),
			"fieldname": "branch",
			"fieldtype": "Link",
			"options": "Branch",
			"width": 100,
		})

	columns += [
		{
			"label": _("Cost Center"),
			"fieldname": "cost_center",
			"fieldtype": "Link",
			"options": "Cost Center",
			"width": 100,
		},
		{
			"label": _("Project"),
			"fieldname": "project",
			"fieldtype": "Link",
			"options": "Project",
			"width": 100,
		},
		{
			"label": _("Warehouse"),
			"fieldname": "warehouse",
			"fieldtype": "Link",
			"options": "Warehouse",
			"width": 100,
		},
		{
			"label": _("Stock Qty"),
			"fieldname": "stock_qty",
			"fieldtype": "Float",
			"width": 80,
		},
		{
			"label": _("Stock UOM"),
			"fieldname": "stock_uom",
			"fieldtype": "Link",
			"options": "UOM",
			"width": 80,
		},
		{
			"label": _("Rate"),
			"fieldname": "rate",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 100,
		},
		{
			"label": _("Amount"),
			"fieldname": "amount",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 100,
		},
	]

	for tax in tax_columns:
		columns += [
			{
				"label": _("{0} Rate").format(tax),
				"fieldname": frappe.scrub(tax + " Rate"),
				"fieldtype": "Float",
				"width": 100,
			},
			{
				"label": _("{0} Amount").format(tax),
				"fieldname": frappe.scrub(tax + " Amount"),
				"fieldtype": "Currency",
				"options": "currency",
				"width": 100,
			},
		]

	columns += [
		{
			"label": _("Total Tax"),
			"fieldname": "total_tax",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 100,
		},
		{
			"label": _("Total"),
			"fieldname": "total",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 100,
		},
	]

	if filters.get("group_by"):
		columns.append({
			"label": _("% Of Total"),
			"fieldname": "percent_gt",
			"fieldtype": "Percent",
			"width": 80,
		})

	columns.append({
		"label": _("Currency"),
		"fieldname": "currency",
		"fieldtype": "Link",
		"options": "Currency",
		"hidden": 1,
	})

	return columns


def get_items(filters, additional_query_columns):
	if additional_query_columns:
		additional_query_columns = ", " + ", ".join(additional_query_columns)
	else:
		additional_query_columns = ""

	conditions = get_conditions(filters)
	if match_conditions := get_report_match_conditions("Sales Invoice", alias="inv"):
		conditions += f" and {match_conditions}"

	order_by = get_order_by(filters, {
		"Customer": "inv.bill_to",
		"Customer Group": "c.customer_group",
		"Territory": "inv.territory",
	})

	return frappe.db.sql(f"""
		select
			item.name, item.parent, item.item_code, item.item_name, item.item_group, item.description,
			item.cost_center, ifnull(nullif(item.project, ''), inv.project) as project, item.warehouse,
			item.income_account, item.sales_order, item.sales_order_item, item.delivery_note,
			item.qty, item.uom, item.stock_qty, item.stock_uom, item.base_net_rate, item.base_net_amount,
			inv.posting_date, inv.company, inv.base_net_total, inv.branch, inv.bill_to, inv.bill_to_name, c.customer_group,
			inv.territory, inv.debit_to, inv.owner
			{additional_query_columns}
		from `tabSales Invoice` inv
		inner join `tabSales Invoice Item` item on item.parent = inv.name
		left join `tabCustomer` c on c.name = inv.bill_to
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

	if filters.get("customer"):
		conditions += " and inv.bill_to = %(customer)s"

	if filters.get("customer_group"):
		filters.customer_groups = get_with_descendants("Customer Group", filters.customer_group)
		conditions += " and c.customer_group in %(customer_groups)s"

	if filters.get("owner"):
		conditions += " and inv.owner = %(owner)s"

	if filters.get("mode_of_payment"):
		conditions += """ and exists(select name from `tabSales Invoice Payment`
			where parent = inv.name and mode_of_payment = %(mode_of_payment)s)"""

	conditions += get_item_conditions(filters)
	return conditions


def get_item_conditions(filters):
	conditions = ""

	if filters.get("item_code"):
		conditions += " and item.item_code = %(item_code)s"

	if filters.get("item_group"):
		filters.item_groups = get_with_descendants("Item Group", filters.item_group)
		conditions += " and item.item_group in %(item_groups)s"

	if filters.get("brand"):
		conditions += " and item.brand = %(brand)s"

	if filters.get("warehouse"):
		filters.warehouses = get_with_descendants("Warehouse", filters.warehouse)
		conditions += " and item.warehouse in %(warehouses)s"

	if filters.get("cost_center"):
		filters.cost_centers = get_cost_centers_with_children(filters.cost_center)
		conditions += " and item.cost_center in %(cost_centers)s"

	accounting_dimensions = get_accounting_dimensions(as_list=False)
	if filters.get("branch") and "branch" not in [d.fieldname for d in accounting_dimensions]:
		conditions += " and inv.branch = %(branch)s"

	for dimension in accounting_dimensions:
		if filters.get(dimension.fieldname):
			if frappe.get_cached_value("DocType", dimension.document_type, "is_tree"):
				filters[dimension.fieldname] = get_dimension_with_children(dimension.document_type, filters.get(dimension.fieldname))
				conditions += " and item.{0} in %({0})s".format(dimension.fieldname)
			else:
				conditions += " and item.{0} = %({0})s".format(dimension.fieldname)

	return conditions


def get_with_descendants(doctype, name):
	return [name] + get_descendants_of(doctype, name)


def get_order_by(filters, party_order_by):
	order_by = {
		"Invoice": "inv.posting_date desc, inv.creation desc, inv.name",
		"Item": "item.item_code",
		"Item Group": "item.item_group",
		**party_order_by,
	}.get(filters.get("group_by"))

	default_order_by = "inv.posting_date desc, inv.creation desc, item.idx"
	return f"{order_by}, {default_order_by}" if order_by else default_order_by


def get_stock_uom_rate(d):
	if d.stock_uom != d.uom and d.stock_qty:
		return flt(d.base_net_rate) * flt(d.qty) / flt(d.stock_qty)
	else:
		return d.base_net_rate


def get_mode_of_payment_map(item_list):
	mode_of_payment_map = {}
	for d in frappe.db.sql("""
		select distinct parent, mode_of_payment
		from `tabSales Invoice Payment`
		where parent in %s and amount != 0
	""", [list({d.parent for d in item_list})], as_dict=1):
		mode_of_payment_map.setdefault(d.parent, []).append(d.mode_of_payment)

	return mode_of_payment_map


def get_delivery_notes_against_sales_order(item_list):
	delivery_note_map = {}
	sales_order_items = list({d.sales_order_item for d in item_list if d.sales_order_item and not d.delivery_note})

	if sales_order_items:
		for d in frappe.db.sql("""
			select distinct parent, sales_order_item
			from `tabDelivery Note Item`
			where docstatus = 1 and sales_order_item in %s
		""", [sales_order_items], as_dict=1):
			delivery_note_map.setdefault(d.sales_order_item, []).append(d.parent)

	return delivery_note_map


def get_itemised_taxes(item_list, doctype="Sales Invoice", tax_doctype="Sales Taxes and Charges"):
	"""Returns each item row's tax rate and amount per tax description, in company currency"""
	item_rows = {}
	for d in item_list:
		item_rows.setdefault(d.parent, {}).setdefault(d.item_code or d.item_name or "", []).append(d)

	fields = conditions = ""
	if doctype == "Purchase Invoice":
		fields = ", add_deduct_tax"
		conditions = " and category in ('Total', 'Valuation and Total')"

	invoice_rows = {}
	for d in item_list:
		invoice_rows.setdefault(d.parent, []).append(d)

	tax_details = frappe.db.sql(f"""
		select parent, description, item_wise_tax_detail, charge_type,
			base_tax_amount_after_discount_amount as tax_amount {fields}
		from `tab{tax_doctype}`
		where parenttype = %s and parent in %s
			and ifnull(description, '') != '' and base_tax_amount_after_discount_amount != 0
			{conditions}
		order by idx
	""", [doctype, list(item_rows)], as_dict=1)

	itemised_tax = {}
	tax_columns = set()

	for tax in tax_details:
		description = handle_html(tax.description)
		sign = -1 if tax.get("add_deduct_tax") == "Deduct" else 1

		try:
			item_wise_tax_detail = json.loads(tax.item_wise_tax_detail or "{}")
		except ValueError:
			item_wise_tax_detail = {}

		# an actual charge without a breakup is shared by the items' net amounts
		if not item_wise_tax_detail and tax.charge_type == "Actual":
			for d in invoice_rows[tax.parent]:
				item_tax_amount = flt(tax.tax_amount) * flt(d.base_net_amount) / flt(d.base_net_total) if flt(d.base_net_total) else 0
				if item_tax_amount:
					tax_columns.add(description)
					add_item_tax(itemised_tax, d.name, description, "NA", item_tax_amount * sign)

		for item_key, tax_data in item_wise_tax_detail.items():
			rows = item_rows[tax.parent].get(item_key, [])
			tax_rate, tax_amount = tax_data if isinstance(tax_data, list) else (tax_data, 0)
			if tax.charge_type == "Actual" and not tax_rate:
				tax_rate = "NA"

			# rows of the same item share its tax by net amount, or evenly when the item has none
			item_net_amount = sum(flt(d.base_net_amount) for d in rows)
			for d in rows:
				if item_net_amount:
					item_tax_amount = flt(tax_amount) * flt(d.base_net_amount) / item_net_amount
				else:
					item_tax_amount = flt(tax_amount) / len(rows)
				if item_tax_amount:
					tax_columns.add(description)
					add_item_tax(itemised_tax, d.name, description, tax_rate, item_tax_amount * sign)

	return itemised_tax, sorted(tax_columns)


def add_item_tax(itemised_tax, item_row, description, tax_rate, tax_amount):
	# taxes with the same description share a column
	item_tax = itemised_tax.setdefault(item_row, {}).get(description)
	if item_tax:
		item_tax.tax_amount += tax_amount
		if item_tax.tax_rate != tax_rate:
			item_tax.tax_rate = "NA"
	else:
		itemised_tax[item_row][description] = frappe._dict({"tax_rate": tax_rate, "tax_amount": tax_amount})


def set_tax_amounts(row, item_taxes, tax_columns):
	total_tax = 0
	for tax in tax_columns:
		item_tax = item_taxes.get(tax, {})
		row[frappe.scrub(tax + " Rate")] = item_tax.get("tax_rate", 0)
		row[frappe.scrub(tax + " Amount")] = flt(item_tax.get("tax_amount"))
		total_tax += flt(item_tax.get("tax_amount"))

	row["total_tax"] = total_tax
	row["total"] = flt(row["amount"]) + total_tax


def get_grouped_data(data, filters, tax_columns, party_field):
	"""Rows of each group followed by the group's total and a blank row, then the grand total"""
	group_by = filters.get("group_by")
	group_by_field = {
		"Item": "item_code",
		"Invoice": "invoice",
	}.get(group_by, frappe.scrub(group_by))
	display_field = "invoice" if group_by == "Item" else "item_code"

	report_total = sum(flt(row.total) for row in data)
	for row in data:
		row.percent_gt = flt(row.total) / report_total * 100 if report_total else 0

	groups = {}
	for row in data:
		groups.setdefault(row.get(group_by_field) or "", []).append(row)

	total_fields = ["stock_qty", "amount", "total_tax", "total", "percent_gt"]
	total_fields += [frappe.scrub(tax + " Amount") for tax in tax_columns]

	grand_total_row = frappe._dict({display_field: _("Total"), "bold": 1})
	out = []
	for group_value, rows in groups.items():
		total_row = frappe._dict({
			display_field: get_group_label(group_by, group_value, rows[0], party_field),
			"bold": 1,
		})
		for field in total_fields:
			total_row[field] = sum(flt(row.get(field)) for row in rows)
			grand_total_row[field] = flt(grand_total_row.get(field)) + total_row[field]

		out += rows
		out += [total_row, {}]

	out.append(grand_total_row)
	return out


def get_group_label(group_by, group_value, row, party_field):
	if not group_value:
		return _("Not Set")

	if group_by == "Item":
		name_field = "item_name"
	elif group_by == party_field.title():
		name_field = party_field + "_name"
	else:
		return group_value

	if cstr(row.get(name_field)) in ("", group_value):
		return group_value

	return "{0}<br><br><span style='font-weight: normal'>{1}</span>".format(group_value, row.get(name_field))
