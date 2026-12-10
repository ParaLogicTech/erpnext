# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.utils import flt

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

	invoice_list = get_invoices(filters, additional_query_columns)

	(
		expense_accounts,
		asset_accounts,
		tax_accounts,
		gl_map,
		cost_center_map,
		warehouse_map,
		purchase_order_map,
		purchase_receipt_map,
		project_map,
	) = get_invoice_accounts_data(invoice_list)

	if not invoice_list:
		return [], invoice_list

	data = []
	account_has_amount = set()

	for inv in invoice_list:
		row = frappe._dict()

		if additional_query_columns:
			for col in additional_query_columns:
				row.update({
					col: inv.get(col),
				})

		if inv.get("branch"):
			filters["has_branch"] = True

		row.update({
			"invoice": inv.name,
			"posting_date": inv.posting_date,
			"supplier": inv.supplier,
			"supplier_name": inv.supplier_name,
			"supplier_group": inv.get("supplier_group"),
			"company": inv.get("company"),
			"branch": inv.get("branch"),
			"tax_id": inv.get("tax_id"),
			"bill_no": inv.bill_no,
			"bill_date": inv.bill_date,
			"payable_account": inv.credit_to,
			"project": inv.project or ", ".join(project_map.get(inv.name, [])),
			"owner": inv.owner,
			"remarks": inv.remarks,
			"mode_of_payment": inv.mode_of_payment,
			"purchase_order": ", ".join(purchase_order_map.get(inv.name, [])),
			"purchase_receipt": ", ".join(purchase_receipt_map.get(inv.name, [])),
			"cost_center": ", ".join(cost_center_map.get(inv.name, [])) or inv.cost_center,
			"warehouse": ", ".join(warehouse_map.get(inv.name, [])),
			"currency": company_currency,
		})

		# map expense values
		for acc in expense_accounts + asset_accounts + tax_accounts:
			debit_amount = flt(gl_map.get(inv.name, {}).get(acc))
			if debit_amount:
				account_has_amount.add(acc)

			row[frappe.scrub(acc)] = debit_amount

		# total tax, grand total, outstanding amount and rounded total
		row.update({
			"net_total": inv.base_net_total,
			"tax_total": inv.base_total_taxes_and_charges,
			"grand_total": inv.base_grand_total,
			"rounded_total": inv.base_rounded_total or inv.base_grand_total,
			"outstanding_amount": inv.outstanding_amount,
		})

		data.append(row)

	expense_accounts = [acc for acc in expense_accounts if acc in account_has_amount]
	asset_accounts = [acc for acc in asset_accounts if acc in account_has_amount]
	tax_accounts = [acc for acc in tax_accounts if acc in account_has_amount]

	columns = get_columns(expense_accounts, asset_accounts, tax_accounts, additional_table_columns, filters)

	return columns, data


