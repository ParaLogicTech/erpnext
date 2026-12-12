# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json

import frappe
from crm.crm.utils import get_primary_address
from frappe import _
from frappe.utils import add_days, ceil, cint, create_batch, flt, get_link_to_form, getdate, now_datetime, nowdate

import erpnext
from erpnext.accounts.party import render_address
from erpnext.permissions import check_form_permission
from erpnext.setup.doctype.item_group.item_group import get_item_group_subtree
from erpnext.stock.doctype.item_reorder_plan.reorder_planning import (
	BIN_FIELDS,
	get_area_warehouses,
	get_default_supplier,
	get_items_for_planning,
	get_lapsed_dismissals,
	get_lead_time,
)
from erpnext.stock.doctype.item_reorder_plan.reorder_status import get_area_stock, get_class_colors, set_status
from erpnext.stock.get_item_details import get_conversion_factor
from erpnext.utilities.transaction_base import TransactionBase

# Request types made into submitted Material Requests. A transfer stays draft for the user to pick the source warehouse.
SUBMITTED_REQUEST_TYPES = ("Purchase", "Manufacture")

PLAN_ROW_FIELDS = ("movement_class", "reorder_level", "max_level", "forecast", "lead_time_days")


class ReorderProposal(TransactionBase):
	def onload(self):
		# As on transactions: a draft shows today's area details, stock, levels and rates without being saved
		if self.docstatus == 0:
			self.set_missing_values()
			self.calculate_totals()

		self.set_onload("class_colors", get_class_colors())

	def before_print(self, print_settings=None):
		# As on transactions, for print formats that show the company's address
		self.company_address_doc = erpnext.get_company_address_doc(self)
		self.receiving_warehouse_name = frappe.get_cached_value("Warehouse", self.receiving_warehouse, "warehouse_name")
		self.receiving_address_display = render_address(get_primary_address("Warehouse", self.receiving_warehouse))

	def validate(self):
		self.validate_reorder_area()
		self.set_missing_values()
		self.validate_items()
		self.validate_uom_is_integer("uom", "qty")
		self.validate_uom_is_convertible()
		self.calculate_totals()
		self.validate_one_draft_per_area()
		self.set_title()

	def before_submit(self):
		self.warn_items_already_covered()

	def on_submit(self):
		self.make_material_requests()
		self.update_dismissed_plans()

	def on_cancel(self):
		self.delete_draft_material_requests()
		self.update_dismissed_plans()

	def validate_reorder_area(self):
		if not self.reorder_area:
			frappe.throw(_("Please select a Reorder Area"))

		if frappe.get_cached_value("Reorder Area", self.reorder_area, "disabled"):
			frappe.throw(_("Reorder Area {0} is disabled").format(frappe.bold(self.reorder_area)))

	def set_missing_values(self):
		"""The area's details, and each row's plan, levels, live stock and rate. Quantities, types and UOMs the user
		chose are kept."""
		area = frappe.get_cached_value("Reorder Area", self.reorder_area,
			["company", "branch", "receiving_warehouse"], as_dict=1)
		self.update(area)

		rows = [d for d in self.items if d.item_code]
		details = get_proposal_items_details(self, rows)
		for d in rows:
			d.update(details[d.item_code])

	def validate_items(self):
		items = {d.name: d for d in frappe.get_all("Item",
			filters={"name": ["in", list({d.item_code for d in self.items if d.item_code})]},
			fields=["name", "disabled", "default_material_request_type"])}

		seen = set()
		for d in self.items:
			if d.item_code in seen:
				frappe.throw(_("Row #{0}: Item {1} is listed more than once").format(d.idx, frappe.bold(d.item_code)))
			seen.add(d.item_code)

			item = items.get(d.item_code) or {}
			if item.get("default_material_request_type") == "Customer Provided":
				frappe.throw(_("Row #{0}: Item {1} is provided by the customer and isn't ordered").format(
					d.idx, frappe.bold(d.item_code),
				))
			if item.get("disabled"):
				frappe.throw(_("Row #{0}: Item {1} is disabled and isn't ordered").format(d.idx, frappe.bold(d.item_code)))

			if cint(d.dismiss) and not d.item_reorder_plan:
				frappe.throw(_("Row #{0}: Item {1} has no reorder plan in this area to dismiss").format(
					d.idx, frappe.bold(d.item_code),
				))

	def calculate_totals(self):
		for d in self.items:
			d.suggested_qty = flt(d.suggested_qty, d.precision("suggested_qty"))
			d.qty = flt(d.qty, d.precision("qty"))
			d.stock_qty = flt(flt(d.qty) * flt(d.conversion_factor), d.precision("stock_qty"))
			d.amount = flt(flt(d.qty) * flt(d.rate), d.precision("amount"))

		self.total_value = flt(sum(d.amount for d in self.items if not cint(d.dismiss)), self.precision("total_value"))

	def validate_one_draft_per_area(self):
		"""The area's draft is refreshed by Get Items rather than started again, so nothing is proposed twice"""
		if self.docstatus != 0:
			return

		other_draft = frappe.db.get_value("Reorder Proposal",
			{"reorder_area": self.reorder_area, "docstatus": 0, "name": ["!=", self.name or ""]})
		if other_draft:
			frappe.throw(_("{0} is already the draft proposal for {1}: use it, or submit or delete it first").format(
				get_link_to_form(self.doctype, other_draft), frappe.bold(self.reorder_area),
			))

	def set_title(self):
		"""The area and any Items Filter, e.g. "Main Store: Fast", so proposals for one area can be told apart"""
		filters = [d for d in (self.movement_class, self.item_group, self.brand) if d]
		self.title = f"{self.reorder_area}: {', '.join(filters)}" if filters else self.reorder_area

	def warn_items_already_covered(self):
		"""Ordered by another proposal or Material Request since the rows were filled: their suggested qty is now 0"""
		covered = [
			d.item_code for d in self.items
			if not cint(d.dismiss) and flt(d.qty) > 0 and d.item_reorder_plan and flt(d.suggested_qty) <= 0
		]
		if covered:
			frappe.msgprint(_("These items no longer need ordering, but are ordered anyway:") + get_items_list(covered),
				title=_("Items Already Covered"), indicator="orange")

	def make_material_requests(self):
		"""One Material Request per request type, for the rows to order"""
		rows_by_type = {}
		for d in self.items:
			if cint(d.dismiss) or flt(d.qty) <= 0:
				continue
			rows_by_type.setdefault(d.material_request_type, []).append(d)

		material_requests = [self.make_material_request(request_type, rows) for request_type, rows in rows_by_type.items()]
		if material_requests:
			frappe.msgprint(_("Material Requests created: {0}").format(
				", ".join(get_link_to_form("Material Request", mr.name) for mr in material_requests),
			), alert=True)

	def make_material_request(self, request_type, rows):
		mr = frappe.new_doc("Material Request")
		mr.update({
			"company": self.company,
			"branch": self.branch,
			"transaction_date": nowdate(),
			"material_request_type": request_type,
			"set_warehouse": self.receiving_warehouse,
			"reorder_proposal": self.name,
			"remarks": self.remarks,
		})

		for d in rows:
			mr.append("items", {
				"item_code": d.item_code,
				"qty": d.qty,
				"uom": d.uom,
				"conversion_factor": d.conversion_factor,
				"warehouse": self.receiving_warehouse,
				"schedule_date": add_days(nowdate(), cint(d.lead_time_days)),
				"reorder_proposal_item": d.name,
			})

		mr.schedule_date = max(getdate(d.schedule_date) for d in mr.items)
		try:
			# Submitted in the same save as the insert: validating a long request twice takes long
			if request_type in SUBMITTED_REQUEST_TYPES:
				mr.submit()
			else:
				mr.insert()
		except frappe.ValidationError as e:
			# Its own message alone reads as if the proposal were missing something
			message = frappe.local.message_log.pop()["message"] if frappe.local.message_log else str(e)
			frappe.throw(_("Couldn't create the {0} Material Request: {1}").format(_(request_type), message),
				exc=type(e))

		return mr

	def update_dismissed_plans(self):
		"""Dismissed rows: their plans are dismissed on submit and restored on cancel. Ordered rows: a dismissal left on
		their plan no longer applies, so it's cleared on submit, kept on the row and put back on cancel."""
		submitted = self.docstatus == 1
		plans = {d.name: d for d in frappe.get_all("Item Reorder Plan",
			filters={"name": ["in", [d.item_reorder_plan for d in self.items if d.item_reorder_plan]]},
			fields=["name", "dismissed_until_movement", "dismissed_on"])}

		for d in self.items:
			plan = plans.get(d.item_reorder_plan)
			if not plan:
				continue

			if cint(d.dismiss):
				frappe.db.set_value("Item Reorder Plan", plan.name, {
					"dismissed_until_movement": cint(submitted),
					"dismissed_on": now_datetime() if submitted else None,
				})
			elif submitted and flt(d.qty) > 0 and cint(plan.dismissed_until_movement):
				d.db_set("cleared_dismissed_on", plan.dismissed_on)
				frappe.db.set_value("Item Reorder Plan", plan.name, {"dismissed_until_movement": 0, "dismissed_on": None})
			elif not submitted and d.cleared_dismissed_on and not cint(plan.dismissed_until_movement):
				# Unless dismissed again since. A dismissal with demand after it lapses as before.
				frappe.db.set_value("Item Reorder Plan", plan.name,
					{"dismissed_until_movement": 1, "dismissed_on": d.cleared_dismissed_on})

	def delete_draft_material_requests(self):
		"""Draft requests this proposal made (transfers waiting for a source) go with it; submitted ones must be
		cancelled first, as frappe's link check requires"""
		drafts = frappe.get_all("Material Request", filters={"reorder_proposal": self.name, "docstatus": 0}, pluck="name")
		for name in drafts:
			# Undoing what submitting this proposal did: the user's right to cancel it covers it
			frappe.delete_doc("Material Request", name, ignore_permissions=True)

	@frappe.whitelist()
	def get_items(self):
		"""Refresh the rows with the area's items to order: rows the buyer touched are kept, untouched rows no longer
		needing an order go, new items are added. Saves nothing: the buyer reviews the rows first."""
		check_form_permission(self.doctype)
		self.validate_reorder_area()

		plans = self.get_plans_to_order()
		dismissed = self.get_dismissed_plans(plans)
		dismissed_items = {d.item_code for d in dismissed}
		# Draft requests (transfers waiting for a source) aren't in projected qty yet
		in_draft_requests = get_items_in_draft_requests(self.reorder_area, [d.item_code for d in plans])
		# Items the area doesn't stock, ordered only for customers: when asked for
		backorders = [] if cint(self.include_backorders) else [d.item_code for d in plans if d.reorder_status == "Backorder"]
		left_out = dismissed_items | set(in_draft_requests) | set(backorders)
		to_order = {d.item_code for d in plans if d.item_code not in left_out}

		existing = {d.item_code for d in self.items if d.item_code}
		dropped = [d.item_code for d in self.items if d.item_code and d.item_code not in to_order and not is_touched(d)]
		# Rows without an item go too, e.g. the empty row a new form starts with: saving would fail on them
		self.set("items", [d for d in self.items if d.item_code and d.item_code not in dropped])

		added = [item_code for item_code in sorted(to_order) if item_code not in existing]
		for item_code in added:
			self.append("items", {"item_code": item_code})

		# Kept rows still carry their old numbers, with gaps where rows were dropped
		for i, d in enumerate(self.items):
			d.idx = i + 1

		# Fresh numbers for every row; a new qty only where the buyer hasn't changed it
		details = get_proposal_items_details(self, self.items)
		for d in self.items:
			keep_qty = d.item_code not in added and is_touched(d)
			d.update({k: v for k, v in details[d.item_code].items() if not (k == "uom" and keep_qty)})
			if not keep_qty:
				d.qty = d.proposed_qty = get_order_qty(d)

		self.calculate_totals()
		# On a refresh, what changed; on a new draft the rows speak for themselves
		self.show_get_items_summary(added if existing else [], dropped, dismissed, in_draft_requests, backorders)

	def show_get_items_summary(self, added, dropped, dismissed, in_draft_requests, backorders):
		"""One line of counts: the rows show what was added, Item Reorder Status shows the rest"""
		parts = []
		if added:
			parts.append(_("{0} added").format(len(added)))
		if dropped:
			parts.append(_("{0} removed").format(len(dropped)))

		left_out = []
		if dismissed:
			left_out.append(_("{0} dismissed").format(len(dismissed)))
		if in_draft_requests:
			left_out.append(_("{0} in draft Material Requests").format(len(in_draft_requests)))
		if backorders:
			left_out.append(_("{0} backordered").format(len(backorders)))
		if left_out:
			parts.append(_("left out: {0}").format(", ".join(left_out)))

		if parts:
			frappe.msgprint(" · ".join(parts), alert=True, indicator="blue")
		elif not self.items:
			frappe.msgprint(_("No items to order in {0}").format(frappe.bold(self.reorder_area)))

	def get_plans_to_order(self):
		# Item group and brand as stored on the plans, as in Item Reorder Status: Item keeps them current
		filters = {"reorder_area": self.reorder_area}
		if self.movement_class:
			filters["movement_class"] = self.movement_class
		if self.item_group:
			filters["item_group"] = ["in", get_item_group_subtree(self.item_group)]
		if self.brand:
			filters["brand"] = self.brand

		plans = frappe.get_list("Item Reorder Plan", filters=filters,
			fields=["name", "item_code", "reorder_area", "reorder_level", "max_level", "movement_class",
				"dismissed_until_movement", "dismissed_on"],
			order_by="item_code")

		stock = get_area_stock(plans)
		# Customer provided items are requested from the customer, and disabled items aren't ordered
		not_ordered = set(frappe.get_all("Item", filters={"name": ["in", [d.item_code for d in plans] or [""]]},
			or_filters={"default_material_request_type": "Customer Provided", "disabled": 1}, pluck="name"))

		out = []
		for plan in plans:
			if plan.item_code in not_ordered:
				continue

			row = frappe._dict(plan)
			row.update(stock.get((plan.reorder_area, plan.item_code)) or {f: 0 for f in BIN_FIELDS})
			set_status(row)
			if row.suggested_qty > 0:
				plan.reorder_status = row.status
				out.append(plan)

		return out

	def get_dismissed_plans(self, plans):
		"""Dismissed items stay out until they're taken out for a sale or issue again"""
		area = frappe.get_cached_doc("Reorder Area", self.reorder_area)
		lapsed = get_lapsed_dismissals(plans, get_area_warehouses(area))
		return [d for d in plans if cint(d.dismissed_until_movement) and d.item_code not in lapsed]


