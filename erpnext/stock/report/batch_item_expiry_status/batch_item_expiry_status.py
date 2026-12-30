# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.desk.query_report import group_report_data
from frappe.utils import cint, cstr, flt, getdate

from erpnext.permissions import get_report_match_conditions
from erpnext.setup.doctype.item_default_rule.item_default_rule import get_item_default_values
from erpnext.setup.doctype.item_group.item_group import get_item_group_subtree
from erpnext.stock.report.utils import get_group_by, remove_value_columns

STATUS_ORDER = ["Expired", "Near Expiry", "Not Expired", "No Expiry Date"]

GROUP_FIELDS = {
	"Group by Status": "status",
	"Group by Item": "item_code",
	"Group by Item Group": "item_group",
	"Group by Brand": "brand",
	"Group by Warehouse": "warehouse",
}

GROUP_DOCTYPES = {
	"item_code": "Item",
	"item_group": "Item Group",
	"brand": "Brand",
	"warehouse": "Warehouse",
}


def execute(filters=None):
	return BatchItemExpiryStatus(filters).run()


class BatchItemExpiryStatus:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or {})
		self.filters.date = getdate(self.filters.date)
		self.show_item_name = frappe.defaults.get_global_default("item_naming_by") != "Item Name"
		self.group_by = get_group_by(self.filters, GROUP_FIELDS)

	def run(self):
		self.get_data()
		columns = self.get_columns()

		data = self.data
		if self.group_by:
			data = self.get_grouped_data()
			columns = self.get_grouped_columns(columns)

		columns = remove_value_columns(columns, data)

		# Groups have their own total
		skip_total_row = bool(self.group_by)
		return columns, data, None, None, None, skip_total_row

	def get_data(self):
		self.data = []
		qty_precision = frappe.get_precision("Stock Ledger Entry", "actual_qty")

		# Rule matching is slow
		self.has_near_expiry_rules = frappe.db.exists("Item Default Rule", {"near_expiry_days": [">", 0]})

		for d in self.get_batch_balances():
			d.qty = flt(d.qty, qty_precision)
			if d.qty <= 0:
				continue

			self.set_status(d)
			if self.filters.status and d.status != self.filters.status:
				continue

			d.disable_item_formatter = cint(self.show_item_name)
			self.data.append(d)

		return self.data

	def get_batch_balances(self):
		return frappe.db.sql("""
			select sle.company, sle.item_code, sle.warehouse, sle.batch_no, batch.manufacturing_date, batch.expiry_date,
				item.item_name, item.item_group, item.brand, item.stock_uom, item.near_expiry_days,
				min(sle.posting_date) as received_date,
				sum(sle.actual_qty) as qty, sum(sle.stock_value_difference) as stock_value
			from `tabStock Ledger Entry` sle
			inner join `tabBatch` batch on batch.name = sle.batch_no
			inner join `tabItem` item on item.name = sle.item_code
			where sle.posting_date <= %(date)s {0}
			group by sle.company, sle.item_code, sle.warehouse, sle.batch_no
			order by batch.expiry_date is null, batch.expiry_date, sle.item_code, sle.batch_no, sle.warehouse
		""".format(self.get_conditions()), self.filters, as_dict=True)

	def get_conditions(self):
		conditions = []

		if not cint(self.filters.show_without_expiry_date):
			conditions.append("batch.expiry_date is not null")
		if self.filters.company:
			conditions.append("sle.company = %(company)s")
		if self.filters.item_code:
			conditions.append("sle.item_code = %(item_code)s")
		if self.filters.brand:
			conditions.append("item.brand = %(brand)s")
		if self.filters.item_group:
			self.filters.item_groups = get_item_group_subtree(self.filters.item_group)
			conditions.append("item.item_group in %(item_groups)s")
		if self.filters.warehouse:
			self.filters.warehouses = frappe.get_all("Warehouse",
				filters={"name": ["subtree of", self.filters.warehouse]}, pluck="name")
			conditions.append("sle.warehouse in %(warehouses)s")

		if match_conditions := get_report_match_conditions("Stock Ledger Entry", alias="sle"):
			conditions.append(match_conditions)

		return "and " + " and ".join(conditions) if conditions else ""

	def set_status(self, row):
		if not row.expiry_date:
			row.status = "No Expiry Date"
			row.near_expiry_days = None
			return

		row.near_expiry_days = self.get_near_expiry_days(row)

		# Usable through the expiry date
		row.days_to_expiry = (row.expiry_date - self.filters.date).days
		if row.days_to_expiry < 0:
			row.status = "Expired"
		elif row.days_to_expiry <= row.near_expiry_days:
			row.status = "Near Expiry"
		else:
			row.status = "Not Expired"

	def get_near_expiry_days(self, row):
		near_expiry_days = row.near_expiry_days
		if not near_expiry_days and self.has_near_expiry_rules:
			near_expiry_days = get_item_default_values(row.item_code, {"company": row.company},
				fieldname="near_expiry_days").get("near_expiry_days")

		return cint(near_expiry_days or self.filters.near_expiry_days)

	def get_grouped_data(self):
		def sort_key(d):
			return [
				(STATUS_ORDER.index(d.status), "") if f == "status" else (0, cstr(d.get(f)).lower())
				for f in self.group_by
			]

		for d in self.data:
			d.reference_type = "Batch"
			d.reference = d.batch_no

		data = sorted(self.data, key=sort_key)
		return group_report_data(data, [None, *self.group_by], calculate_totals=self.calculate_group_totals,
			totals_only=self.filters.totals_only, starting_level=0)

	def calculate_group_totals(self, rows, group_field, group_value, grouped_by):
		totals = frappe._dict(grouped_by)
		totals.item_count = len({d.item_code for d in rows})
		totals.batch_count = len({d.batch_no for d in rows})
		totals.qty = sum(d.qty for d in rows)
		totals.stock_value = sum(flt(d.stock_value) for d in rows)

		totals.reference_type = GROUP_DOCTYPES.get(group_field)
		if not group_field:
			totals.reference = "'{0}'".format(_("Total"))
		elif group_value and totals.reference_type:
			totals.reference = group_value
		else:
			totals.reference = "'{0}'".format(_(group_value) if group_value else _("Not Set"))

		if "item_code" in grouped_by:
			for f in ("item_name", "stock_uom", "disable_item_formatter"):
				totals[f] = rows[0].get(f)

		return totals

	def get_grouped_columns(self, columns):
		if self.filters.totals_only:
			total_fields = {"qty", "stock_value", *self.group_by}
			if "item_code" in self.group_by:
				total_fields.update(["item_name", "stock_uom"])
			columns = [c for c in columns if c["fieldname"] in total_fields]
		else:
			columns = [c for c in columns if c["fieldname"] != "batch_no"]

		columns.insert(0, {"label": _("Reference"), "fieldname": "reference", "fieldtype": "Dynamic Link",
			"options": "reference_type", "width": 180})

		count_columns = [
			{"label": _("Items"), "fieldname": "item_count", "fieldtype": "Int", "width": 70},
			{"label": _("Batches"), "fieldname": "batch_count", "fieldtype": "Int", "width": 70},
		]
		count_index = [c["fieldname"] for c in columns].index("stock_value") + 1
		columns[count_index:count_index] = count_columns
		return columns

	def get_columns(self):
		return [
			{"label": _("Item Code"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item",
				"width": 100 if self.show_item_name else 250},
			{"label": _("Item Name"), "fieldname": "item_name", "fieldtype": "Data", "width": 200},
			{"label": _("Batch No"), "fieldname": "batch_no", "fieldtype": "Link", "options": "Batch", "width": 140},
			{"label": _("Warehouse"), "fieldname": "warehouse", "fieldtype": "Link", "options": "Warehouse", "width": 120},
			{"label": _("Mfg Date"), "fieldname": "manufacturing_date", "fieldtype": "Date", "width": 85},
			{"label": _("Received Date"), "fieldname": "received_date", "fieldtype": "Date", "width": 95},
			{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 100},
			{"label": _("Expiry Date"), "fieldname": "expiry_date", "fieldtype": "Date", "width": 85},
			{"label": _("Days Left"), "fieldname": "days_to_expiry", "fieldtype": "Int", "width": 70,
				"disable_total": True},
			{"label": _("Near Exp. Days"), "fieldname": "near_expiry_days", "fieldtype": "Int", "width": 100,
				"disable_total": True},
			{"label": _("Qty"), "fieldname": "qty", "fieldtype": "Float", "width": 80},
			{"label": _("UOM"), "fieldname": "stock_uom", "fieldtype": "Link", "options": "UOM", "width": 60},
			{"label": _("Stock Value"), "fieldname": "stock_value", "fieldtype": "Currency", "width": 110, "is_value": True},
			{"label": _("Item Group"), "fieldname": "item_group", "fieldtype": "Link", "options": "Item Group",
				"width": 120},
			{"label": _("Brand"), "fieldname": "brand", "fieldtype": "Link", "options": "Brand", "width": 100},
		]
