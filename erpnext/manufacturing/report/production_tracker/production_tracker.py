import frappe
from frappe import _
from frappe.utils import date_diff, flt, getdate

from erpnext.stock.report.order_tracker import (
	QTY_PRECISION,
	OrderTracker,
	get_dimension_fields,
	get_line_field,
	get_request_fields,
)

# A Work Order's progress shows as its own quantities and dates, not as rows for its entries and slips
PROGRESS_QTY_FIELDS = ("transferred_qty", "produced_qty", "process_loss_qty", "packed_qty", "rejected_qty", "reconciled_qty")
LABEL_ORDER = ("To Plan", "To Produce", "To Pack", "Completed")


def execute(filters=None):
	return ProductionTracker(filters).run()


class ProductionTracker(OrderTracker):
	reference_fields = ("customer", "customer_name", "sales_order", "project", "branch", "cost_center")
	show_order_qty = False
	stages_hook = "update_production_tracker_stages"

	def __init__(self, filters=None):
		super().__init__(filters)
		self.show_customer_name = frappe.defaults.get_global_default("cust_master_name") == "Naming Series"

		# Made from an order (by the Work Order field its source names) or a request, the order first
		work_order = self.stages[self.stage_keys.index("work_order")]
		self.order_sources = self.stages[self.stage_keys.index("order")].sources if "order" in self.stage_keys else []
		work_order.parent_links = [
			*(("order", f"p.{source.work_order_field}") for source in self.order_sources),
			("request", "p.material_request_item"),
		]
		work_order.root_conditions = [f"ifnull(p.{source.work_order_field}, '') = ''" for source in self.order_sources]

		# Work Orders with a material transfer, a Manufacture entry or a Packing Slip within the dates
		self.progress_sources = {
			"transfer": frappe._dict(work_order, date_condition="""p.name in (select se.work_order
				from `tabStock Entry` se
				where se.docstatus = 1 and se.purpose = 'Material Transfer for Manufacture'
					and se.posting_date between %(from_date)s and %(to_date)s)"""),
			"production": frappe._dict(work_order, date_condition="""p.name in (select se.work_order
				from `tabStock Entry` se
				where se.docstatus = 1 and se.purpose = 'Manufacture'
					and se.posting_date between %(from_date)s and %(to_date)s)"""),
			"packing": frappe._dict(work_order, date_condition="""p.name in (select psi.work_order
				from `tabPacking Slip Item` psi
				inner join `tabPacking Slip` ps on ps.name = psi.parent
				where ps.docstatus = 1 and ifnull(psi.source_packing_slip, '') = ''
					and ps.posting_date between %(from_date)s and %(to_date)s)"""),
		}
		if self.filters.date_based_on in self.progress_sources:
			self.date_stages = [work_order]

	def get_stages(self):
		return [
			{
				"key": "request",
				"doctype": "Material Request",
				"item_doctype": "Material Request Item",
				"labels": {
					"document": "Material Request",
					"date": "Request Date",
					"qty": "Requested",
					"pending": "To Plan",
				},
				"fields": {
					**get_request_fields(),
					"customer": "(select customer from `tabSales Order` where name = i.sales_order)",
					"customer_name": "(select customer_name from `tabSales Order` where name = i.sales_order)",
				},
				"conditions": ["p.material_request_type = 'Manufacture'"],
				"document_filter": "material_request",
				"optional": True,
				"pending_conditions": ["""(i.ordered_qty < i.stock_qty or exists(select wo.name
					from `tabWork Order` wo
					where wo.material_request_item = i.name and wo.docstatus = 1
						and wo.status in ('Not Started', 'In Process', 'To Pack')))"""],
			},
			{
				# Customers' orders from other apps, added as sources by the stages hook. A source also names the Work
				# Order field holding its line (work_order_field), and has a status field (Completed: its rest done).
				"key": "order",
				"doctype": None,
				"item_doctype": None,
				"labels": {
					"document": "Order",
					"date": "Ordered On",
					"qty": "Ordered",
					"days": "Days to Order",
					"pending": "To Plan",
					"stopped": "Closed",
				},
				"sources": [],
				"optional": True,
				"can_start": True,
			},
			{
				"key": "work_order",
				"doctype": "Work Order",
				"item_doctype": None,
				"labels": {
					"document": "Work Order",
					"date": "Planned On",
					"qty": "Planned",
					"days": "Days to Plan",
					"pending": "To Produce",
					"completed": "Completed",
				},
				"fields": {
					"date": "p.transaction_date",
					"qty": "p.qty",
					"item_code": "p.production_item",
					"item_name": "p.item_name",
					"warehouse": "p.fg_warehouse",
					"company": "p.company",
					"uom": "p.stock_uom",
					"stock_uom": "p.stock_uom",
					"conversion_factor": "1",
					"alt_uom": "im.alt_uom",
					"alt_uom_size": "im.alt_uom_size",
					"schedule_date": """ifnull(p.expected_delivery_date,
						(select delivery_date from `tabSales Order Item` where name = p.sales_order_item))""",
					"customer": "p.customer",
					"customer_name": "p.customer_name",
					"sales_order": "p.sales_order",
					**get_dimension_fields("Work Order", None),
					"stopped": "p.status = 'Stopped'",
					"production_status": "p.production_status",
					"packing_status": "p.packing_status",
					"subcontracting_status": "p.subcontracting_status",
					"packing_slip_required": "p.packing_slip_required",
					"transferred_qty": "p.material_transferred_for_manufacturing",
					# Subcontracted quantities received count as produced, as on the Work Order
					"produced_qty": "p.completed_qty",
					"process_loss_qty": "p.process_loss_qty",
					"packed_qty": "p.packed_qty",
					"rejected_qty": "p.rejected_qty",
					"reconciled_qty": "p.reconciled_qty",
					"transfer_date": """(select max(se.posting_date)
						from `tabStock Entry` se
						where se.work_order = p.name and se.docstatus = 1
							and se.purpose = 'Material Transfer for Manufacture')""",
					"production_date": """ifnull(p.actual_end_date, (select max(se.posting_date)
						from `tabStock Entry` se
						where se.work_order = p.name and se.docstatus = 1 and se.purpose = 'Manufacture'))""",
					"packing_date": "p.last_packing_date",
				},
				"link_field": "p.material_request_item",
				"link_document_field": "p.material_request",
				"pending_conditions": ["p.status in ('Not Started', 'In Process', 'To Pack')"],
				"can_start": True,
			},
		]

	def get_lines(self):
		super().get_lines()

		if not self.date_stages or not self.lines["work_order"]:
			return

		for key, source in self.progress_sources.items():
			names = frappe.db.sql_list(f"""
				select p.name
				from `tabWork Order` p
				where p.name in %(names)s and {source.date_condition}
			""", {
				"names": [d.line for d in self.lines["work_order"]],
				"from_date": self.filters.from_date or "1900-01-01",
				"to_date": self.filters.to_date or "2999-12-31",
			})
			names = set(names)
			for d in self.lines["work_order"]:
				d[f"{key}_in_range"] = d.line in names

	def get_date_stage_sources(self, stage):
		if stage.key != "work_order":
			return super().get_date_stage_sources(stage)
		if self.filters.date_based_on == "activity":
			return [stage, *self.progress_sources.values()]
		if self.filters.date_based_on in self.progress_sources:
			return [self.progress_sources[self.filters.date_based_on]]
		return [stage]

	def is_in_date_range(self, share):
		if not self.date_stages:
			return True

		work_order = share.path.get("work_order")
		keys = [key for key in self.progress_sources if self.filters.date_based_on in ("activity", key)]
		if work_order and any(work_order.get(f"{key}_in_range") for key in keys):
			return True
		if self.filters.date_based_on in self.progress_sources:
			return False

		return super().is_in_date_range(share)

	def is_pending_stage_selected(self):
		return self.filters.stage == "To Pack" or super().is_pending_stage_selected()

	def is_document_selected(self):
		return bool(self.filters.work_order) or super().is_document_selected()

	def get_filter_conditions(self, stage):
		conditions = super().get_filter_conditions(stage)

		# The chains through the Work Order, from its order or request on
		if self.filters.work_order:
			if stage.key == "request":
				conditions.append("""exists(select wo.name from `tabWork Order` wo
					where wo.material_request_item = i.name and wo.name = %(work_order)s)""")
			elif stage.key == "order":
				conditions.append(f"""exists(select wo.name from `tabWork Order` wo
					where wo.{stage.work_order_field} = {get_line_field(stage)} and wo.name = %(work_order)s)""")
			else:
				conditions.append("p.name = %(work_order)s")

		return conditions

	def get_child_lines(self, stage, parent_lines):
		if stage.key != "work_order":
			return super().get_child_lines(stage, parent_lines)

		# Under its order, else its request
		lines = []
		linked_fields = []
		for key, field in stage.parent_links:
			link_stage = frappe._dict(stage, link_field=field,
				link_document_field="p.material_request" if key == "request" else None,
				conditions=[*(stage.get("conditions") or []), *(f"ifnull({d}, '') = ''" for d in linked_fields)])
			for d in super().get_child_lines(link_stage, self.lines.get(key)):
				d.parent_stage = key
				lines.append(d)
			linked_fields.append(field)

		return lines

	def set_share_status(self, share, root):
		super().set_share_status(share, root)
		# An order completed with a rest not planned: done, as the order counts it
		if share.end_stage == "order" and not share.stopped and share.lines[-1].get("status") == "Completed":
			share.pending_qty = 0
			share.stage_label = "Completed"
		if share.end_stage != "work_order":
			return

		work_order = share.lines[-1]
		done_qty = self.get_done_qty(work_order)
		share.stopped = 0
		share.pending_qty = 0

		# Stopping marks a Work Order produced and packed, whatever is left
		if work_order.stopped:
			share.stopped = flt(done_qty, QTY_PRECISION) < flt(work_order.qty, QTY_PRECISION)
			share.stage_label = "Stopped" if share.stopped else "Completed"
			return

		if work_order.production_status == "To Produce" or work_order.subcontracting_status == "To Receive":
			share.stage_label = "To Produce"
		elif work_order.packing_status == "To Pack":
			share.stage_label = "To Pack"
		else:
			share.stage_label = "Completed"
			return

		# Its own quantity, as the Work Order counts it: one made beyond its order or request, or one of several on a line
		share.pending_qty = max(flt(work_order.qty) - done_qty, 0)

	def get_done_qty(self, work_order):
		if work_order.packing_slip_required:
			return flt(work_order.packed_qty) + flt(work_order.rejected_qty) + flt(work_order.reconciled_qty)
		return flt(work_order.produced_qty) + flt(work_order.process_loss_qty)

	def get_label_order(self, share):
		if share.stopped:
			return len(LABEL_ORDER), share.stage_label
		return LABEL_ORDER.index(share.stage_label), share.stage_label

	def get_arrival_date(self, share):
		if share.stage_label != "Completed":
			return None

		work_order = share.path.get("work_order")
		if not work_order:
			return None

		return getdate(work_order.packing_date or work_order.production_date or work_order.date)

	def is_share_selected(self, share):
		work_order = share.path.get("work_order")
		if self.filters.work_order and (not work_order or work_order.document != self.filters.work_order):
			return False

		*ancestors, line = share.lines
		for fieldname in ("sales_order", "customer"):
			value = self.filters.get(fieldname)
			if value and self.get_inherited_value(line, ancestors, fieldname) != value:
				return False

		return super().is_share_selected(share)

	def get_row(self, root, line, ancestors, shares, own_line):
		row = super().get_row(root, line, ancestors, shares, own_line)

		work_orders = list({id(d): d for d in (share.path.get("work_order") for share in shares) if d}.values())
		if not work_orders:
			return row

		for fieldname in PROGRESS_QTY_FIELDS:
			qty = sum(flt(d.get(fieldname)) for d in work_orders)
			self.set_value(row, fieldname, self.convert_qty(qty, root) if qty else None)

		previous_date = max(getdate(d.date) for d in work_orders)
		for key in ("transfer", "production", "packing"):
			dates = [getdate(d.get(f"{key}_date")) for d in work_orders if d.get(f"{key}_date")]
			if dates:
				row[f"{key}_date"] = max(dates)
				row[f"{key}_days"] = date_diff(row[f"{key}_date"], previous_date)
				previous_date = row[f"{key}_date"]

		return row

	def get_columns(self):
		columns = super().get_columns()

		progress_qty_columns = [
			{"label": _("Transferred"), "fieldname": "transferred_qty", "fieldtype": "Float", "width": 80},
			{"label": _("Produced"), "fieldname": "produced_qty", "fieldtype": "Float", "width": 80},
			{"label": _("Process Loss"), "fieldname": "process_loss_qty", "fieldtype": "Float", "width": 80},
			{"label": _("Packed"), "fieldname": "packed_qty", "fieldtype": "Float", "width": 80},
			{"label": _("Rejected"), "fieldname": "rejected_qty", "fieldtype": "Float", "width": 80},
			{"label": _("Reconciled"), "fieldname": "reconciled_qty", "fieldtype": "Float", "width": 80},
		]
		progress_qty_columns = [c for c in progress_qty_columns
			if c["fieldname"] == "produced_qty" or c["fieldname"] in self.shown_fields]

		# Transfers and packing when a row has them, as not every Work Order transfers materials or is packed
		progress_date_columns = []
		for key, qty_field, date_label, days_label in [
			("transfer", "transferred_qty", "Transferred On", "Days to Transfer"),
			("production", "produced_qty", "Produced On", "Days to Produce"),
			("packing", "packed_qty", "Packed On", "Days to Pack"),
		]:
			if key == "production" or qty_field in self.shown_fields:
				progress_date_columns += [
					{"label": _(date_label), "fieldname": f"{key}_date", "fieldtype": "Date", "width": 90},
					{"label": _(days_label), "fieldname": f"{key}_days", "fieldtype": "Int", "width": 55,
						"disable_total": 1},
				]

		fieldnames = [c["fieldname"] for c in columns]
		# After the Work Order's date, or its days from the request when requests show
		i = fieldnames.index("work_order_days" if "work_order_days" in fieldnames else "work_order_date") + 1
		columns[i:i] = progress_date_columns
		i = fieldnames.index("work_order_qty") + 1
		columns[i:i] = progress_qty_columns

		return columns

	def get_reference_columns(self):
		columns = [
			{"label": _("Customer"), "fieldname": "customer", "fieldtype": "Link", "options": "Customer",
				"width": 100 if self.show_customer_name else 150},
		]
		if self.show_customer_name:
			columns.append({"label": _("Customer Name"), "fieldname": "customer_name", "fieldtype": "Data",
				"width": 150})

		return columns + [
			{"label": _("Sales Order"), "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order",
				"width": 110},
			{"label": _("Project"), "fieldname": "project", "fieldtype": "Link", "options": "Project", "width": 100},
			{"label": _("Branch"), "fieldname": "branch", "fieldtype": "Link", "options": "Branch", "width": 100},
			{"label": _("Cost Center"), "fieldname": "cost_center", "fieldtype": "Link", "options": "Cost Center",
				"width": 120},
		]