def get_invoice_accounts_data(invoice_list):
	expense_accounts = set()
	asset_accounts = set()
	tax_accounts = []
	gl_map = {}
	cost_center_map = {}
	warehouse_map = {}
	purchase_order_map = {}
	purchase_receipt_map = {}
	project_map = {}

	if invoice_list:
		invoice_names = [inv.name for inv in invoice_list]

		gl_data = frappe.db.sql("""
			select gle.voucher_no, gle.account, sum(gle.debit - gle.credit) as amount, gle.cost_center, acc.account_type
			from `tabGL Entry` gle
			inner join `tabAccount` acc on acc.name = gle.account
			where gle.voucher_type = 'Purchase Invoice' and gle.voucher_no in %s
			group by voucher_no, account
		""", [invoice_names], as_dict=1)

		line_item_data = frappe.db.sql("""
			select expense_account, deferred_expense_account,
				warehouse, is_stock_item, parent,
				purchase_order, purchase_receipt, purchase_order_item, project
			from `tabPurchase Invoice Item`
			where parent in %s
		""", [invoice_names], as_dict=1)

		tax_accounts = frappe.db.sql_list("""
			select distinct account_head
			from `tabPurchase Taxes and Charges`
			where parenttype = 'Purchase Invoice' and parent in %s and base_tax_amount_after_discount_amount != 0
		""", [invoice_names])

		purchase_order_items = [d.purchase_order_item for d in line_item_data if d.purchase_order_item and not d.purchase_receipt]
		receipts_by_order_item = {}
		if purchase_order_items:
			for d in frappe.db.sql("""
				select distinct parent, purchase_order_item
				from `tabPurchase Receipt Item`
				where docstatus = 1 and purchase_order_item in %s
			""", [purchase_order_items], as_dict=1):
				receipts_by_order_item.setdefault(d.purchase_order_item, []).append(d.parent)

		for d in line_item_data:
			if d.expense_account:
				expense_accounts.add(d.expense_account)
			if d.deferred_expense_account:
				expense_accounts.add(d.deferred_expense_account)

			if d.purchase_order:
				purchase_order_map.setdefault(d.parent, set()).add(d.purchase_order)
			if d.purchase_receipt:
				purchase_receipt_map.setdefault(d.parent, set()).add(d.purchase_receipt)
			elif d.purchase_order_item:
				purchase_receipt_map.setdefault(d.parent, set()).update(receipts_by_order_item.get(d.purchase_order_item, []))
			if d.warehouse and d.is_stock_item:
				warehouse_map.setdefault(d.parent, set()).add(d.warehouse)
			if d.project:
				project_map.setdefault(d.parent, set()).add(d.project)

		for d in gl_data:
			gl_map.setdefault(d.voucher_no, {}).setdefault(d.account, 0)
			gl_map[d.voucher_no][d.account] += flt(d.amount)

			if d.account_type in ("Fixed Asset", "Capital Work in Progress", "Accumulated Depreciation"):
				asset_accounts.add(d.account)

			if d.cost_center:
				cost_center_map.setdefault(d.voucher_no, set()).add(d.cost_center)

	expense_accounts = sorted(list(expense_accounts))
	asset_accounts = sorted(list(asset_accounts))
	tax_accounts = sorted(tax_accounts)

	return (
		expense_accounts,
		asset_accounts,
		tax_accounts,
		gl_map,
		cost_center_map,
		warehouse_map,
		purchase_order_map,
		purchase_receipt_map,
		project_map,
	)


