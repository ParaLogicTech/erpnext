# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import math

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt


class ReorderPolicy(Document):
	def validate(self):
		self.validate_classes()
		self.validate_coverage()
		self.validate_forecast_weights()

	def validate_classes(self):
		seen_classes = set()
		seen_min_picks = set()
		for d in self.classes:
			if d.movement_class in seen_classes:
				frappe.throw(_("Row #{0}: Movement Class {1} is set more than once")
					.format(d.idx, frappe.bold(d.movement_class)))
			if frappe.get_cached_value("Item Movement Class", d.movement_class, "is_system_generated"):
				frappe.throw(_("Row #{0}: Movement Class {1} is assigned by the system and can't be used in a policy")
					.format(d.idx, frappe.bold(d.movement_class)))
			if cint(d.min_picks) < 0:
				frappe.throw(_("Row #{0}: Min Picks can't be negative").format(d.idx))
			if cint(d.min_picks) in seen_min_picks:
				frappe.throw(_("Row #{0}: Another class already starts at {1} picks").format(d.idx, cint(d.min_picks)))
			if flt(d.safety_factor) < 0:
				frappe.throw(_("Row #{0}: Safety Factor can't be negative").format(d.idx))
			if flt(d.min_cover_months) < 0 or flt(d.max_cover_months) < 0:
				frappe.throw(_("Row #{0}: Min and Max Cover can't be negative").format(d.idx))
			if flt(d.max_cover_months) and flt(d.max_cover_months) < flt(d.min_cover_months):
				frappe.throw(_("Row #{0}: Max Cover can't be less than Min Cover").format(d.idx))

			seen_classes.add(d.movement_class)
			seen_min_picks.add(cint(d.min_picks))

		if 0 not in seen_min_picks:
			frappe.throw(_("One class must start at 0 picks, so every item gets a class"))

		self.classes.sort(key=lambda d: cint(d.min_picks), reverse=True)
		for i, d in enumerate(self.classes, 1):
			d.idx = i

	def validate_coverage(self):
		seen = set()
		for d in self.coverage:
			if flt(d.unit_cost_from) < 0:
				frappe.throw(_("Row #{0}: Unit Cost From can't be negative").format(d.idx))
			if flt(d.extra_cover_months) < 0:
				frappe.throw(_("Row #{0}: Extra Cover can't be negative").format(d.idx))
			if flt(d.unit_cost_from) in seen:
				frappe.throw(_("Row #{0}: Another row already starts at unit cost {1}").format(d.idx, d.unit_cost_from))
			seen.add(flt(d.unit_cost_from))

		if 0 not in seen:
			frappe.throw(_("One Extra Cover row must start at unit cost 0, so every item gets one"))

		self.coverage.sort(key=lambda d: flt(d.unit_cost_from))
		for i, d in enumerate(self.coverage, 1):
			d.idx = i

	def validate_forecast_weights(self):
		weights = parse_forecast_weights(self.forecast_weights)
		if not weights or any(w < 0 for w in weights) or not sum(weights):
			frappe.throw(_("Forecast Weights must be a comma separated list of positive numbers, e.g. {0}")
				.format("0.3, 0.2, 0.2, 0.2, 0.1"))
		if len(weights) > 10:
			frappe.throw(_("Forecast Weights can have at most 10 values: 12 months less the highest and lowest"))

		self.forecast_weights = ", ".join(str(w) for w in weights)

	def get_forecast_weights(self):
		return parse_forecast_weights(self.forecast_weights)

	def get_class(self, picks):
		for d in self.classes:
			if picks >= cint(d.min_picks):
				return d

	def get_extra_cover_months(self, unit_cost):
		extra_cover_months = 0
		for d in self.coverage:
			if flt(unit_cost) >= flt(d.unit_cost_from):
				extra_cover_months = flt(d.extra_cover_months)
		return extra_cover_months


@frappe.whitelist()
def recalculate(policy: str):
	frappe.has_permission("Reorder Policy", "write", policy, throw=True)
	areas = frappe.get_all("Reorder Area", filters={"reorder_policy": policy, "disabled": 0}, pluck="name",
		order_by="name")
	if not areas:
		frappe.throw(_("No enabled Reorder Area uses this policy"))

	from erpnext.stock.doctype.item_reorder_plan.reorder_planning import enqueue_policy_calculation
	enqueue_policy_calculation(policy, areas)


def parse_forecast_weights(value):
	# Not flt: it reads text as 0
	try:
		weights = [float(w.strip()) for w in (value or "").split(",") if w.strip()]
	except ValueError:
		return []
	return weights if all(math.isfinite(w) for w in weights) else []
