import frappe

from erpnext.controllers.queries import get_match_cond
from erpnext.permissions import check_valuation_read_permission, has_valuation_read_permission


def get_leaderboards():
	leaderboards = {
		"Customer": {
			"fields": [
				{"fieldname": "total_sales_amount", "fieldtype": "Currency"},
				"total_qty_sold",
				{"fieldname": "outstanding_amount", "fieldtype": "Currency"},
			],
			"method": "erpnext.startup.leaderboard.get_all_customers",
			"icon": "customer",
		},
		"Item": {
			"fields": [
				{"fieldname": "total_sales_amount", "fieldtype": "Currency"},
				"total_qty_sold",
				{"fieldname": "total_purchase_amount", "fieldtype": "Currency"},
				"total_qty_purchased",
				"available_stock_qty",
				{"fieldname": "available_stock_value", "fieldtype": "Currency"},
			],
			"method": "erpnext.startup.leaderboard.get_all_items",
			"icon": "stock",
		},
		"Supplier": {
			"fields": [
				{"fieldname": "total_purchase_amount", "fieldtype": "Currency"},
				"total_qty_purchased",
				{"fieldname": "outstanding_amount", "fieldtype": "Currency"},
			],
			"method": "erpnext.startup.leaderboard.get_all_suppliers",
			"icon": "buying",
		},
		"Sales Partner": {
			"fields": [
				{"fieldname": "total_sales_amount", "fieldtype": "Currency"},
				{"fieldname": "total_commission", "fieldtype": "Currency"},
			],
			"method": "erpnext.startup.leaderboard.get_all_sales_partner",
			"icon": "hr",
		},
		"Sales Person": {
			"fields": [{"fieldname": "total_sales_amount", "fieldtype": "Currency"}],
			"method": "erpnext.startup.leaderboard.get_all_sales_person",
			"icon": "customer",
		},
	}

	if not frappe.has_permission("Bin"):
		leaderboards["Item"]["fields"].remove("available_stock_qty")
	if not frappe.has_permission("Bin") or not has_valuation_read_permission():
		leaderboards["Item"]["fields"].remove({"fieldname": "available_stock_value", "fieldtype": "Currency"})

	return leaderboards


@frappe.whitelist()
def get_all_customers(date_range: str | list | None, company: str, field: str, limit: int | None = None):
	filters = [["docstatus", "=", "1"], ["company", "=", company]]
	from_date, to_date = parse_date_range(date_range)
	if field == "outstanding_amount":
		if from_date and to_date:
			filters.append(["posting_date", "between", [from_date, to_date]])

		return frappe.get_list(
			"Sales Invoice",
			fields=["customer as name", "sum(outstanding_amount) as value"],
			filters=filters,
			group_by="customer",
			order_by="value desc",
			limit=limit,
		)
	else:
		if field == "total_sales_amount":
			select_field = "base_net_total"
		elif field == "total_qty_sold":
			select_field = "total_qty"

		filters.append(["is_opening", "!=", "Yes"])
		if from_date and to_date:
			filters.append(["posting_date", "between", [from_date, to_date]])

		return frappe.get_list(
			"Sales Invoice",
			fields=["customer as name", f"sum({select_field}) as value"],
			filters=filters,
			group_by="customer",
			order_by="value desc",
			limit=limit,
		)


@frappe.whitelist()
def get_all_items(date_range: str, company: str, field: str, limit: int | None = None):
	if field == "available_stock_value":
		check_valuation_read_permission()

	if field in ("available_stock_qty", "available_stock_value"):
		return get_items_by_stock(company, field, limit)
	else:
		if field == "total_sales_amount":
			select_field = "base_net_amount"
			select_doctype = "Sales Invoice"
		elif field == "total_purchase_amount":
			select_field = "base_net_amount"
			select_doctype = "Purchase Invoice"
		elif field == "total_qty_sold":
			select_field = "stock_qty"
			select_doctype = "Sales Invoice"
		elif field == "total_qty_purchased":
			select_field = "stock_qty"
			select_doctype = "Purchase Invoice"

		child_doctype = f"{select_doctype} Item"
		filters = [
			["docstatus", "=", "1"],
			["company", "=", company],
			["is_opening", "!=", "Yes"],
			# Rows without an item (free-text lines) have nothing to rank
			[child_doctype, "item_code", "is", "set"],
		]
		from_date, to_date = parse_date_range(date_range)
		if from_date and to_date:
			filters.append(["posting_date", "between", [from_date, to_date]])

		return frappe.get_list(
			select_doctype,
			fields=[
				f"`tab{child_doctype}`.item_code as name",
				f"sum(`tab{child_doctype}`.{select_field}) as value",
			],
			filters=filters,
			order_by="value desc",
			group_by=f"`tab{child_doctype}`.item_code",
			limit=limit,
		)