def get_columns(expense_accounts, asset_accounts, tax_accounts, additional_table_columns, filters):
	columns = [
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

	columns += [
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
			"label": _("Branch"),
			"fieldname": "branch",
			"fieldtype": "Link",
			"options": "Branch",
			"width": 100,
		},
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
			"label": _("Owner"),
			"fieldname": "owner",
			"fieldtype": "Data",
			"width": 150,
		},
		{
			"label": _("Remarks"),
			"fieldname": "remarks",
			"fieldtype": "Data",
			"width": 150,
		},
	]

	for account in expense_accounts:
		columns.append({
			"label": account,
			"fieldname": frappe.scrub(account),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		})

	for account in asset_accounts:
		if account not in expense_accounts:
			columns.append({
				"label": account,
				"fieldname": frappe.scrub(account),
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			})

	columns += [{
		"label": _("Net Total"),
		"fieldname": "net_total",
		"fieldtype": "Currency",
		"options": "currency",
		"width": 120,
	}]

	for account in tax_accounts:
		if account not in expense_accounts and account not in asset_accounts:
			columns.append({
				"label": account,
				"fieldname": frappe.scrub(account),
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			})

	columns += [
		{
			"label": _("Tax Total"),
			"fieldname": "tax_total",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"label": _("Grand Total"),
			"fieldname": "grand_total",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"label": _("Rounded Total"),
			"fieldname": "rounded_total",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"label": _("Outstanding Amount"),
			"fieldname": "outstanding_amount",
			"fieldtype": "Currency",
			"options": "currency",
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
			"label": _("Warehouse"),
			"fieldname": "warehouse",
			"fieldtype": "Link",
			"options": "Warehouse",
			"width": 100,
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
		{
			"label": _("Tax Id"),
			"fieldname": "tax_id",
			"fieldtype": "Data",
			"width": 120,
		},
		{
			"label": _("Supplier Group"),
			"fieldname": "supplier_group",
			"fieldtype": "Link",
			"options": "Supplier Group",
			"width": 120,
		},
	]

	columns.append({
		"label": _("Company"),
		"fieldname": "company",
		"fieldtype": "Link",
		"options": "Company",
		"width": 120,
	})

	if not filters.get("has_branch"):
		columns = [c for c in columns if c.get("fieldname") != "branch"]

	return columns


def get_invoices(filters, additional_query_columns):
	if additional_query_columns:
		additional_query_columns = ", " + ", ".join(additional_query_columns)
	else:
		additional_query_columns = ""

	conditions = get_conditions(filters)
	if match_conditions := get_report_match_conditions("Purchase Invoice", alias="inv"):
		conditions += f" and {match_conditions}"

	return frappe.db.sql(f"""
		select
			inv.name, inv.posting_date,
			inv.company, inv.cost_center, inv.branch, inv.project,
			inv.supplier, inv.supplier_name, s.supplier_group, inv.tax_id,
			inv.bill_no, inv.bill_date, inv.mode_of_payment,
			inv.credit_to, inv.owner, inv.remarks,
			inv.base_net_total, inv.base_total_taxes_and_charges,
			inv.base_grand_total, inv.base_rounded_total, inv.outstanding_amount
			{additional_query_columns}
		from `tabPurchase Invoice` inv
		left join `tabSupplier` s on s.name = inv.supplier
		where inv.docstatus = 1 {conditions}
		order by inv.posting_date desc, inv.creation desc
	""", filters, as_dict=1)


def get_conditions(filters):
	conditions = ""

	if filters.get("company"):
		conditions += " and inv.company = %(company)s"

	if filters.get("supplier"):
		conditions += " and inv.supplier = %(supplier)s"

	if filters.get("supplier_group"):
		lft, rgt = frappe.db.get_value("Supplier Group", filters.get("supplier_group"), ["lft", "rgt"])
		conditions += """ and s.supplier_group in (
			select name from `tabSupplier Group` where lft >= {0} and rgt <= {1}
		)""".format(lft, rgt)

	if filters.get("from_date"):
		conditions += " and inv.posting_date >= %(from_date)s"
	if filters.get("to_date"):
		conditions += " and inv.posting_date <= %(to_date)s"

	if filters.get("owner"):
		conditions += " and inv.owner = %(owner)s"

	# purchase invoices often leave the cost center and dimensions to their items
	if filters.get("cost_center"):
		filters.cost_center = get_cost_centers_with_children(filters.get("cost_center"))
		conditions += """ and exists(select name from `tabPurchase Invoice Item` item
			where item.parent = inv.name and item.cost_center in %(cost_center)s)"""

	accounting_dimensions = get_accounting_dimensions(as_list=False)
	if filters.get("branch") and "branch" not in [d.fieldname for d in accounting_dimensions]:
		conditions += " and inv.branch = %(branch)s"

	for dimension in accounting_dimensions:
		if filters.get(dimension.fieldname):
			if frappe.get_cached_value("DocType", dimension.document_type, "is_tree"):
				filters[dimension.fieldname] = get_dimension_with_children(dimension.document_type, filters.get(dimension.fieldname))
				conditions += """ and exists(select name from `tabPurchase Invoice Item` item
					where item.parent = inv.name and item.{0} in %({0})s)""".format(dimension.fieldname)
			else:
				conditions += """ and exists(select name from `tabPurchase Invoice Item` item
					where item.parent = inv.name and item.{0} = %({0})s)""".format(dimension.fieldname)

	return conditions
