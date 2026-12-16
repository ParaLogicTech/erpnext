import frappe
from frappe.utils import flt

from erpnext.stock.doctype.bin.bin import bin_qty_fields, get_cached_bin_qty
from erpnext.stock.stock_balance import get_packed_qty_for_customers, get_reserved_qty

availability_context_doctypes = ["Quotation", "Sales Order", "Delivery Note", "Sales Invoice"]

package_qty_fields = ["packed_qty_for_open_orders", "own_packed_qty"]


def get_stock_availability(
	item_code,
	warehouse,
	customer=None,
	sales_orders=None,
	packing_slips=None,
	include_pickable=False,
):
	sales_orders = [d for d in sales_orders or [] if d]
	packing_slips = [d for d in packing_slips or [] if d]

	out = frappe._dict({fieldname: 0 for fieldname in bin_qty_fields})
	out.update({
		"own_reserved_qty": 0,
		"customer_packed_qty": 0,
	})
	if include_pickable:
		out.update({fieldname: 0 for fieldname in package_qty_fields})

	bin_qty = get_cached_bin_qty(item_code, warehouse) if item_code and warehouse else None
	if bin_qty:
		out.update({fieldname: flt(value) for fieldname, value in bin_qty.items()})

		if sales_orders:
			out.own_reserved_qty = get_reserved_qty(item_code, warehouse, sales_orders=sales_orders)
		if customer:
			out.customer_packed_qty = get_packed_qty_for_customers(item_code, warehouse, customer=customer)

		if include_pickable:
			package_qty_map = get_package_qty_map(
				item_codes=[item_code],
				warehouses=[warehouse],
				customer=customer,
				sales_orders=sales_orders,
				packing_slips=packing_slips,
			)
			out.update(package_qty_map.get((item_code, warehouse), {}))

	set_availability(out, include_pickable=include_pickable)
	return out


def set_availability(row, include_pickable=False):
	"""Available: what can still be promised. Pickable: loose stock and packages that aren't someone else's."""
	row.available_qty = (
		flt(row.actual_qty)
		- flt(row.reserved_qty)
		- flt(row.packed_qty_for_customers)
		- flt(row.reserved_qty_for_production)
		- flt(row.reserved_qty_for_sub_contract)
		+ flt(row.own_reserved_qty)
		+ flt(row.customer_packed_qty)
	)

	if include_pickable:
		row.pickable_qty = (
			flt(row.actual_qty)
			- flt(row.packed_qty_for_open_orders)
			- flt(row.packed_qty_for_customers)
			+ flt(row.own_packed_qty)
		)


def get_context_qty_map(item_codes=None, warehouses=None, customer=None, sales_orders=None, packing_slips=None):
	"""For many Bins at once, by item and warehouse"""
	context_qty_map = {}

	package_qty_map = get_package_qty_map(
		item_codes=item_codes,
		warehouses=warehouses,
		customer=customer,
		sales_orders=sales_orders,
		packing_slips=packing_slips,
	)
	for key, package_qty in package_qty_map.items():
		context_qty_map.setdefault(key, frappe._dict()).update(package_qty)

	def is_listed(item_code, warehouse):
		return (not item_codes or item_code in item_codes) and (not warehouses or warehouse in warehouses)

	if sales_orders:
		for item_code, warehouse in get_sales_order_item_warehouses(sales_orders):
			if is_listed(item_code, warehouse):
				context_qty_map.setdefault((item_code, warehouse), frappe._dict()).own_reserved_qty = get_reserved_qty(
					item_code,
					warehouse,
					sales_orders=sales_orders,
				)

	if customer:
		for item_code, warehouse in get_customer_package_item_warehouses(customer):
			if is_listed(item_code, warehouse):
				context_qty_map.setdefault((item_code, warehouse), frappe._dict()).customer_packed_qty = (
					get_packed_qty_for_customers(item_code, warehouse, customer=customer)
				)

	return context_qty_map