@frappe.whitelist()
def get_item_details_for_form(
	proposal: str | dict,
	item_code: str,
	material_request_type: str | None = None,
	uom: str | None = None,
) -> dict:
	"""A row's details when an item or UOM is changed by hand"""
	check_form_permission("Reorder Proposal")

	proposal = frappe._dict(json.loads(proposal) if isinstance(proposal, str) else proposal)
	if not proposal.reorder_area:
		frappe.throw(_("Please select a Reorder Area first"))
	frappe.has_permission("Reorder Area", "read", proposal.reorder_area, throw=True)

	row = frappe._dict(item_code=item_code, material_request_type=material_request_type, uom=uom)
	details = get_proposal_items_details(proposal, [row])[item_code]
	details.qty = get_order_qty(details)
	return details


def get_proposal_items_details(proposal, rows):
	"""Plan, levels, live stock and rate of the rows' items in the proposal's area, keyed by item code. A row's
	request type and UOM are kept when set. Plans are read as the area's: the user can already see the area."""
	if not rows:
		return {}

	area = frappe.get_cached_doc("Reorder Area", proposal.reorder_area)
	item_codes = list({d.item_code for d in rows})

	items = get_items_for_planning(item_codes)
	min_order_qtys = dict(frappe.get_all("Item", filters={"name": ["in", item_codes]}, fields=["name", "min_order_qty"],
		as_list=1))
	plans = {d.item_code: d for d in frappe.get_all("Item Reorder Plan",
		filters={"reorder_area": area.name, "item_code": ["in", item_codes]},
		fields=["name", "item_code", "valuation_rate", *PLAN_ROW_FIELDS])}
	stock = get_area_stock([frappe._dict(reorder_area=area.name, item_code=item_code) for item_code in item_codes])
	receiving_rates = get_receiving_valuation_rates(area.receiving_warehouse, item_codes)
	other_areas_qty = get_available_in_other_areas(area, item_codes)
	policy = frappe.get_cached_doc("Reorder Policy", area.reorder_policy)

	out = {}
	for row in rows:
		item = items.get(row.item_code)
		if not item:
			frappe.throw(_("Item {0} not found").format(frappe.bold(row.item_code)))

		out[row.item_code] = get_row_details(
			row,
			item,
			plans.get(row.item_code),
			stock.get((area.name, row.item_code)) or {},
			area,
			policy,
			receiving_rate=flt(receiving_rates.get(row.item_code)),
			available_in_other_areas=flt(other_areas_qty.get(row.item_code)),
			min_order_qty=flt(min_order_qtys.get(row.item_code)),
		)

	return out


