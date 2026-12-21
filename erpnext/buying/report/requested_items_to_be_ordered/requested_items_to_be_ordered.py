import frappe
from frappe import _
from frappe.utils import cint, getdate

from erpnext.accounts.report.financial_statements import get_cost_centers_with_children
from erpnext.accounts.report.utils import get_item_or_document_field
from erpnext.permissions import get_report_match_conditions


def execute(filters=None):
	return RequestedItemsTracker(filters).run()


class RequestedItemsTracker:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or dict())
		self.filters.qty_field = self.filters.qty_field or "Stock Qty"
		self.show_item_name = frappe.defaults.get_global_default("item_naming_by") != "Item Name"
		self.has_branch = False
		self.has_project = False
		self.has_cost_center = False
		self.cost_center_field = get_item_or_document_field("cost_center", "Material Request", "Material Request Item", "i", "o")

	def run(self):
		self.get_data()
		self.prepare_data()
		columns = self.get_columns()

		return columns, self.data

	def get_data(self):
		# As in the Bin's Requested Qty: requests bring stock into their rows' warehouses, while issue requests take it
		# out of them and transfer requests out of their source warehouses
		incoming = self.get_requested_items("i.warehouse", ["Purchase", "Manufacture", "Customer Provided", "Material Transfer"])
		issued = self.get_requested_items("i.warehouse", ["Material Issue"])
		sent = [d for d in self.get_requested_items("o.from_warehouse", ["Material Transfer"]) if d.warehouse]
		for d in issued + sent:
			d.is_outgoing = 1

		self.data = sorted(incoming + issued + sent, key=lambda d: (d.transaction_date, d.creation, d.idx, d.is_outgoing))

	def get_requested_items(self, warehouse_field, request_types):
		conditions = self.get_conditions(warehouse_field)
		qty_field = self.get_qty_fieldname()

		return frappe.db.sql(f"""
			select
				o.name as material_request,
				o.material_request_type,
				o.company,
				o.status,
				o.transaction_date,
				o.creation,
				o.project,
				o.branch,
				{self.cost_center_field or "NULL"} as cost_center,
				i.idx,
				i.schedule_date,
				i.item_code,
				i.item_name,
				{warehouse_field} as warehouse,
				i.{qty_field} as qty,
				i.ordered_qty,
				i.uom,
				i.stock_uom,
				i.alt_uom,
				i.conversion_factor,
				i.alt_uom_size,
				im.brand,
				im.item_group,
				0 as is_outgoing
			from `tabMaterial Request Item` i
			inner join `tabMaterial Request` o on o.name = i.parent
			inner join `tabItem` im on im.name = i.item_code
			where
				o.docstatus = 1
				and o.status != 'Stopped'
				and o.material_request_type in %(request_types)s
				and {self.get_pending_condition()}
				{conditions}
		""", {**self.filters, "request_types": request_types}, as_dict=1)

	def get_pending_condition(self):
		if frappe.get_cached_value("Stock Settings", None, "no_partial_indent"):
			return "o.per_ordered = 0 and o.per_received = 0"

		return "i.ordered_qty < i.stock_qty and i.received_qty < i.stock_qty"

	def get_conditions(self, warehouse_field):
		conditions = []

		if self.filters.company:
			conditions.append("o.company = %(company)s")

		if self.filters.branch:
			conditions.append("o.branch = %(branch)s")

		if self.filters.name:
			conditions.append("o.name = %(name)s")

		if self.filters.material_request_type:
			conditions.append("o.material_request_type = %(material_request_type)s")

		if self.filters.item_code:
			if frappe.db.get_value("Item", self.filters.item_code, "has_variants"):
				conditions.append("im.variant_of = %(item_code)s")
			else:
				conditions.append("i.item_code = %(item_code)s")

		if self.filters.item_group:
			lft, rgt = frappe.db.get_value("Item Group", self.filters.item_group, ["lft", "rgt"])
			conditions.append("""im.item_group IN (SELECT name FROM `tabItem Group`
				WHERE lft >= {0} AND rgt <= {1})""".format(lft, rgt))

		if self.filters.brand:
			conditions.append("im.brand = %(brand)s")

		if self.filters.item_source:
			conditions.append("im.item_source = %(item_source)s")

		if self.filters.get("project"):
			if isinstance(self.filters.project, str):
				self.filters.project = [self.filters.project]

			conditions.append("o.project in %(project)s")

		if self.filters.get("warehouse"):
			lft, rgt = frappe.db.get_value("Warehouse", self.filters.warehouse, ["lft", "rgt"])
			conditions.append("""{0} in (select name from `tabWarehouse`
				where lft >= {1} and rgt <= {2})""".format(warehouse_field, lft, rgt))

		if self.filters.cost_center:
			if not self.cost_center_field:
				frappe.throw(_("Cannot filter {0} by Cost Center").format(_("Material Request")))
			self.filters.cost_centers = get_cost_centers_with_children(self.filters.cost_center)
			conditions.append(f"{self.cost_center_field} in %(cost_centers)s")

		if match_conditions := get_report_match_conditions("Material Request", alias="o"):
			conditions.append(match_conditions)

		return "AND {0}".format(" AND ".join(conditions)) if conditions else ""

	def prepare_data(self):
		today_date = getdate()

		for d in self.data:
			# Ordered Qty is in the stock UOM
			if self.filters.qty_field == "Contents Qty":
				d.uom = d.alt_uom or d.stock_uom
				d.ordered_qty = d.ordered_qty * d.alt_uom_size
			elif self.filters.qty_field == "Stock Qty":
				d.uom = d.stock_uom
			else:
				d.ordered_qty = d.ordered_qty / d.conversion_factor if d.conversion_factor else 0

			d["remaining_qty"] = d["qty"] - d["ordered_qty"]
			if d.is_outgoing:
				d["remaining_qty"] = -d["remaining_qty"]

			d["delay_days"] = max((today_date - getdate(d.schedule_date or d.transaction_date)).days, 0)

			d["disable_item_formatter"] = cint(self.show_item_name)

			if d.get("project"):
				self.has_project = True
			if d.get("cost_center"):
				self.has_cost_center = True
			if d.get("branch"):
				self.has_branch = True

	def get_qty_fieldname(self):
		filter_to_field = {
			"Stock Qty": "stock_qty",
			"Contents Qty": "alt_uom_qty",
			"Transaction Qty": "qty",
		}
		return filter_to_field.get(self.filters.qty_field) or "stock_qty"

	def get_columns(self):
		columns = [
			{
				"label": _("Request Date"),
				"fieldname": "transaction_date",
				"fieldtype": "Date",
				"width": 80,
			},
			{
				"label": _("Material Request"),
				"fieldname": "material_request",
				"fieldtype": "Link",
				"options": "Material Request",
				"width": 140,
			},
			{
				"label": _("Request Type"),
				"fieldname": "material_request_type",
				"fieldtype": "Data",
				"width": 120,
			},
			{
				"label": _("Item Code"),
				"fieldname": "item_code",
				"fieldtype": "Link",
				"options": "Item",
				"width": 100 if self.show_item_name else 150,
			},
			{
				"label": _("Item Name"),
				"fieldname": "item_name",
				"fieldtype": "Data",
				"width": 150,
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
				"width": 120,
			},
			{
				"label": _("Warehouse"),
				"fieldname": "warehouse",
				"fieldtype": "Link",
				"options": "Warehouse",
				"width": 150,
			},
			{
				"label": _("UOM"),
				"fieldtype": "Link",
				"options": "UOM",
				"fieldname": "uom",
				"width": 50,
			},
			{
				"label": _("Qty"),
				"fieldname": "qty",
				"fieldtype": "Float",
				"width": 80,
			},
			{
				"label": _("Ordered"),
				"fieldname": "ordered_qty",
				"fieldtype": "Float",
				"width": 80,
			},
			{
				"label": _("Remaining"),
				"fieldname": "remaining_qty",
				"fieldtype": "Float",
				"width": 80,
			},
			{
				"label": _("Required By"),
				"fieldname": "schedule_date",
				"fieldtype": "Date",
				"width": 100,
			},
			{
				"label": _("Delay Days"),
				"fieldname": "delay_days",
				"fieldtype": "Int",
				"width": 80,
			},
			{
				"label": _("Project"),
				"fieldname": "project",
				"fieldtype": "Link",
				"options": "Project",
				"width": 100,
			},
			{
				"label": _("Status"),
				"fieldname": "status",
				"fieldtype": "Data",
				"width": 120,
			},
			{
				"label": _("Item Group"),
				"fieldname": "item_group",
				"fieldtype": "Link",
				"options": "Item Group",
				"width": 90,
			},
			{
				"label": _("Brand"),
				"fieldname": "brand",
				"fieldtype": "Link",
				"options": "Brand",
				"width": 60,
			},
		]

		if not self.show_item_name:
			columns = [c for c in columns if c["fieldname"] != "item_name"]

		if not self.has_project:
			columns = [c for c in columns if c["fieldname"] != "project"]
		if not self.has_cost_center:
			columns = [c for c in columns if c["fieldname"] != "cost_center"]
		if not self.has_branch:
			columns = [c for c in columns if c["fieldname"] != "branch"]

		return columns