def get_sales_order_item_warehouses(sales_orders):
	return frappe.db.sql("""
		select item_code, warehouse
		from `tabSales Order Item`
		where parent in %(sales_orders)s
		union
		select item_code, warehouse
		from `tabBundled Item`
		where parenttype = 'Sales Order' and parent in %(sales_orders)s
	""", {"sales_orders": sales_orders})


def get_customer_package_item_warehouses(customer):
	return frappe.db.sql("""
		select distinct i.item_code, p.warehouse
		from `tabPacking Slip Item` i
		inner join `tabPacking Slip` p on p.name = i.parent
		where p.customer = %s and p.docstatus = 1 and p.status in ('In Stock', 'Rejected')
	""", customer)


def get_package_qty_map(item_codes=None, warehouses=None, customer=None, sales_orders=None, packing_slips=None):
	"""Packages for open orders, and the context's own packages, by item and warehouse"""
	open_order = "(so.docstatus = 1 and so.delivery_status = 'To Deliver')"
	customer_package = f"(c.is_internal_customer = 0 and not ifnull({open_order}, 0))"

	own_conditions = []
	if sales_orders:
		own_conditions.append(f"({open_order} and so.name in %(sales_orders)s)")
	if customer:
		own_conditions.append(f"({customer_package} and p.customer = %(customer)s)")
	if packing_slips:
		own_conditions.append(f"(({open_order} or {customer_package}) and p.name in %(packing_slips)s)")
	own_condition = " or ".join(own_conditions) or "0"

	conditions = []
	if item_codes:
		conditions.append("and i.item_code in %(item_codes)s")
	if warehouses:
		conditions.append("and p.warehouse in %(warehouses)s")

	package_qty = frappe.db.sql(f"""
		select i.item_code, p.warehouse,
			sum(if(ifnull({open_order}, 0), i.stock_qty, 0)) as packed_qty_for_open_orders,
			sum(if(ifnull({own_condition}, 0), i.stock_qty, 0)) as own_packed_qty
		from `tabPacking Slip Item` i
		inner join `tabPacking Slip` p on p.name = i.parent
		left join `tabCustomer` c on c.name = p.customer
		left join `tabSales Order` so on so.name = i.sales_order
		where p.docstatus = 1 and p.status in ('In Stock', 'Rejected')
			{" ".join(conditions)}
		group by i.item_code, p.warehouse
	""", {
		"item_codes": item_codes,
		"warehouses": warehouses,
		"customer": customer,
		"sales_orders": sales_orders,
		"packing_slips": packing_slips,
	}, as_dict=True)

	package_qty_map = {}
	for d in package_qty:
		package_qty_map[d.item_code, d.warehouse] = frappe._dict({
			fieldname: flt(d.get(fieldname)) for fieldname in package_qty_fields
		})

	return package_qty_map


def get_availability_context(item_args):
	if item_args.get("doctype") not in availability_context_doctypes:
		return frappe._dict()

	sales_order = item_args.get("name") if item_args.get("doctype") == "Sales Order" else item_args.get("sales_order")
	return frappe._dict({
		"customer": item_args.get("customer"),
		"sales_orders": [sales_order] if sales_order else [],
		"packing_slips": [item_args.get("packing_slip")] if item_args.get("packing_slip") else [],
	})


def get_document_availability_context(doc):
	if doc.doctype not in availability_context_doctypes:
		return frappe._dict()

	if doc.doctype == "Quotation":
		customer = doc.party_name if doc.quotation_to == "Customer" else None
	else:
		customer = doc.customer

	if doc.doctype == "Sales Order":
		sales_orders = [doc.name]
	else:
		sales_orders = list({d.sales_order for d in doc.items if d.get("sales_order")})

	return frappe._dict({
		"customer": customer,
		"sales_orders": sales_orders,
		"packing_slips": list({d.packing_slip for d in doc.items if d.get("packing_slip")}),
	})
