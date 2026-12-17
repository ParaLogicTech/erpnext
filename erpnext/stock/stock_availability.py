import frappe
from frappe.model.document import get_controller
from frappe.utils import flt

from erpnext.stock.doctype.bin.bin import bin_qty_fields, get_cached_bin_qty, get_reserved_qty_for_production
from erpnext.stock.stock_balance import get_reserved_qty, work_order_planned_qty

package_qty_fields = ["packed_qty_for_open_orders", "own_order_packed_qty", "own_packed_qty"]


def get_stock_availability(
	item_code,
	warehouse,
	customer=None,
	sales_orders=None,
	packing_slips=None,
	work_orders=None,
	include_pickable=False,
	cache=None,
):
	"""cache: a dict kept for one refresh of a document, so rows of the same item and warehouse query once"""
	sales_orders = [d for d in sales_orders or [] if d]
	packing_slips = [d for d in packing_slips or [] if d]
	work_orders = [d for d in work_orders or [] if d]

	out = frappe._dict({fieldname: 0 for fieldname in bin_qty_fields + package_qty_fields})
	out.own_order_reserved_qty = 0
	out.own_production_reserved_qty = 0
	out.reserved_qty_covered_by_production = 0
	out.own_order_covered_qty = 0

	bin_qty = get_cached_bin_qty(item_code, warehouse) if item_code and warehouse else None
	if bin_qty:
		out.update({fieldname: flt(value) for fieldname, value in bin_qty.items()})

		if sales_orders and out.reserved_qty:
			out.own_order_reserved_qty = get_cached(
				cache,
				("reserved", item_code, warehouse, tuple(sorted(sales_orders))),
				lambda: get_reserved_qty(item_code, warehouse, sales_orders=sales_orders),
			)

		if out.reserved_qty and out.planned_qty:
			covered_qty_by_order = get_cached(
				cache,
				("covered", item_code, warehouse),
				lambda: get_reservations_covered_by_production([item_code], [warehouse]).get((item_code, warehouse), {}),
			)
			set_covered_qty(out, covered_qty_by_order, sales_orders)

		if work_orders and out.reserved_qty_for_production:
			out.own_production_reserved_qty = get_cached(
				cache,
				("production", item_code, warehouse, tuple(sorted(work_orders))),
				lambda: get_reserved_qty_for_production(item_code, warehouse, work_orders=work_orders),
			)

		# With nothing packed in the warehouse there are no packages to look at
		if out.packed_qty and (include_pickable or customer or sales_orders or packing_slips):
			packages = get_cached(
				cache,
				("packages", item_code, warehouse),
				lambda: get_packages_in_stock([item_code], [warehouse]).get((item_code, warehouse), []),
			)
			out.update(get_package_qty(packages, customer=customer, sales_orders=sales_orders,
				packing_slips=packing_slips))

	set_availability(out, include_pickable=include_pickable)
	return out


def get_cached(cache, key, generator):
	if cache is None:
		return generator()
	if key not in cache:
		cache[key] = generator()
	return cache[key]


def set_covered_qty(row, covered_qty_by_order, sales_orders=None):
	row.reserved_qty_covered_by_production = sum(covered_qty_by_order.values())
	row.own_order_covered_qty = sum(qty for sales_order, qty in covered_qty_by_order.items()
		if sales_order in (sales_orders or []))


def set_availability(row, include_pickable=False):
	"""Available: what can still be promised. Pickable: loose stock and packages that aren't someone else's.
	Orders don't claim stock for what their own Work Orders will still produce. The context's own share is its orders'
	reservation not packed or to be produced yet, its Work Orders' reservation and its own packages."""
	row.own_reserved_qty = (
		max(flt(row.own_order_reserved_qty) - flt(row.own_order_covered_qty) - flt(row.own_order_packed_qty), 0)
		+ flt(row.own_production_reserved_qty)
	)

	row.available_qty = (
		flt(row.actual_qty)
		- (flt(row.reserved_qty) - flt(row.reserved_qty_covered_by_production))
		- flt(row.packed_qty_for_customers)
		- flt(row.reserved_qty_for_production)
		- flt(row.reserved_qty_for_sub_contract)
		+ row.own_reserved_qty
		+ flt(row.own_packed_qty)
	)

	if include_pickable:
		row.pickable_qty = (
			flt(row.actual_qty)
			- flt(row.packed_qty_for_open_orders)
			- flt(row.packed_qty_for_customers)
			+ flt(row.own_packed_qty)
		)


