import math

import frappe
from frappe import _
from frappe.model.meta import get_field_precision
from frappe.utils import (
	add_months,
	cint,
	create_batch,
	flt,
	get_datetime,
	get_first_day,
	get_last_day,
	getdate,
	now_datetime,
)

from erpnext.setup.doctype.item_default_rule.item_default_rule import (
	get_item_default_values,
	get_item_filter_fields,
)
from erpnext.stock.get_item_details import get_conversion_factor

FIXED_NEW = "New"
FIXED_INACTIVE = "Inactive"
MONTHS = 12

# Stock Entry purposes whose outgoing rows are demand. Transfers, receipts and subcontracting are not.
DEMAND_STOCK_ENTRY_PURPOSES = (
	"Material Issue",
	"Material Consumption for Manufacture",
	"Manufacture",
	"Repack",
)

# Demand rows: sales and deliveries (returns too), outgoing stock entries of the purposes above unless their type
# isn't demand or the entry puts the same item back in (processing), and packaging used up on Packing Slips.
# Needs the aliases of DEMAND_JOINS.
DEMAND_JOINS = """
	left join `tabStock Entry` se on sle.voucher_type = 'Stock Entry' and se.name = sle.voucher_no
	left join `tabStock Entry Type` set_type on set_type.name = se.stock_entry_type
	left join `tabPacking Slip Packaging Material` packaging on sle.voucher_type = 'Packing Slip'
		and packaging.name = sle.voucher_detail_no
"""
DEMAND_CONDITION = """(
	sle.voucher_type in ('Delivery Note', 'Sales Invoice')
	or (
		sle.voucher_type = 'Stock Entry'
		and sle.actual_qty < 0
		and se.purpose in %(demand_purposes)s
		and ifnull(set_type.not_demand, 0) = 0
		and (se.purpose not in ('Manufacture', 'Repack') or not exists (
			select 1
			from `tabStock Ledger Entry` processed
			where processed.voucher_type = 'Stock Entry'
				and processed.voucher_no = sle.voucher_no
				and processed.item_code = sle.item_code
				and processed.actual_qty > 0
				and processed.is_cancelled = 0
		))
	)
	or (
		sle.voucher_type = 'Packing Slip'
		and sle.actual_qty < 0
		and packaging.name is not null
	)
)"""

# Bin quantities that make an item part of the area: in stock, incoming or reserved
STOCK_POSITION_FIELDS = (
	"actual_qty", "ordered_qty", "indented_qty", "in_transit_qty", "planned_qty", "reserved_qty",
	"packed_qty_for_customers", "reserved_qty_for_production", "reserved_qty_for_sub_contract",
)
BIN_FIELDS = (*STOCK_POSITION_FIELDS, "projected_qty", "stock_value")

PLAN_FIELDS = (
	["item_code", "item_name", "stock_uom", "item_group", "brand", "movement_class", "reorder_area", "company", "branch",
		"reorder_policy", "picks_12m", "returned_picks_12m", "qty_12m"]
	+ [f"m{i:02}" for i in range(1, MONTHS + 1)]
	+ [f"p{i:02}" for i in range(1, MONTHS + 1)]
	+ ["forecast", "lead_time_days", "lead_time_source", "default_supplier",
		"default_supplier_name", "valuation_rate", "extra_cover_months", "min_cover_months", "safety_stock",
		"reorder_level", "max_level", "target_cover_months", "excluded_from_reordering", "calculated_on",
		"dismissed_until_movement", "dismissed_on"]
)


def recalculate_all_areas():
	"""Monthly: one background job per enabled area, so each has its own timeout and a failure stays in its area"""
	for name in frappe.get_all("Reorder Area", filters={"disabled": 0}, pluck="name"):
		frappe.enqueue(calculate_area, area=name, queue="long", timeout=3600, job_id=f"reorder_plan::{name}",
			deduplicate=True, now=frappe.flags.in_test)


def enqueue_area_calculation(area):
	frappe.enqueue(calculate_area_in_background, area=area, queue="long", timeout=3600,
		job_id=f"reorder_plan::{area}", deduplicate=True, enqueue_after_commit=True,
		now=frappe.flags.in_test)
	frappe.msgprint(_("Reorder plans for {0} will be recalculated in the background")
		.format(frappe.bold(area)), alert=True)