def get_row_details(row, item, plan, stock, area, policy, receiving_rate, available_in_other_areas, min_order_qty):
	"""One row's details from what get_proposal_items_details loaded for all rows"""
	material_request_type = row.material_request_type or item.default_material_request_type or "Purchase"
	details = frappe._dict({
		"item_name": item.item_name,
		"stock_uom": item.stock_uom,
		"material_request_type": material_request_type,
		"min_order_qty": min_order_qty,
		"available_in_other_areas": available_in_other_areas,
	})

	if plan:
		details.item_reorder_plan = plan.name
		details.update({f: plan.get(f) for f in PLAN_ROW_FIELDS})
	else:
		# Added by hand without a plan: no levels, and the lead time as a plan would have it
		details.item_reorder_plan = None
		details.update({f: 0 for f in PLAN_ROW_FIELDS})
		details.movement_class = None
		details.lead_time_days = get_lead_time(item, get_default_supplier(item, area.company), policy)[0]

	# Cost at the receiving warehouse, else the area's when the plan was made, else the item's
	valuation_rate = receiving_rate or flt(plan.valuation_rate if plan else 0) or flt(item.valuation_rate)

	# Status and suggested qty as in Item Reorder Status, from live stock
	details.reserved_qty = flt(stock.get("reserved_qty"))
	details.projected_qty = flt(stock.get("projected_qty"))
	status = frappe._dict(details, actual_qty=flt(stock.get("actual_qty")), valuation_rate=valuation_rate)
	set_status(status)
	details.reorder_status = status.status
	details.suggested_qty = status.suggested_qty

	purchase_uom = item.purchase_uom if material_request_type == "Purchase" else None
	details.uom = row.uom or purchase_uom or item.stock_uom
	details.conversion_factor = (
		1 if details.uom == item.stock_uom else get_conversion_factor(row.item_code, details.uom).conversion_factor
	)
	details.rate = flt(valuation_rate * flt(details.conversion_factor))

	return details