def get_context_qty_map(
	item_codes=None,
	warehouses=None,
	customer=None,
	sales_orders=None,
	packing_slips=None,
	work_orders=None,
):
	"""For many Bins at once, by item and warehouse"""
	context_qty_map = {}

	def is_listed(item_code, warehouse):
		if item_codes and item_code not in item_codes:
			return False
		if warehouses and warehouse not in warehouses:
			return False
		return True

	for key, packages in get_packages_in_stock(item_codes, warehouses).items():
		context_qty_map.setdefault(key, frappe._dict()).update(get_package_qty(packages, customer=customer,
			sales_orders=sales_orders, packing_slips=packing_slips))

	if sales_orders:
		for item_code, warehouse in get_sales_order_item_warehouses(sales_orders):
			if not is_listed(item_code, warehouse):
				continue

			context_qty_map.setdefault((item_code, warehouse), frappe._dict()).own_order_reserved_qty = (
				get_reserved_qty(item_code, warehouse, sales_orders=sales_orders)
			)

	if work_orders:
		for item_code, warehouse in get_work_order_item_warehouses(work_orders):
			if not is_listed(item_code, warehouse):
				continue

			context_qty_map.setdefault((item_code, warehouse), frappe._dict()).own_production_reserved_qty = (
				get_reserved_qty_for_production(item_code, warehouse, work_orders=work_orders)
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


def get_reservations_covered_by_production(item_codes=None, warehouses=None):
	"""What open Sales Order rows reserve, haven't packed yet and their own Work Orders will still produce into the
	row's warehouse, by item and warehouse, then by order"""
	work_order_conditions = []
	package_conditions = []
	if item_codes:
		work_order_conditions.append("and wo.production_item in %(item_codes)s")
		package_conditions.append("and psi.item_code in %(item_codes)s")
	if warehouses:
		work_order_conditions.append("and wo.fg_warehouse in %(warehouses)s")
		package_conditions.append("and ps.warehouse in %(warehouses)s")

	covered_rows = frappe.db.sql("""
		select i.item_code, i.warehouse, i.parent as sales_order,
			sum(least(
				greatest((i.qty - i.delivered_qty) * i.conversion_factor - ifnull(packed.qty, 0), 0),
				wo.planned_qty
			)) as qty
		from `tabSales Order Item` i
		inner join `tabSales Order` so on so.name = i.parent
		inner join (
			select wo.sales_order_item, wo.production_item, wo.fg_warehouse, sum({work_order_planned_qty}) as planned_qty
			from `tabWork Order` wo
			where wo.docstatus = 1 and wo.status not in ('Stopped', 'Completed')
				and ifnull(wo.sales_order_item, '') != ''
				{work_order_conditions}
			group by wo.sales_order_item, wo.production_item, wo.fg_warehouse
		) wo on wo.sales_order_item = i.name and wo.production_item = i.item_code and wo.fg_warehouse = i.warehouse
		left join (
			select psi.sales_order_item, psi.item_code, ps.warehouse, sum(psi.stock_qty) as qty
			from `tabPacking Slip Item` psi
			inner join `tabPacking Slip` ps on ps.name = psi.parent
			where ps.docstatus = 1 and ps.status in ('In Stock', 'Rejected') and ifnull(psi.sales_order_item, '') != ''
				{package_conditions}
			group by psi.sales_order_item, psi.item_code, ps.warehouse
		) packed on packed.sales_order_item = i.name and packed.item_code = i.item_code
			and packed.warehouse = i.warehouse
		where i.skip_delivery_note = 0 and i.qty >= i.delivered_qty
			and so.docstatus = 1 and so.delivery_status = 'To Deliver' and so.skip_delivery_note = 0
		group by i.item_code, i.warehouse, i.parent
	""".format(
		work_order_planned_qty=work_order_planned_qty,
		work_order_conditions=" ".join(work_order_conditions),
		package_conditions=" ".join(package_conditions),
	), {"item_codes": item_codes, "warehouses": warehouses}, as_dict=True)

	covered_qty_map = {}
	for d in covered_rows:
		covered_qty_map.setdefault((d.item_code, d.warehouse), {})[d.sales_order] = flt(d.qty)

	return covered_qty_map


def get_work_order_item_warehouses(work_orders):
	"""Materials at their source and WIP warehouses, finished goods at WIP"""
	return frappe.db.sql("""
		select item.item_code, item.source_warehouse
		from `tabWork Order Item` item
		where item.parent in %(work_orders)s and ifnull(item.source_warehouse, '') != ''
		union
		select item.item_code, wo.wip_warehouse
		from `tabWork Order Item` item
		inner join `tabWork Order` wo on wo.name = item.parent
		where wo.name in %(work_orders)s and ifnull(wo.wip_warehouse, '') != ''
		union
		select production_item, wip_warehouse
		from `tabWork Order`
		where name in %(work_orders)s and produce_fg_in_wip_warehouse = 1 and ifnull(wip_warehouse, '') != ''
	""", {"work_orders": work_orders})


def get_packages_in_stock(item_codes=None, warehouses=None):
	"""Packages in stock for an open order or an external customer, by item and warehouse: one line for each package
	and order. Other packages are anyone's, so no figure counts them."""
	conditions = []
	if item_codes:
		conditions.append("and i.item_code in %(item_codes)s")
	if warehouses:
		conditions.append("and p.warehouse in %(warehouses)s")

	package_rows = frappe.db.sql("""
		select i.item_code, p.warehouse, p.name as packing_slip, i.sales_order, p.customer,
			ifnull(c.is_internal_customer, 0) as is_internal_customer,
			ifnull(so.docstatus = 1 and so.delivery_status = 'To Deliver', 0) as is_open_order,
			sum(i.stock_qty) as qty
		from `tabPacking Slip Item` i
		inner join `tabPacking Slip` p on p.name = i.parent
		left join `tabCustomer` c on c.name = p.customer
		left join `tabSales Order` so on so.name = i.sales_order
		where p.docstatus = 1 and p.status in ('In Stock', 'Rejected')
			and ((so.docstatus = 1 and so.delivery_status = 'To Deliver') or c.is_internal_customer = 0)
			{0}
		group by i.item_code, p.warehouse, p.name, i.sales_order
	""".format(" ".join(conditions)), {"item_codes": item_codes, "warehouses": warehouses}, as_dict=True)

	packages = {}
	for d in package_rows:
		packages.setdefault((d.item_code, d.warehouse), []).append(d)

	return packages


def get_package_qty(packages, customer=None, sales_orders=None, packing_slips=None):
	"""Packages for open orders, and the context's own: its orders' packages, its customer's packages with no
	open order and the packages given, if they are packed for an order or a customer"""
	sales_orders = sales_orders or []
	packing_slips = packing_slips or []

	out = frappe._dict({fieldname: 0 for fieldname in package_qty_fields})
	for d in packages:
		is_customer_package = bool(d.customer) and not d.is_internal_customer and not d.is_open_order
		is_own_order_package = bool(d.is_open_order) and d.sales_order in sales_orders
		is_own_package = (
			is_own_order_package
			or (is_customer_package and d.customer == customer)
			or ((d.is_open_order or is_customer_package) and d.packing_slip in packing_slips)
		)

		if d.is_open_order:
			out.packed_qty_for_open_orders += flt(d.qty)
		if is_own_order_package:
			out.own_order_packed_qty += flt(d.qty)
		if is_own_package:
			out.own_packed_qty += flt(d.qty)

	return out


def get_availability_context(item_args):
	"""From a row's item details args, or a controller's get_stock_availability_context() passed in them"""
	doctype = item_args.get("doctype")
	if not doctype or not supports_stock_availability_context(doctype):
		return frappe._dict()

	sales_order = item_args.get("name") if doctype == "Sales Order" else item_args.get("sales_order")
	return frappe._dict({
		"customer": item_args.get("customer"),
		"sales_orders": get_unique([*(item_args.get("sales_orders") or []), sales_order]),
		"packing_slips": get_unique([*(item_args.get("packing_slips") or []), item_args.get("packing_slip")]),
		"work_orders": get_unique(item_args.get("work_orders") or []),
	})


def get_unique(values):
	return list(dict.fromkeys(d for d in values if d))


def supports_stock_availability_context(doctype):
	return hasattr(get_controller(doctype), "get_stock_availability_context")
