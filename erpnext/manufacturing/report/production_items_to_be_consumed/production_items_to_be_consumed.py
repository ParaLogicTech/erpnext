import frappe
from frappe import _
from frappe.utils import cint, getdate

from erpnext.accounts.report.financial_statements import get_cost_centers_with_children
from erpnext.accounts.report.utils import get_item_or_document_field
from erpnext.permissions import get_report_match_conditions


def execute(filters=None):
	return ProductionConsumptionTracker(filters).run()


class ProductionConsumptionTracker:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or dict())
		self.show_item_name = frappe.defaults.get_global_default("item_naming_by") != "Item Name"
		self.show_customer_name = frappe.defaults.get_global_default("cust_master_name") == "Naming Series"
		self.has_project = False
		self.has_cost_center = False
		self.cost_center_field = get_item_or_document_field("cost_center", "Work Order", None, "i", "o")
		self.has_to_pack = False

	def run(self):
		self.get_data()
		self.prepare_data()
		columns = self.get_columns()

		return columns, self.data

	def get_data(self):
		# As in the Bin's Reserved Qty for Production
		at_source = self.get_materials_at_source_warehouse()
		at_wip = self.get_materials_at_wip_warehouse()
		finished_goods = self.get_finished_goods_at_wip_warehouse()

		self.data = sorted(
			at_source + at_wip + finished_goods,
			key=lambda d: (d.transaction_date, d.creation, d.stage == "To Pack", d.idx),
		)

	def get_materials_at_source_warehouse(self):
		# Materials consumed from the WIP warehouse are reserved there instead
		conditions = self.get_conditions("i.item_code", "i.source_warehouse")

		return frappe.db.sql(f"""
			select
				{self.get_work_order_fields()},
				i.idx,
				i.item_code,
				i.item_name,
				i.source_warehouse as warehouse,
				i.stock_uom as uom,
				i.required_qty * i.conversion_factor as required_qty,
				i.transferred_qty * i.conversion_factor as transferred_qty,
				i.consumed_qty * i.conversion_factor as consumed_qty,
				if(o.skip_transfer = 1 or i.skip_transfer_for_manufacture = 1, 'To Consume', 'To Transfer') as stage,
				greatest(if(o.skip_transfer = 1 or i.skip_transfer_for_manufacture = 1,
					i.required_qty - i.consumed_qty,
					i.required_qty - i.transferred_qty
				), 0) * i.conversion_factor as remaining_qty,
				im.brand,
				im.item_group
			from `tabWork Order` o
			inner join `tabWork Order Item` i on i.parent = o.name
			inner join `tabItem` im on im.name = i.item_code
			where
				o.docstatus = 1
				and o.status not in ('Stopped', 'Completed')
				and o.production_status != 'Produced'
				and (o.from_wip_warehouse = 0 or i.skip_transfer_for_manufacture = 1)
				{conditions}
		""", self.filters, as_dict=1)

	def get_materials_at_wip_warehouse(self):
		# What was transferred over the required qty is not needed, so it stays available
		conditions = self.get_conditions("i.item_code", "o.wip_warehouse")

		return frappe.db.sql(f"""
			select
				{self.get_work_order_fields()},
				i.idx,
				i.item_code,
				i.item_name,
				o.wip_warehouse as warehouse,
				i.stock_uom as uom,
				i.required_qty * i.conversion_factor as required_qty,
				i.transferred_qty * i.conversion_factor as transferred_qty,
				i.consumed_qty * i.conversion_factor as consumed_qty,
				'To Consume' as stage,
				greatest(if(o.skip_transfer = 1,
					i.required_qty - i.consumed_qty,
					least(i.transferred_qty, i.required_qty) - i.consumed_qty
				), 0) * i.conversion_factor as remaining_qty,
				im.brand,
				im.item_group
			from `tabWork Order` o
			inner join `tabWork Order Item` i on i.parent = o.name
			inner join `tabItem` im on im.name = i.item_code
			where
				o.docstatus = 1
				and o.status not in ('Stopped', 'Completed')
				and o.production_status != 'Produced'
				and (o.skip_transfer = 0 or o.from_wip_warehouse = 1)
				and i.skip_transfer_for_manufacture = 0
				{conditions}
		""", self.filters, as_dict=1)

	def get_finished_goods_at_wip_warehouse(self):
		# Finished goods produced in the WIP warehouse wait there until they are packed into the FG warehouse
		conditions = self.get_conditions("o.production_item", "o.wip_warehouse")

		return frappe.db.sql(f"""
			select
				{self.get_work_order_fields()},
				0 as idx,
				o.production_item as item_code,
				o.item_name,
				o.wip_warehouse as warehouse,
				o.stock_uom as uom,
				o.produced_qty,
				o.packed_qty + o.rejected_qty + o.reconciled_qty as packed_qty,
				'To Pack' as stage,
				greatest(o.produced_qty - o.packed_qty - o.rejected_qty - o.reconciled_qty, 0) as remaining_qty,
				im.brand,
				im.item_group
			from `tabWork Order` o
			inner join `tabItem` im on im.name = o.production_item
			where
				o.docstatus = 1
				and o.status not in ('Stopped', 'Completed')
				and o.produce_fg_in_wip_warehouse = 1
				{conditions}
		""", self.filters, as_dict=1)

	def get_work_order_fields(self):
		return f"""
			o.name as work_order,
			o.company,
			o.status,
			o.transaction_date,
			o.creation,
			o.expected_delivery_date as schedule_date,
			o.customer,
			o.customer_name,
			o.sales_order,
			o.project,
			{self.cost_center_field or "NULL"} as cost_center
		"""

	def get_conditions(self, item_field, warehouse_field):
		conditions = []

		if self.filters.company:
			conditions.append("o.company = %(company)s")

		if self.filters.name:
			conditions.append("o.name = %(name)s")

		if self.filters.customer:
			conditions.append("o.customer = %(customer)s")

		if self.filters.sales_order:
			conditions.append("o.sales_order = %(sales_order)s")

		if self.filters.item_code:
			if frappe.db.get_value("Item", self.filters.item_code, "has_variants"):
				conditions.append("im.variant_of = %(item_code)s")
			else:
				conditions.append(f"{item_field} = %(item_code)s")

		if self.filters.item_group:
			lft, rgt = frappe.db.get_value("Item Group", self.filters.item_group, ["lft", "rgt"])
			conditions.append("""im.item_group IN (SELECT name FROM `tabItem Group`
				WHERE lft >= {0} AND rgt <= {1})""".format(lft, rgt))

		if self.filters.brand:
			conditions.append("im.brand = %(brand)s")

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
				frappe.throw(_("Cannot filter {0} by Cost Center").format(_("Work Order")))
			self.filters.cost_centers = get_cost_centers_with_children(self.filters.cost_center)
			conditions.append(f"{self.cost_center_field} in %(cost_centers)s")

		if match_conditions := get_report_match_conditions("Work Order", alias="o"):
			conditions.append(match_conditions)

		return "AND {0}".format(" AND ".join(conditions)) if conditions else ""

	def prepare_data(self):
		today_date = getdate()

		self.data = [d for d in self.data if d.remaining_qty]
		for d in self.data:
			d["delay_days"] = max((today_date - getdate(d.schedule_date or d.transaction_date)).days, 0)

			d["disable_item_formatter"] = cint(self.show_item_name)

			if d.project:
				self.has_project = True
			if d.get("cost_center"):
				self.has_cost_center = True
			if d.stage == "To Pack":
				self.has_to_pack = True

	def get_columns(self):
		columns = [
			{
				"label": _("Order Date"),
				"fieldname": "transaction_date",
				"fieldtype": "Date",
				"width": 80,
			},
			{
				"label": _("Work Order"),
				"fieldname": "work_order",
				"fieldtype": "Link",
				"options": "Work Order",
				"width": 140,
			},
			{
				"label": _("Customer"),
				"fieldname": "customer",
				"fieldtype": "Link",
				"options": "Customer",
				"width": 80 if self.show_customer_name else 150,
			},
			{
				"label": _("Customer Name"),
				"fieldname": "customer_name",
				"fieldtype": "Data",
				"width": 150,
			},
			{
				"label": _("Sales Order"),
				"fieldname": "sales_order",
				"fieldtype": "Link",
				"options": "Sales Order",
				"width": 140,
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
				"label": _("Warehouse"),
				"fieldname": "warehouse",
				"fieldtype": "Link",
				"options": "Warehouse",
				"width": 150,
			},
			{
				"label": _("Stage"),
				"fieldname": "stage",
				"fieldtype": "Data",
				"width": 90,
			},
			{
				"label": _("UOM"),
				"fieldtype": "Link",
				"options": "UOM",
				"fieldname": "uom",
				"width": 50,
			},
			{
				"label": _("Required"),
				"fieldname": "required_qty",
				"fieldtype": "Float",
				"width": 80,
			},
			{
				"label": _("Transferred"),
				"fieldname": "transferred_qty",
				"fieldtype": "Float",
				"width": 80,
			},
			{
				"label": _("Consumed"),
				"fieldname": "consumed_qty",
				"fieldtype": "Float",
				"width": 80,
			},
			{
				"label": _("Produced"),
				"fieldname": "produced_qty",
				"fieldtype": "Float",
				"width": 80,
			},
			{
				"label": _("Packed"),
				"fieldname": "packed_qty",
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
				"label": _("Expected Delivery Date"),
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
				"label": _("Cost Center"),
				"fieldname": "cost_center",
				"fieldtype": "Link",
				"options": "Cost Center",
				"width": 120,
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
		if not self.show_customer_name:
			columns = [c for c in columns if c["fieldname"] != "customer_name"]

		if not self.has_to_pack:
			columns = [c for c in columns if c["fieldname"] not in ("produced_qty", "packed_qty")]
		if not self.has_project:
			columns = [c for c in columns if c["fieldname"] != "project"]
		if not self.has_cost_center:
			columns = [c for c in columns if c["fieldname"] != "cost_center"]

		return columns