def enqueue_policy_calculation(policy, areas):
	frappe.enqueue(calculate_policy_in_background, policy=policy, areas=areas, queue="long", timeout=3600,
		job_id=f"reorder_plan_policy::{policy}", deduplicate=True, enqueue_after_commit=True,
		now=frappe.flags.in_test)
	frappe.msgprint(_("Reorder plans for {0} areas will be recalculated in the background")
		.format(len(areas)), alert=True)


def calculate_area_in_background(area):
	"""Progress goes to everyone who has the area open"""
	try:
		calculate_area(area, on_progress=lambda percent, description: publish_progress(
			"Reorder Area", area, percent, description))
	except Exception:
		publish_progress("Reorder Area", area, error=_("Recalculation failed. See the Error Log for details."))
		raise

	publish_progress("Reorder Area", area, 100, done=True)


def calculate_policy_in_background(policy, areas):
	"""The policy's areas one after another: a failure stays in its area"""
	failed = 0
	for i, area in enumerate(areas):
		def on_progress(percent, description, i=i, area=area):
			publish_progress("Reorder Area", area, percent, description)
			publish_progress("Reorder Policy", policy, flt((i + percent / 100) / len(areas) * 100, 0),
				_("Area {0} of {1}: {2}").format(i + 1, len(areas), area) + (f" – {description}" if description else ""))

		frappe.db.savepoint("reorder_policy_area")
		try:
			calculate_area(area, on_progress=on_progress)
		except Exception:
			# The area's plans stay as they were, not half written
			frappe.db.rollback(save_point="reorder_policy_area")
			frappe.log_error(title=_("Reorder plans for {0} failed").format(area), reference_doctype="Reorder Area",
				reference_name=area)
			publish_progress("Reorder Area", area, error=_("Recalculation failed. See the Error Log for details."))
			failed += 1
			continue

		publish_progress("Reorder Area", area, 100, done=True)

	if failed:
		publish_progress("Reorder Policy", policy,
			error=_("Recalculation failed for {0} of {1} areas. See the Error Log for details.").format(failed, len(areas)))
	else:
		publish_progress("Reorder Policy", policy, 100, done=True)


def publish_progress(doctype, name, percent=0, description=None, done=False, error=None):
	frappe.publish_realtime(
		"reorder_plan_progress",
		{"doctype": doctype, "name": name, "percent": percent, "description": description, "done": done,
			"error": error},
		doctype=doctype,
		docname=name,
		# Reload only once the plans are committed
		after_commit=done,
	)


