import frappe
from frappe import _
from frappe.utils import cint, getdate

from erpnext.accounts.report.financial_statements import get_cost_centers_with_children
from erpnext.accounts.report.utils import get_item_or_document_field
from erpnext.permissions import get_report_match_conditions


def execute(filters=None):
	return PackedItemsTracker(filters).run()


class PackedItemsTracker:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or dict())
		self.show_item_name = frappe.defaults.get_global_default("item_naming_by") != "Item Name"
		self.show_customer_name = frappe.defaults.get_global_default("cust_master_name") == "Naming Series"
		self.has_batch = False
		self.has_project = False
		self.has_cost_center = False
		self.cost_center_field = get_item_or_document_field("cost_center", "Packing Slip", "Packing Slip Item", "i", "p")

	def run(self):
		self.get_data()
		self.prepare_data()
		columns = self.get_columns()

		return columns, self.data

	def get_data(self):
		conditions = self.get_conditions()
		qty_field = "qty" if self.filters.qty_field == "Transaction Qty" else "stock_qty"

		self.data = frappe.db.sql(f"""
			select
				p.name as packing_slip,
				p.company,
				p.status,
				p.posting_date,
				p.customer,
				p.customer_name,
				p.project,
				{self.cost_center_field or "NULL"} as cost_center,
				p.package_type,
				p.warehouse,
				i.sales_order,
				i.item_code,
				i.item_name,
				i.batch_no,
				i.{qty_field} as qty,
				i.uom,
				i.stock_uom,
				im.brand,
				im.item_group
			from `tabPacking Slip Item` i
			inner join `tabPacking Slip` p on p.name = i.parent
			inner join `tabItem` im on im.name = i.item_code
			left join `tabCustomer` c on c.name = p.customer
			left join `tabSales Order` so on so.name = i.sales_order
			where
				p.docstatus = 1
				and p.status in ('In Stock', 'Rejected')
				{conditions}
			order by p.posting_date, p.posting_time, p.creation, i.idx
		""", self.filters, as_dict=1)

	def get_conditions(self):
		conditions = []

		if self.filters.company:
			conditions.append("p.company = %(company)s")

		if self.filters.name:
			conditions.append("p.name = %(name)s")

		if self.filters.customer:
			conditions.append("p.customer = %(customer)s")

		if self.filters.sales_order:
			conditions.append("i.sales_order = %(sales_order)s")

		# As in the Bin's Packed for Customers: open orders' packages count in their reserved qty instead
		if self.filters.packed_for_customers:
			conditions.append("""c.is_internal_customer = 0
				and (so.name is null or so.docstatus != 1 or so.delivery_status != 'To Deliver')""")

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

		if self.filters.get("project"):
			if isinstance(self.filters.project, str):
				self.filters.project = [self.filters.project]

			conditions.append("p.project in %(project)s")

		if self.filters.get("warehouse"):
			lft, rgt = frappe.db.get_value("Warehouse", self.filters.warehouse, ["lft", "rgt"])
			conditions.append("""p.warehouse in (select name from `tabWarehouse`
				where lft >= {0} and rgt <= {1})""".format(lft, rgt))

		if self.filters.cost_center:
			if not self.cost_center_field:
				frappe.throw(_("Cannot filter {0} by Cost Center").format(_("Packing Slip")))
			self.filters.cost_centers = get_cost_centers_with_children(self.filters.cost_center)
			conditions.append(f"{self.cost_center_field} in %(cost_centers)s")

		if match_conditions := get_report_match_conditions("Packing Slip", alias="p"):
			conditions.append(match_conditions)

		return "AND {0}".format(" AND ".join(conditions)) if conditions else ""

	def prepare_data(self):
		today_date = getdate()

		for d in self.data:
			if self.filters.qty_field != "Transaction Qty":
				d.uom = d.stock_uom

			d["age_days"] = max((today_date - getdate(d.posting_date)).days, 0)

			d["disable_item_formatter"] = cint(self.show_item_name)

			if d.batch_no:
				self.has_batch = True
			if d.project:
				self.has_project = True
			if d.get("cost_center"):
				self.has_cost_center = True

	def get_columns(self):
		columns = [
			{
				"label": _("Packing Date"),
				"fieldname": "posting_date",
				"fieldtype": "Date",
				"width": 80,
			},
			{
				"label": _("Packing Slip"),
				"fieldname": "packing_slip",
				"fieldtype": "Link",
				"options": "Packing Slip",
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
				"label": _("Batch"),
				"fieldname": "batch_no",
				"fieldtype": "Link",
				"options": "Batch",
				"width": 100,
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
				"label": _("Age (Days)"),
				"fieldname": "age_days",
				"fieldtype": "Int",
				"width": 80,
			},
			{
				"label": _("Package Type"),
				"fieldname": "package_type",
				"fieldtype": "Link",
				"options": "Package Type",
				"width": 100,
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
				"width": 80,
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

		if not self.has_batch:
			columns = [c for c in columns if c["fieldname"] != "batch_no"]
		if not self.has_project:
			columns = [c for c in columns if c["fieldname"] != "project"]
		if not self.has_cost_center:
			columns = [c for c in columns if c["fieldname"] != "cost_center"]

		return columns