def get_order_qty(details):
	"""The order qty Get Items fills in: the suggested qty (in the stock UOM) in the order UOM, at least the minimum
	order qty, in whole units where the UOM must be whole or is a pack smaller than a stock unit (a 0.5 Litre Can
	can't be split, whatever its UOM says)"""
	stock_qty = flt(details.suggested_qty)
	if stock_qty <= 0:
		return 0

	stock_qty = max(stock_qty, flt(details.min_order_qty))
	conversion_factor = flt(details.conversion_factor) or 1
	qty = stock_qty / conversion_factor
	if conversion_factor < 1 or frappe.get_cached_value("UOM", details.uom, "must_be_whole_number"):
		qty = ceil(flt(qty, 6))
	return flt(qty, 6)


def get_receiving_valuation_rates(warehouse, item_codes):
	rates = {}
	for chunk in create_batch(item_codes, 5000):
		rates.update(frappe.get_all("Bin", filters={"warehouse": warehouse, "item_code": ["in", chunk]},
			fields=["item_code", "valuation_rate"], as_list=1))
	return dict(rates)


def get_available_in_other_areas(area, item_codes):
	"""Stock on hand in the company's other enabled areas, outside this area's own warehouses"""
	other_warehouses = set()
	for name in frappe.get_all("Reorder Area", filters={"company": area.company, "disabled": 0, "name": ["!=", area.name]},
		pluck="name",
	):
		other_warehouses.update(get_area_warehouses(frappe.get_cached_doc("Reorder Area", name)))

	other_warehouses -= set(get_area_warehouses(area))
	if not other_warehouses:
		return {}

	qty = {}
	for chunk in create_batch(item_codes, 5000):
		qty.update(frappe.db.sql("""
			select item_code, sum(actual_qty)
			from `tabBin`
			where warehouse in %s and item_code in %s
			group by item_code
		""", (list(other_warehouses), chunk)))
	return qty