def calculate_area(area, as_of_date=None, on_progress=None):
	area = frappe.get_doc("Reorder Area", area) if isinstance(area, str) else area
	policy = frappe.get_doc("Reorder Policy", area.reorder_policy)
	period = get_demand_period(as_of_date, area.demand_from)

	def progress(percent, description):
		if on_progress:
			on_progress(percent, description)

	progress(5, _("Reading demand"))
	warehouses = get_area_warehouses(area)
	if not warehouses:
		save_plans(area, [])
		return []

	item_condition = get_item_condition(area)
	demand_warehouses = get_area_demand_warehouses(area)
	demand = get_monthly_demand(demand_warehouses, period, item_condition)

	progress(15, _("Reading stock"))
	stock = get_stock(warehouses, item_condition, with_valuation_rate=True)

	# Items with demand in the year, or with stock, open orders or reservations
	item_codes = sorted(set(demand) | {item_code for item_code, d in stock.items() if has_stock_position(d)})
	if not item_codes:
		save_plans(area, [])
		return []

	progress(25, _("Reading items"))
	items = get_items_for_planning(item_codes)
	first_stocked = get_first_stocked_dates(item_codes, warehouses)
	excluded = set(item_codes) - get_reordered_items(area, item_codes)

	calculated_on = now_datetime()
	plans = []
	# Items take most of the time: 30% to 90%, reported about every 5%
	report_every = max(len(item_codes) // 12, 1)
	for i, item_code in enumerate(item_codes):
		if i % report_every == 0:
			progress(30 + flt(60 * i / len(item_codes), 0), _("Calculating {0} of {1} items").format(i, len(item_codes)))

		item = items.get(item_code)
		if not item:
			continue
		# Disabled items show only while they have a stock position, without levels
		if item.disabled and not has_stock_position(stock.get(item_code)):
			continue

		plan = calculate_item_plan(
			item=item,
			area=area,
			policy=policy,
			period=period,
			demand=demand.get(item_code),
			stock=stock.get(item_code),
			first_stocked=first_stocked.get(item_code),
			is_excluded=item_code in excluded,
		)
		plan.calculated_on = calculated_on
		plans.append(plan)

	set_supplier_names(plans)

	progress(95, _("Saving plans"))
	save_plans(area, plans, demand_warehouses)
	return plans


def set_supplier_names(plans):
	suppliers = list({d.default_supplier for d in plans if d.default_supplier})
	names = {}
	for chunk in create_batch(suppliers, 5000):
		names.update(frappe.get_all("Supplier", filters={"name": ["in", chunk]}, fields=["name", "supplier_name"],
			as_list=1))

	for d in plans:
		d.default_supplier_name = names.get(d.default_supplier)


def calculate_item_plan(item, area, policy, period, demand, stock, first_stocked, is_excluded=False):
	months = (demand.months if demand else None) or [0.0] * MONTHS
	picks = cint(demand.picks) if demand else 0

	plan = frappe._dict({
		"item_code": item.name,
		"item_name": item.item_name,
		"stock_uom": item.stock_uom,
		"item_group": item.get("item_group"),
		"brand": item.get("brand"),
		"reorder_area": area.name,
		"company": area.company,
		"branch": area.branch,
		"reorder_policy": policy.name,
		"picks_12m": picks,
		"returned_picks_12m": cint(demand.returned_picks) if demand else 0,
		"qty_12m": flt(sum(months), 6),
		"valuation_rate": get_valuation_rate(item, stock),
		"excluded_from_reordering": cint(is_excluded),
	})
	for i, qty in enumerate(months, 1):
		plan[f"m{i:02}"] = flt(qty, 6)
	for i, month_picks in enumerate((demand.month_picks if demand else None) or [0] * MONTHS, 1):
		plan[f"p{i:02}"] = cint(month_picks)

	plan.default_supplier = get_default_supplier(item, area.company)
	plan.lead_time_days, plan.lead_time_source = get_lead_time(item, plan.default_supplier, policy)
	plan.extra_cover_months = policy.get_extra_cover_months(plan.valuation_rate)
	plan.min_cover_months = flt(policy.min_cover_months)

	# Closed months the item has been stocked in this area, within the area's demand period
	life_months = max(get_months_between(period.from_date, period.to_date), 0)
	if first_stocked:
		life_months = min(max(get_months_between(first_stocked, period.to_date), 0), life_months)

	is_new = bool(first_stocked) and getdate(first_stocked) > add_months(period.to_date, -cint(policy.new_item_months))
	actual_qty = flt(stock.actual_qty) if stock else 0

	if picks <= 0 and actual_qty <= 0:
		plan.movement_class = FIXED_INACTIVE
		return set_no_levels(plan)

	if is_new and life_months < max(cint(policy.new_item_min_demand_months), 1):
		plan.movement_class = FIXED_NEW
		return set_no_levels(plan)

	# A young item is classed and forecast from its life so far, picks scaled up to 12 months
	used_months = months[:life_months]
	# Returns can make picks negative: those items class as if they had no picks
	scaled_picks = max(picks, 0) * MONTHS / len(used_months) if used_months else 0

	policy_class = policy.get_class(scaled_picks)
	plan.movement_class = policy_class.movement_class if policy_class else None
	plan.forecast = get_forecast(used_months, policy.get_forecast_weights())

	if (
		not policy_class or not cint(policy_class.propose_orders) or plan.forecast <= 0
		or item.disabled or is_excluded
	):
		return set_no_levels(plan, keep_forecast=True)

	set_levels(plan, policy, policy_class, area, pack=get_purchase_pack(item))
	return plan


def set_levels(plan, policy, policy_class, area, pack=1):
	"""Levels in whole packs of stock qty: whole stock units, or whole purchase packs smaller than a stock unit"""
	review_period_months = (cint(plan.lead_time_days) + cint(area.order_cycle_days)) / 30
	plan.safety_stock = flt(plan.forecast * flt(policy_class.safety_factor), 6)

	reorder_level = max(
		plan.forecast * review_period_months + plan.safety_stock,
		plan.forecast * flt(plan.min_cover_months),
	)
	if reorder_level < 0.5 * pack and not cint(policy_class.keep_min_reorder_level):
		# Too little demand to hold stock: order only against backorders
		plan.reorder_level = 0
		plan.max_level = 0
		plan.target_cover_months = 0
		return plan

	plan.reorder_level = flt(math.ceil(flt(reorder_level / pack, 6)) * pack, 6)
	# The cover is rounded normally, not up: rounding up adds a whole pack of an expensive item for a few days' cover
	extra_cover_packs = flt(plan.forecast * plan.extra_cover_months / pack, 0, "Commercial Rounding")
	plan.max_level = flt(plan.reorder_level + extra_cover_packs * pack, 6)
	# Max level in months of demand. 0 for a forecast shown as 0, which would give a cover of thousands of months
	shown_forecast = flt(plan.forecast, get_field_precision(frappe.get_meta("Item Reorder Plan").get_field("forecast")))
	plan.target_cover_months = flt(plan.max_level / plan.forecast, 1) if shown_forecast > 0 else 0
	return plan


def set_no_levels(plan, keep_forecast=False):
	if not keep_forecast:
		plan.forecast = 0
	plan.safety_stock = 0
	plan.reorder_level = 0
	plan.max_level = 0
	plan.target_cover_months = 0
	return plan


def get_forecast(months, weights):
	"""Weighted average of monthly qty, most recent first, after dropping the highest and lowest month"""
	months = [flt(qty) for qty in months]
	if len(months) >= 5:
		months = list(months)
		months.remove(max(months))
		months.remove(min(months))

	used = [(qty, weight) for qty, weight in zip(months, weights, strict=False) if weight]
	total_weight = sum(weight for qty, weight in used)
	if not total_weight:
		return 0

	forecast = sum(qty * weight for qty, weight in used) / total_weight
	return max(flt(forecast, 6), 0)


def get_lead_time(item, default_supplier, policy):
	if cint(item.lead_time_days) > 0:
		return cint(item.lead_time_days), "Item"

	if (item.default_material_request_type or "Purchase") == "Purchase" and default_supplier:
		supplier_lead_time = cint(get_supplier_lead_times().get(default_supplier))
		if supplier_lead_time > 0:
			return supplier_lead_time, "Supplier"

	return cint(policy.default_lead_time_days), "Policy"


def get_default_supplier(item, company):
	"""The Item's own default supplier, else its Item Default Rules', as transactions pick it"""
	if item.get("default_supplier"):
		return item.default_supplier

	# Matching rules costs time per item: skip it when no rule sets a supplier
	if not has_default_supplier_rules():
		return None

	item_filters = {f: item.get(f) for f in get_item_filter_fields() if item.get(f)}
	item_filters["name"] = item.name
	return get_item_default_values(item_filters, {"company": company}, fieldname="default_supplier").get("default_supplier")


def has_default_supplier_rules():
	return frappe.local_cache("reorder_default_supplier_rules", "exists",
		lambda: bool(frappe.db.exists("Item Default Rule", {"default_supplier": ["is", "set"]})))


def get_supplier_lead_times():
	def generator():
		return dict(frappe.get_all("Supplier", filters={"lead_time_days": [">", 0]}, fields=["name", "lead_time_days"],
			as_list=1))

	return frappe.local_cache("reorder_supplier_lead_times", "all", generator)


def get_valuation_rate(item, stock):
	if stock and flt(stock.actual_qty) > 0 and flt(stock.stock_value) > 0:
		return flt(stock.stock_value / stock.actual_qty, 6)
	if stock and flt(stock.valuation_rate) > 0:
		return flt(stock.valuation_rate, 6)
	return flt(item.valuation_rate, 6)


def get_demand_period(as_of_date=None, demand_from=None):
	"""The last 12 closed months before as_of_date, from the first whole month on or after demand_from"""
	to_date = get_last_day(add_months(getdate(as_of_date), -1))
	from_date = get_first_day(add_months(to_date, -(MONTHS - 1)))
	if demand_from:
		demand_from = getdate(demand_from)
		first_whole_month = demand_from if demand_from.day == 1 else get_first_day(add_months(demand_from, 1))
		from_date = max(from_date, first_whole_month)

	return frappe._dict(from_date=from_date, to_date=to_date)


def get_months_between(from_date, to_date):
	"""Months from from_date's month to to_date's month, both included"""
	from_date, to_date = getdate(from_date), getdate(to_date)
	return (to_date.year - from_date.year) * 12 + to_date.month - from_date.month + 1


def get_area_warehouses(area, stock_types=("Available",)):
	"""Leaf warehouses of these stock types in the planning warehouse, less the excluded ones"""
	planning = frappe.db.get_value("Warehouse", area.planning_warehouse, ["lft", "rgt"], as_dict=1)

	excluded = []
	for d in area.excluded_warehouses:
		bounds = frappe.db.get_value("Warehouse", d.warehouse, ["lft", "rgt"], as_dict=1)
		if bounds:
			excluded.append(bounds)

	warehouses = frappe.db.sql("""
		select name, lft, rgt
		from `tabWarehouse`
		where lft >= %s and rgt <= %s and is_group = 0 and stock_type in %s
	""", (planning.lft, planning.rgt, stock_types), as_dict=1)

	return [
		w.name for w in warehouses
		if not any(w.lft >= e.lft and w.rgt <= e.rgt for e in excluded)
	]


def get_area_demand_warehouses(area):
	"""Also In Progress warehouses: material transferred there is consumed there"""
	return get_area_warehouses(area, ("Available", "In Progress"))


def get_item_condition(area):
	"""SQL condition on `item_code` for stock items matching the area's Items to Plan, disabled ones included"""
	filters = [["Item", "is_stock_item", "=", 1], ["Item", "has_variants", "=", 0]]
	filters += area.get_item_filters()

	query = frappe.get_all("Item", filters=filters, fields=["`tabItem`.`name`"], order_by=None, run=0)
	# Callers pass parameters with the query: a % in a filter value would be read as one
	return f"item_code in ({query.replace('%', '%%')})"


def get_reordered_items(area, item_codes):
	filters = area.get_item_filters("reorder_item_filters")
	if not filters:
		return set(item_codes)

	matching = set()
	for chunk in create_batch(item_codes, 5000):
		matching.update(frappe.get_all("Item", filters=[*filters, ["Item", "name", "in", chunk]], pluck="name"))
	return matching


# 1 for a return of all its delivery took of the item, else 0. Reads a row of the picks subquery.
WHOLE_RETURN = """(
	pick.actual_qty > 0 and (
		ifnull(pick.return_against, '') = ''
		or pick.actual_qty >= ifnull((
			select -sum(delivery.actual_qty)
			from `tabStock Ledger Entry` delivery
			where delivery.voucher_type = pick.voucher_type
				and delivery.voucher_no = pick.return_against
				and delivery.item_code = pick.item_code
				and delivery.is_cancelled = 0
				and delivery.actual_qty < 0
		), 0)
	)
)"""


def get_monthly_demand(warehouses, period, item_condition):
	"""Picks and qty per item, in total and per closed month. A pick is one request for an item on one day. A return
	of all its delivery took is a negative pick, also counted as a returned pick; a partial return takes none off, and
	one not made against a delivery always does."""
	rows = frappe.db.sql(f"""
		select pick.item_code, pick.month_index,
			sum(if(pick.actual_qty < 0, 1, 0)) - sum({WHOLE_RETURN}) as picks,
			sum({WHOLE_RETURN}) as returned_picks,
			-sum(pick.actual_qty) as qty
		from (
			select sle.item_code,
				period_diff(%(to_period)s, date_format(sle.posting_date, '%%Y%%m')) as month_index,
				max(sle.voucher_type) as voucher_type,
				max(coalesce(dn.return_against, si.return_against)) as return_against,
				sum(sle.actual_qty) as actual_qty
			from `tabStock Ledger Entry` sle
			{DEMAND_JOINS}
			left join `tabDelivery Note` dn on sle.voucher_type = 'Delivery Note' and dn.name = sle.voucher_no
			left join `tabSales Invoice` si on sle.voucher_type = 'Sales Invoice' and si.name = sle.voucher_no
			where sle.is_cancelled = 0
				and sle.posting_date between %(from_date)s and %(to_date)s
				and sle.warehouse in %(warehouses)s
				and sle.{item_condition}
				and {DEMAND_CONDITION}
			group by sle.item_code, sle.posting_date, {get_pick_request()}
		) pick
		group by pick.item_code, pick.month_index
	""", {
		"to_period": getdate(period.to_date).strftime("%Y%m"),
		"from_date": period.from_date,
		"to_date": period.to_date,
		"warehouses": warehouses,
		"demand_purposes": DEMAND_STOCK_ENTRY_PURPOSES,
	}, as_dict=1)

	demand = {}
	for d in rows:
		item_demand = demand.setdefault(d.item_code, frappe._dict(picks=0, returned_picks=0, months=[0.0] * MONTHS,
			month_picks=[0] * MONTHS))
		item_demand.picks += cint(d.picks)
		item_demand.returned_picks += cint(d.returned_picks)
		item_demand.months[cint(d.month_index)] += flt(d.qty)
		item_demand.month_picks[cint(d.month_index)] += cint(d.picks)

	return demand


def get_pick_request():
	"""SQL for a demand row's request: a Stock Entry field from the `reorder_pick_fields` hook, else the work order or
	the document"""
	stock_entry_meta = frappe.get_meta("Stock Entry")
	order_fields = [f for f in frappe.get_hooks("reorder_pick_fields") if stock_entry_meta.has_field(f)]

	requests = [f"concat('{fieldname}:', nullif(se.`{fieldname}`, ''))" for fieldname in order_fields]
	requests += [
		"concat('Work Order:', nullif(se.work_order, ''))",
		"concat(sle.voucher_type, ':', sle.voucher_no)",
	]
	return f"coalesce({', '.join(requests)})"


def get_last_demand_times(item_codes, warehouses):
	"""When each item was last taken out as demand in these warehouses. Returns don't count."""
	if not item_codes or not warehouses:
		return {}

	return dict(frappe.db.sql(f"""
		select sle.item_code, max(timestamp(sle.posting_date, sle.posting_time))
		from `tabStock Ledger Entry` sle
		{DEMAND_JOINS}
		where sle.is_cancelled = 0
			and sle.item_code in %(item_codes)s
			and sle.warehouse in %(warehouses)s
			and sle.actual_qty < 0
			and {DEMAND_CONDITION}
		group by sle.item_code
	""", {
		"item_codes": item_codes,
		"warehouses": warehouses,
		"demand_purposes": DEMAND_STOCK_ENTRY_PURPOSES,
	}))


def get_lapsed_dismissals(plans, warehouses):
	"""Items of dismissed plans taken out as demand again since their dismissal: the dismissal no longer applies"""
	dismissed = [d for d in plans if cint(d.dismissed_until_movement)]
	last_demand = get_last_demand_times([d.item_code for d in dismissed], warehouses)

	return {
		d.item_code for d in dismissed
		if last_demand.get(d.item_code) and d.dismissed_on
		and get_datetime(last_demand[d.item_code]) > get_datetime(d.dismissed_on)
	}


def get_stock(warehouses, item_condition, values=None, with_valuation_rate=False):
	"""Bin quantities summed over the warehouses, by item code. The valuation rate only when asked for."""
	rate_field = ", max(valuation_rate) as valuation_rate" if with_valuation_rate else ""
	rows = frappe.db.sql(f"""
		select item_code, {", ".join(f"sum({f}) as {f}" for f in BIN_FIELDS)}{rate_field}
		from `tabBin`
		where warehouse in %(warehouses)s
			and {item_condition}
		group by item_code
	""", {**(values or {}), "warehouses": warehouses}, as_dict=1)

	return {d.item_code: d for d in rows}


def has_stock_position(stock):
	"""In stock (or below 0), ordered, requested, reserved or planned in the area"""
	return bool(stock) and any(flt(stock.get(f)) for f in STOCK_POSITION_FIELDS)


def get_items_for_planning(item_codes):
	fields = {
		"name", "item_name", "stock_uom", "purchase_uom", "valuation_rate", "lead_time_days",
		"default_material_request_type", "default_supplier", "disabled",
	}
	fields.update(get_item_filter_fields())
	fields.discard("item_code")

	meta = frappe.get_meta("Item")
	fields = [f for f in fields if f == "name" or meta.has_field(f)]

	items = {}
	for chunk in create_batch(item_codes, 5000):
		for d in frappe.get_all("Item", filters={"name": ["in", chunk]}, fields=fields):
			items[d.name] = d
	return items


def get_purchase_pack(item):
	"""The purchase UOM in stock qty when it's smaller than a stock unit (a 0.5 Litre Can), else 1. A stock unit can
	be fractional, a pack can't, whatever its UOM's Must be Whole Number says. Bigger packs don't limit the levels:
	the proposal rounds orders to them instead."""
	if not item.get("purchase_uom") or item.purchase_uom == item.stock_uom:
		return 1

	pack = flt(get_conversion_factor(item.name, item.purchase_uom).conversion_factor)
	return pack if 0 < pack < 1 else 1


def get_first_stocked_dates(item_codes, warehouses):
	dates = {}
	for chunk in create_batch(item_codes, 5000):
		for item_code, first_date in frappe.db.sql("""
			select item_code, min(posting_date)
			from `tabStock Ledger Entry`
			where is_cancelled = 0 and item_code in %s and warehouse in %s
			group by item_code
		""", (chunk, warehouses)):
			dates[item_code] = first_date
	return dates


def save_plans(area, plans, demand_warehouses=None):
	"""Plans keep their name, creation and dismissal; dismissals that lapsed (demand since) are cleared"""
	from pypika.terms import Values

	existing = {
		d.item_code: d for d in frappe.get_all("Item Reorder Plan",
			filters={"reorder_area": area.name},
			fields=["name", "item_code", "dismissed_until_movement", "dismissed_on"])
	}
	lapsed = get_lapsed_dismissals(list(existing.values()), demand_warehouses) if demand_warehouses else set()

	meta = frappe.get_meta("Item Reorder Plan")
	numeric_fields = {f for f in PLAN_FIELDS if meta.get_field(f).fieldtype in ("Int", "Float", "Currency", "Check")}

	now = now_datetime()
	user = frappe.session.user
	values = []
	for plan in plans:
		previous = existing.get(plan.item_code)
		name = previous.name if previous else frappe.generate_hash(length=10)
		if previous and previous.item_code not in lapsed:
			plan.dismissed_until_movement = previous.dismissed_until_movement
			plan.dismissed_on = previous.dismissed_on

		values.append([name, now, now, user, user] + [
			plan.get(f) or 0 if f in numeric_fields else plan.get(f)
			for f in PLAN_FIELDS
		])

	table = frappe.qb.DocType("Item Reorder Plan")
	update_fields = ["modified", "modified_by", *PLAN_FIELDS]
	for chunk in create_batch(values, 5000):
		query = frappe.qb.into(table).columns(["name", "creation", "modified", "owner", "modified_by", *PLAN_FIELDS])
		query = query.insert(*chunk)
		if frappe.db.db_type == "postgres":
			query = query.on_conflict(table.name)
		for field in update_fields:
			if frappe.db.db_type == "postgres":
				query = query.do_update(table[field])
			else:
				query = query.on_duplicate_key_update(table[field], Values(field))
		query.run()

	planned = {plan.item_code for plan in plans}
	stale = [d.name for item_code, d in existing.items() if item_code not in planned]
	for chunk in create_batch(stale, 5000):
		frappe.db.delete("Item Reorder Plan", {"name": ["in", chunk]})
