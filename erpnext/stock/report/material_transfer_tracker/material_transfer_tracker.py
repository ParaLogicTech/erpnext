import frappe
from frappe import _

from erpnext.stock.report.material_issue_tracker.material_issue_tracker import get_stock_entry_fields
from erpnext.stock.report.order_tracker import OrderTracker, get_dimension_fields, get_request_fields

SEND_TARGET_WAREHOUSE = "if(p.purpose = 'Send to Warehouse', p.to_warehouse, i.t_warehouse)"


def execute(filters=None):
	return MaterialTransferTracker(filters).run()


class MaterialTransferTracker(OrderTracker):
	reference_fields = ("sales_order", "project", "cost_center")
	line_fields = ("from_warehouse", "warehouse", "from_branch", "to_branch")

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
					"pending": "To Send",
				},
				"fields": {
					**get_request_fields(),
					"from_warehouse": "p.from_warehouse",
					"from_branch": get_warehouse_branch("p.from_warehouse"),
					"to_branch": get_warehouse_branch("i.warehouse"),
				},
				"conditions": ["p.material_request_type = 'Material Transfer'"],
				"document_filter": "material_request",
				"optional": True,
				# A stopped request's sent stock is still in transit
				"pending_conditions": ["i.received_qty < i.stock_qty"],
				"warehouse_fields": ["i.warehouse", "p.from_warehouse"],
			},
			{
				"key": "send",
				"doctype": "Stock Entry",
				"item_doctype": "Stock Entry Detail",
				"labels": {
					"document": "Send Entry",
					"date": "Sent On",
					"qty": "Sent",
					"days": "Days to Send",
					"pending": "In Transit",
				},
				# A Send entry's lines go to the transit warehouse, the entry's target is where they are received
				"fields": {
					**get_stock_entry_fields(),
					"warehouse": SEND_TARGET_WAREHOUSE,
					"from_warehouse": "i.s_warehouse",
					"from_branch": get_warehouse_branch("i.s_warehouse"),
					"to_branch": get_warehouse_branch(SEND_TARGET_WAREHOUSE),
					"line_warehouse": "i.t_warehouse",
					"line_to_branch": get_warehouse_branch("i.t_warehouse"),
					"purpose": "p.purpose",
				},
				"link_field": "i.material_request_item",
				"link_document_field": "i.material_request",
				"conditions": ["p.purpose in ('Send to Warehouse', 'Material Transfer')"],
				"pending_conditions": ["p.purpose = 'Send to Warehouse'", "i.transferred_qty < i.qty"],
				"warehouse_fields": [SEND_TARGET_WAREHOUSE, "i.s_warehouse"],
				"can_start": True,
			},
			{
				"key": "receive",
				"doctype": "Stock Entry",
				"item_doctype": "Stock Entry Detail",
				"labels": {
					"document": "Receive Entry",
					"date": "Received On",
					"qty": "Received",
					"days": "Days to Receive",
					"completed": "Received",
				},
				"fields": {
					"date": "p.posting_date",
					"qty": "i.stock_qty",
					"item_code": "i.item_code",
					"item_name": "i.item_name",
					"warehouse": "i.t_warehouse",
					"from_warehouse": "i.s_warehouse",
					"from_branch": get_warehouse_branch("i.s_warehouse"),
					"to_branch": get_warehouse_branch("i.t_warehouse"),
					"company": "p.company",
					**get_dimension_fields("Stock Entry", "Stock Entry Detail"),
				},
				"link_field": "i.ste_detail",
				"link_document_field": "i.against_stock_entry",
				"conditions": ["p.purpose = 'Receive at Warehouse'"],
			},
		]

	def get_filter_conditions(self, stage):
		conditions = super().get_filter_conditions(stage)

		# A transfer concerns the branches on both sides: its request's branch decides neither
		branch_fields = (stage.fields["from_branch"], stage.fields["to_branch"])
		if self.filters.branch:
			conditions.append("({0} = %(branch)s or {1} = %(branch)s)".format(*branch_fields))

		if permitted_branches := get_permitted_branches(stage.doctype):
			values = ", ".join(frappe.db.escape(branch) for branch in permitted_branches)
			conditions.append("({0} in ({2}) or {1} in ({2}) or (ifnull({0}, '') = '' and ifnull({1}, '') = ''))".format(
				*branch_fields, values))

		return conditions

	def get_line_value(self, root, line, fieldname):
		# A Send line goes into the transit warehouse: the entry's target is the transfer's, shown on its first row
		if line is not root and line.get("line_warehouse"):
			if fieldname == "warehouse":
				return line.line_warehouse
			if fieldname == "to_branch":
				return line.line_to_branch

		return super().get_line_value(root, line, fieldname)

	def get_child_lines(self, stage, parent_lines):
		lines = super().get_child_lines(stage, parent_lines)

		# A Material Transfer entry sends and receives at once
		if stage.key == "receive":
			for d in parent_lines:
				if d.purpose == "Material Transfer":
					lines.append(frappe._dict(d, parent_line=d.line, is_root=0))

		return lines

	def get_date_stage_sources(self, stage):
		# A Material Transfer entry's lines are received too
		if stage.key == "receive":
			send = self.stages[self.stage_keys.index("send")]
			return [stage, frappe._dict(send, conditions=["p.purpose = 'Material Transfer'"])]

		return super().get_date_stage_sources(stage)

	def get_warehouse_columns(self):
		return [
			{"label": _("From Warehouse"), "fieldname": "from_warehouse", "fieldtype": "Link", "options": "Warehouse",
				"width": 120},
			{"label": _("To Warehouse"), "fieldname": "warehouse", "fieldtype": "Link", "options": "Warehouse",
				"width": 120},
		]

	def get_reference_columns(self):
		# Branch User Permissions are matched on either side in the query, not on one of these columns
		return [
			{"label": _("Sales Order"), "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order",
				"width": 110},
			{"label": _("Project"), "fieldname": "project", "fieldtype": "Link", "options": "Project", "width": 100},
			{"label": _("From Branch"), "fieldname": "from_branch", "fieldtype": "Link", "options": "Branch",
				"width": 100, "ignore_user_permissions": 1},
			{"label": _("To Branch"), "fieldname": "to_branch", "fieldtype": "Link", "options": "Branch",
				"width": 100, "ignore_user_permissions": 1},
			{"label": _("Cost Center"), "fieldname": "cost_center", "fieldtype": "Link", "options": "Cost Center",
				"width": 120},
		]


def get_warehouse_branch(warehouse_field):
	return f"(select branch from `tabWarehouse` where name = {warehouse_field})"


def get_permitted_branches(doctype):
	user_permissions = frappe.permissions.get_user_permissions(frappe.session.user).get("Branch") or []
	return [d.get("doc") for d in user_permissions if not d.get("applicable_for") or d.get("applicable_for") == doctype]