def is_touched(row):
	"""Added by hand, or changed by the buyer: a refresh keeps the row as it is"""
	return (
		not flt(row.proposed_qty)
		or flt(row.qty) != flt(row.proposed_qty)
		or cint(row.dismiss)
		or row.material_request_type != (
			frappe.get_cached_value("Item", row.item_code, "default_material_request_type") or "Purchase"
		)
	)


def get_items_list(item_codes, notes=None):
	"""Item codes as a list: code, name and an optional note per item"""
	notes = notes or {}
	item_names = dict(frappe.get_all("Item", filters={"name": ["in", item_codes]}, fields=["name", "item_name"],
		as_list=1))

	rows = "".join(
		"<li>{0}: {1}{2}</li>".format(
			frappe.bold(item_code),
			frappe.utils.escape_html(item_names.get(item_code) or ""),
			f" ({notes[item_code]})" if notes.get(item_code) else "",
		)
		for item_code in item_codes
	)
	return f"<ul>{rows}</ul>"


def get_items_in_draft_requests(reorder_area, item_codes):
	"""{item_code: material_request} for items in draft Material Requests from the area's proposals"""
	if not item_codes:
		return {}

	return dict(frappe.db.sql("""
		select mr_item.item_code, min(mr.name)
		from `tabMaterial Request Item` mr_item
		inner join `tabMaterial Request` mr on mr.name = mr_item.parent
		inner join `tabReorder Proposal` proposal on proposal.name = mr.reorder_proposal
		where mr.docstatus = 0
			and proposal.reorder_area = %(reorder_area)s
			and mr_item.item_code in %(item_codes)s
		group by mr_item.item_code
	""", {"reorder_area": reorder_area, "item_codes": item_codes}))
