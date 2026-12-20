# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from erpnext.accounts.report.financial_statements import get_cost_centers_with_children
from erpnext.accounts.report.utils import get_item_or_document_field
from erpnext.permissions import get_report_match_conditions
from erpnext.stock.stock_availability import get_sales_order_items_covered_by_production


def execute(filters=None):
	return OrderItemFulfilmentTracker(filters).run("Sales Order")


class OrderItemFulfilmentTracker:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or dict())
		self.filters.qty_field = self.filters.qty_field or "Stock Qty"
		self.show_item_name = frappe.defaults.get_global_default("item_naming_by") != "Item Name"
		self.show_party_name = False
		self.has_branch = False
		self.has_cost_center = False
		self.has_project = False
		self.has_planned_qty = False
		self.has_product_bundle = False

	def run(self, doctype):
		self.filters.doctype = doctype
		self.cost_center_field = get_item_or_document_field("cost_center", doctype, doctype + " Item", "i", "o")
		self.filters.party_type = "Customer" if doctype == "Sales Order" else "Supplier"

		if self.filters.party_type == "Customer":
			self.show_party_name = frappe.defaults.get_global_default("cust_master_name") == "Naming Series"
		if self.filters.party_type == "Supplier":
			self.show_party_name = frappe.defaults.get_global_default("supp_master_name") == "Naming Series"

		self.get_data()
		self.prepare_data()
		columns = self.get_columns()

		return columns, self.data

	def get_data(self):
		fieldnames = self.get_fieldnames()
		conditions = self.get_conditions()

		party_join = ""
		if self.filters.party_type == "Customer":
			party_join = "inner join `tabCustomer` cus on cus.name = o.customer"
		elif self.filters.party_type == "Supplier":
			party_join = "inner join `tabSupplier` sup on sup.name = o.supplier"

		sales_person_field = ""
		sales_person_join = ""
		if self.filters.party_type == "Customer":
			sales_person_field = ", GROUP_CONCAT(DISTINCT sp.sales_person SEPARATOR ', ') as sales_person"
			sales_person_join = "left join `tabSales Team` sp on sp.parent = o.name and sp.parenttype = %(doctype)s"

		territory_field = ""
		if self.filters.party_type == "Customer":
			territory_field = ", o.territory"

		if frappe.get_meta(self.filters.doctype + " Item").has_field("project"):
			project_field = "IF(i.project IS NULL or i.project = '', o.project, i.project) as project"
		else:
			project_field = "o.project"

		self.data = frappe.db.sql(f"""
			SELECT
				o.name, i.name as order_item, o.company, o.status, o.transaction_date, o.creation, i.idx, 0 as bundle_idx,
				i.{fieldnames.schedule_date} as schedule_date, NULL as product_bundle,
				o.{fieldnames.party} as party, o.{fieldnames.party_name} as party_name, {project_field}, o.currency,
				i.item_code, i.item_name, i.warehouse, o.branch, {self.cost_center_field or "NULL"} as cost_center,
				i.{fieldnames.qty} as qty, i.{fieldnames.completed_qty} as completed_qty,
				i.rate, i.amount, i.uom, i.stock_uom, i.alt_uom,
				i.conversion_factor, i.alt_uom_size,
				im.brand, im.item_group
				{sales_person_field} {territory_field}
			FROM `tab{self.filters.doctype}` o
			INNER JOIN `tab{self.filters.doctype} Item` i ON i.parent = o.name
			INNER JOIN `tabItem` im on im.name = i.item_code
			{party_join}
			{sales_person_join}
			WHERE o.docstatus = 1
				AND o.status != 'Closed'
				AND i.{fieldnames.completed_qty} < i.qty
				AND (im.is_stock_item = 1 OR im.is_fixed_asset = 1)
				{conditions}
			GROUP BY o.name, i.name
			ORDER BY o.transaction_date, o.creation, i.idx
		""", self.filters, as_dict=1)

		if self.filters.doctype == "Sales Order":
			bundled_items = self.get_bundled_items(party_join, sales_person_field, sales_person_join, project_field)
			self.data = sorted(
				self.data + bundled_items,
				key=lambda d: (d.transaction_date, d.creation, d.idx, d.bundle_idx),
			)

	def get_bundled_items(self, party_join, sales_person_field, sales_person_join, project_field):
		# As in the Bin's Reserved Qty: a product bundle's stock items are reserved, in their stock UOM, for the share
		# of the bundle row still to be delivered
		conditions = self.get_conditions("b.item_code", "b.warehouse")
		contents_factor = "1"
		if self.filters.qty_field == "Contents Qty":
			contents_factor = "if(ifnull(im.alt_uom, '') != '', im.alt_uom_size, 1)"

		return frappe.db.sql(f"""
			SELECT
				o.name, b.name as order_item, o.company, o.status, o.transaction_date, o.creation, i.idx,
				b.idx as bundle_idx, i.delivery_date as schedule_date, i.item_code as product_bundle,
				o.customer as party, o.customer_name as party_name, {project_field}, o.currency,
				b.item_code, b.item_name, b.warehouse, o.branch, {self.cost_center_field or "NULL"} as cost_center,
				b.qty * {contents_factor} as qty, b.qty * i.delivered_qty / i.qty as completed_qty,
				0 as rate, 0 as amount, im.stock_uom as uom, im.stock_uom, im.alt_uom,
				1 as conversion_factor, {contents_factor} as alt_uom_size,
				im.brand, im.item_group
				{sales_person_field}, o.territory
			FROM `tabSales Order` o
			INNER JOIN `tabSales Order Item` i ON i.parent = o.name
			INNER JOIN `tabBundled Item` b ON b.parent_detail_docname = i.name AND b.parenttype = 'Sales Order'
			INNER JOIN `tabItem` im on im.name = b.item_code
			{party_join}
			{sales_person_join}
			WHERE o.docstatus = 1
				AND o.status != 'Closed'
				AND i.delivered_qty < i.qty
				AND b.item_code != b.parent_item
				AND im.is_stock_item = 1
				{conditions}
			GROUP BY o.name, b.name
		""", self.filters, as_dict=1)

	def get_fieldnames(self):
		fields = frappe._dict({})
		if self.filters.doctype == "Sales Order":
			fields.completed_qty = "delivered_qty"
			fields.schedule_date = "delivery_date"

			fields.party = "customer"
			fields.party_name = "customer_name"
		elif self.filters.doctype == "Purchase Order":
			fields.completed_qty = "received_qty"
			fields.schedule_date = "schedule_date"

			fields.party = "supplier"
			fields.party_name = "supplier_name"

		fields.qty = self.get_qty_fieldname()
		return fields

	def get_qty_fieldname(self):
		filter_to_field = {
			"Stock Qty": "stock_qty",
			"Contents Qty": "alt_uom_qty",
			"Transaction Qty": "qty",
		}
		return filter_to_field.get(self.filters.qty_field) or "stock_qty"

	def get_conditions(self, item_field="i.item_code", warehouse_field="i.warehouse"):
		conditions = []

		if self.filters.company:
			conditions.append("o.company = %(company)s")

		if self.filters.branch:
			conditions.append("o.branch = %(branch)s")

		if self.filters.cost_center:
			if not self.cost_center_field:
				frappe.throw(_("Cannot filter {0} by Cost Center").format(_(self.filters.doctype)))
			self.filters.cost_centers = get_cost_centers_with_children(self.filters.cost_center)
			conditions.append(f"{self.cost_center_field} in %(cost_centers)s")

		if self.filters.name:
			conditions.append("o.name = %(name)s")

		if self.filters.transaction_type:
			conditions.append("o.transaction_type = %(transaction_type)s")

		if self.filters.customer:
			conditions.append("o.customer = %(customer)s")

		if self.filters.supplier:
			conditions.append("o.supplier = %(supplier)s")

		if self.filters.customer_group:
			lft, rgt = frappe.db.get_value("Customer Group", self.filters.customer_group, ["lft", "rgt"])
			conditions.append("""cus.customer_group IN (SELECT name FROM `tabCustomer Group`
				WHERE lft >= {0} AND rgt <= {1})""".format(lft, rgt))

		if self.filters.supplier_group:
			lft, rgt = frappe.db.get_value("Supplier Group", self.filters.supplier_group, ["lft", "rgt"])
			conditions.append("""sup.supplier_group IN (SELECT name FROM `tabSupplier Group`
				WHERE lft >= {0} AND rgt <= {1})""".format(lft, rgt))

		if self.filters.get("territory"):
			lft, rgt = frappe.db.get_value("Territory", self.filters.territory, ["lft", "rgt"])
			conditions.append("""o.territory in (select name from `tabTerritory`
				where lft >= {0} and rgt <= {1})""".format(lft, rgt))

		if self.filters.get("sales_person"):
			lft, rgt = frappe.db.get_value("Sales Person", self.filters.sales_person, ["lft", "rgt"])
			conditions.append("""sp.sales_person in (select name from `tabSales Person`
				where lft >= {0} and rgt <= {1})""".format(lft, rgt))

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

		if self.filters.item_source:
			conditions.append("im.item_source = %(item_source)s")

		if self.filters.get("project"):
			if isinstance(self.filters.project, str):
				self.filters.project = [self.filters.project]

			if frappe.get_meta(self.filters.doctype + " Item").has_field("project") and frappe.get_meta(self.filters.doctype).has_field("project"):
				conditions.append("(i.project in %(project)s or ((i.project IS NULL or i.project = '') and o.project in %(project)s))")
			elif frappe.get_meta(self.filters.doctype + " Item").has_field("project"):
				conditions.append("i.project in %(project)s")
			elif frappe.get_meta(self.filters.doctype).has_field("project"):
				conditions.append("o.project in %(project)s")

		if self.filters.get("warehouse"):
			lft, rgt = frappe.db.get_value("Warehouse", self.filters.warehouse, ["lft", "rgt"])
			conditions.append("""{0} in (select name from `tabWarehouse`
				where lft >= {1} and rgt <= {2})""".format(warehouse_field, lft, rgt))

		if frappe.get_meta(self.filters.doctype).has_field("skip_delivery_note"):
			conditions.append("o.skip_delivery_note = 0")
		if frappe.get_meta(self.filters.doctype + " Item").has_field("skip_delivery_note"):
			conditions.append("i.skip_delivery_note = 0")

		# As in the Bin's Reserved Qty: an order delivered within the under-delivery allowance is done
		if self.filters.doctype == "Sales Order":
			conditions.append("o.delivery_status = 'To Deliver'")

		if match_conditions := get_report_match_conditions(self.filters.doctype, alias="o"):
			conditions.append(match_conditions)

		return "AND {}".format(" AND ".join(conditions)) if conditions else ""

	def prepare_data(self):
		stock_qty_map = self.get_stock_qty_map()
		planned_qty_map = self.get_planned_qty_map()

		if self.filters.planned_by_work_orders:
			self.data = [d for d in self.data if planned_qty_map.get(d.order_item)]

		today_date = getdate()

		for d in self.data:
			# Planned Qty is in the stock UOM
			d.planned_qty = planned_qty_map.get(d.order_item, 0)

			# Set UOM based on qty field
			if self.filters.qty_field == "Contents Qty":
				d.uom = d.alt_uom or d.stock_uom
				d.completed_qty = d.completed_qty * d.conversion_factor * d.alt_uom_size
				d.planned_qty = d.planned_qty * d.alt_uom_size
			elif self.filters.qty_field == "Stock Qty":
				d.uom = d.stock_uom
				d.completed_qty = d.completed_qty * d.conversion_factor
			else:
				d.planned_qty = d.planned_qty / d.conversion_factor if d.conversion_factor else 0

			d["rate"] = d["amount"] / d["qty"] if d["qty"] else d["rate"]

			d["remaining_qty"] = d["qty"] - d["completed_qty"]
			d["actual_qty"] = flt(stock_qty_map.get((d.item_code, d.warehouse)))

			schedule_date = getdate(d.get("schedule_date") or d.get("transaction_date") or today_date)
			d["delay_days"] = max((today_date - schedule_date).days, 0)

			d["disable_item_formatter"] = cint(self.show_item_name)
			d["disable_party_name_formatter"] = cint(self.show_party_name)

			if d.get("project"):
				self.has_project = True
			if d.get("branch"):
				self.has_branch = True
			if d.get("cost_center"):
				self.has_cost_center = True
			if d.planned_qty:
				self.has_planned_qty = True
			if d.product_bundle:
				self.has_product_bundle = True

	def get_planned_qty_map(self):
		# What the order rows' own Work Orders will produce, as in Stock Projected Qty's Planned (SO)
		if self.filters.doctype != "Sales Order" or not self.data:
			return {}

		covered_rows = get_sales_order_items_covered_by_production(sales_order_items=[d.order_item for d in self.data])
		return {d.sales_order_item: flt(d.qty) for d in covered_rows}

	def get_stock_qty_map(self):
		stock_qty_data = []

		item_warehouse_list = list(set([(d.item_code, d.warehouse) for d in self.data]))
		if item_warehouse_list:
			stock_qty_data = frappe.db.sql("""
				select item_code, warehouse, sum(actual_qty) as actual_qty
				from `tabBin`
				where (item_code, warehouse) in %s
				group by item_code, warehouse
			""", [item_warehouse_list], as_dict=1)

		stock_qty_map = {}
		for d in stock_qty_data:
			key = (d.item_code, d.warehouse)
			stock_qty_map[key] = d.actual_qty

		return stock_qty_map

	def get_columns(self):
		columns = [
			{
				"label": _("Order Date"),
				"fieldname": "transaction_date",
				"fieldtype": "Date",
				"width": 80,
			},
			{
				"label": _(self.filters.doctype),
				"fieldname": "name",
				"fieldtype": "Link",
				"options": self.filters.doctype,
				"width": 140,
			},
			{
				"label": _(self.filters.party_type),
				"fieldname": "party",
				"fieldtype": "Link",
				"options": self.filters.party_type,
				"width": 80 if self.show_party_name else 150,
			},
			{
				"label": _(self.filters.party_type) + " Name",
				"fieldname": "party_name",
				"fieldtype": "Data",
				"width": 150,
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
				"label": _("Product Bundle"),
				"fieldname": "product_bundle",
				"fieldtype": "Data",
				"width": 120,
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
				"width": 100,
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
				"label": _("Delivered" if self.filters.doctype == "Sales Order" else "Received"),
				"fieldname": "completed_qty",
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
				"label": _("Planned"),
				"fieldname": "planned_qty",
				"fieldtype": "Float",
				"width": 80,
			},
			{
				"label": _("In Stock"),
				"fieldname": "actual_qty",
				"fieldtype": "Float",
				"width": 80,
			},
			{
				"label": _("Sales Person"),
				"fieldtype": "Data",
				"fieldname": "sales_person",
				"width": 150,
			},
			{
				"label": _("Scheduled Date"),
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
				"label": _("Rate"),
				"fieldname": "rate",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 100,
			},
			{
				"label": _("Amount"),
				"fieldname": "amount",
				"fieldtype": "Currency",
				"options": "currency",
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
			{
				"label": _("Territory"),
				"fieldtype": "Link",
				"fieldname": "territory",
				"options": "Territory",
				"width": 100,
			},
		]

		if not self.show_item_name:
			columns = [c for c in columns if c["fieldname"] != "item_name"]
		if not self.show_party_name:
			columns = [c for c in columns if c["fieldname"] != "party_name"]

		if self.filters.party_type != "Customer":
			columns = [c for c in columns if c["fieldname"] not in ("sales_person", "territory")]

		if not self.has_planned_qty:
			columns = [c for c in columns if c["fieldname"] != "planned_qty"]
		if not self.has_product_bundle:
			columns = [c for c in columns if c["fieldname"] != "product_bundle"]
		if not self.has_project:
			columns = [c for c in columns if c["fieldname"] != "project"]
		if not self.has_branch:
			columns = [c for c in columns if c["fieldname"] != "branch"]
		if not self.has_cost_center:
			columns = [c for c in columns if c["fieldname"] != "cost_center"]

		return columns