def get_items_by_stock(company, field, limit=None):
	frappe.has_permission("Bin", throw=True)

	stock_field = "actual_qty" if field == "available_stock_qty" else "stock_value"
	limit_cond = "limit %(limit)s" if limit else ""

	# Bins have no company: take it from the warehouse
	return frappe.db.sql(f"""
		select `tabBin`.item_code as name, sum(`tabBin`.{stock_field}) as value
		from `tabBin`
		inner join `tabWarehouse` on `tabWarehouse`.name = `tabBin`.warehouse
		inner join `tabItem` on `tabItem`.name = `tabBin`.item_code
		where `tabWarehouse`.company = %(company)s and `tabItem`.disabled = 0 {get_match_cond("Bin")}
		group by `tabBin`.item_code
		order by value desc
		{limit_cond}
	""", {"company": company, "limit": limit}, as_dict=True)


@frappe.whitelist()
def get_all_suppliers(date_range: str | list | None, company: str, field: str, limit: int | None = None):
	filters = [["docstatus", "=", "1"], ["company", "=", company]]
	from_date, to_date = parse_date_range(date_range)

	if field == "outstanding_amount":
		if from_date and to_date:
			filters.append(["posting_date", "between", [from_date, to_date]])

		return frappe.get_list(
			"Purchase Invoice",
			fields=["supplier as name", "sum(outstanding_amount) as value"],
			filters=filters,
			group_by="supplier",
			order_by="value desc",
			limit=limit,
		)
	else:
		if field == "total_purchase_amount":
			select_field = "base_net_total"
		elif field == "total_qty_purchased":
			select_field = "total_qty"

		filters.append(["is_opening", "!=", "Yes"])
		if from_date and to_date:
			filters.append(["posting_date", "between", [from_date, to_date]])

		return frappe.get_list(
			"Purchase Invoice",
			fields=["supplier as name", f"sum({select_field}) as value"],
			filters=filters,
			group_by="supplier",
			order_by="value desc",
			limit=limit,
		)


@frappe.whitelist()
def get_all_sales_partner(date_range: str | list | None, company: str, field: str, limit: int | None = None):
	if field == "total_sales_amount":
		select_field = "base_net_total"
	elif field == "total_commission":
		select_field = "total_commission"

	filters = [
		["docstatus", "=", "1"],
		["company", "=", company],
		["is_opening", "!=", "Yes"],
		["sales_partner", "is", "set"],
	]
	from_date, to_date = parse_date_range(date_range)
	if from_date and to_date:
		filters.append(["posting_date", "between", [from_date, to_date]])

	return frappe.get_list(
		"Sales Invoice",
		fields=[
			"sales_partner as name",
			f"sum({select_field}) as value",
		],
		filters=filters,
		group_by="sales_partner",
		order_by="value DESC",
		limit=limit,
	)


@frappe.whitelist()
def get_all_sales_person(date_range: str | list | None, company: str, field: str | None = None, limit: int = 0):
	filters = [
		["docstatus", "=", "1"],
		["company", "=", company],
		["is_opening", "!=", "Yes"],
		["Sales Team", "sales_person", "is", "set"],
	]
	from_date, to_date = parse_date_range(date_range)
	if from_date and to_date:
		filters.append(["posting_date", "between", [from_date, to_date]])

	return frappe.get_list(
		"Sales Invoice",
		fields=[
			"`tabSales Team`.sales_person as name",
			"sum(`tabSales Team`.allocated_amount) as value",
		],
		filters=filters,
		group_by="`tabSales Team`.sales_person",
		order_by="value desc",
		limit=limit,
	)


def parse_date_range(date_range):
	if date_range:
		date_range = frappe.parse_json(date_range)
		return date_range[0], date_range[1]

	return None, None
