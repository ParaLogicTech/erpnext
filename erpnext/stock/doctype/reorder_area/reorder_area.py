# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils.nestedset import get_descendants_of

from erpnext.stock.utils import validate_warehouse_branch


class ReorderArea(Document):
	def validate(self):
		self.validate_currency()
		self.validate_warehouses()
		self.validate_item_filters()

	def on_trash(self):
		frappe.db.delete("Item Reorder Plan", {"reorder_area": self.name})

	def validate_currency(self):
		company_currency = frappe.get_cached_value("Company", self.company, "default_currency")
		policy_currency = frappe.get_cached_value("Reorder Policy", self.reorder_policy, "currency")
		if company_currency != policy_currency:
			frappe.throw(_("Reorder Policy {0} is in {1}, but Company {2} uses {3}").format(
				frappe.bold(self.reorder_policy), policy_currency, frappe.bold(self.company), company_currency,
			))

	def validate_warehouses(self):
		planning = frappe.get_cached_value("Warehouse", self.planning_warehouse, ["company", "is_group"], as_dict=1)
		if planning.company != self.company:
			frappe.throw(_("Warehouse {0} doesn't belong to Company {1}")
				.format(frappe.bold(self.planning_warehouse), frappe.bold(self.company)))

		receiving = frappe.get_cached_value("Warehouse", self.receiving_warehouse, ["is_group", "stock_type"], as_dict=1)
		if receiving.is_group:
			frappe.throw(_("Receiving Warehouse {0} is a group warehouse")
				.format(frappe.bold(self.receiving_warehouse)))

		# Only Available stock is planned, so received stock must land in it
		if receiving.stock_type != "Available":
			frappe.throw(_("Receiving Warehouse {0} has Stock Type {1}. Only Available stock is planned")
				.format(frappe.bold(self.receiving_warehouse), _(receiving.stock_type)))

		if self.branch:
			validate_warehouse_branch(self.planning_warehouse, self.branch)
			validate_warehouse_branch(self.receiving_warehouse, self.branch)

		inside = set(get_descendants_of("Warehouse", self.planning_warehouse)) if planning.is_group else set()
		inside.add(self.planning_warehouse)

		if self.receiving_warehouse not in inside:
			frappe.throw(_("Receiving Warehouse {0} must be the Planning Warehouse or inside it")
				.format(frappe.bold(self.receiving_warehouse)))

		seen = set()
		for d in self.excluded_warehouses:
			if d.warehouse in seen:
				frappe.throw(_("Row #{0}: Warehouse {1} is excluded more than once").format(d.idx, frappe.bold(d.warehouse)))
			if d.warehouse == self.planning_warehouse or d.warehouse not in inside:
				frappe.throw(_("Row #{0}: Excluded Warehouse {1} must be inside the Planning Warehouse")
					.format(d.idx, frappe.bold(d.warehouse)))

			excluded = {d.warehouse}
			if frappe.get_cached_value("Warehouse", d.warehouse, "is_group"):
				excluded.update(get_descendants_of("Warehouse", d.warehouse))
			if self.receiving_warehouse in excluded:
				frappe.throw(_("Row #{0}: Excluded Warehouse {1} contains the Receiving Warehouse")
					.format(d.idx, frappe.bold(d.warehouse)))

			seen.add(d.warehouse)

	def validate_item_filters(self):
		meta = frappe.get_meta("Item")
		for fieldname in ("item_filters", "reorder_item_filters"):
			label = _(self.meta.get_label(fieldname))
			for f in self.get_item_filters(fieldname):
				if not isinstance(f, list | tuple) or len(f) < 4 or f[0] != "Item":
					frappe.throw(_("{0} are not valid").format(label))
				if f[1] != "name" and not meta.has_field(f[1]):
					frappe.throw(_("{0}: Item has no field {1}").format(label, frappe.bold(f[1])))

	def get_item_filters(self, fieldname="item_filters"):
		value = self.get(fieldname)
		if isinstance(value, str):
			value = json.loads(value or "[]")
		return value or []


@frappe.whitelist()
def recalculate(area: str):
	frappe.has_permission("Reorder Area", "write", area, throw=True)
	if frappe.db.get_value("Reorder Area", area, "disabled"):
		frappe.throw(_("Reorder Area {0} is disabled").format(frappe.bold(area)))

	from erpnext.stock.doctype.item_reorder_plan.reorder_planning import enqueue_area_calculation
	enqueue_area_calculation(area)
