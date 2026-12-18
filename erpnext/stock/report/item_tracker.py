import frappe
from frappe import _
from frappe.utils import cint, date_diff, flt, getdate

from erpnext.accounts.report.financial_statements import get_cost_centers_with_children
from erpnext.permissions import get_report_match_conditions

QTY_PRECISION = 9


class ItemTracker:
	"""Follows item lines through a chain of document stages. Each share of a line's quantity is a row at the furthest
	stage it reached, with the quantity counted in every stage column it passed, so column totals add up in both the
	flat and the tree view.

	A subclass returns its stages from get_stages(). A stage is a dict:
	- key, doctype, item_doctype (None when the document itself is the line)
	- labels: document, date, qty (its quantity column), days (from the previous stage), pending (the stage of a share
	  that stopped here), completed (for the last stage)
	- fields: SQL for the line's values: date, qty (stock UOM), item_code, item_name, warehouse, company, and on a stage
	  that can start a chain the root's uom, stock_uom, conversion_factor, alt_uom, alt_uom_size, schedule_date, stopped
	  (whether its document was stopped or closed) and the reference and line fields
	- link_field: the field holding the previous stage's line (None on the first stage); link_document_field: the one
	  holding its document, when only that one is indexed
	- conditions: always applied; root_conditions: when its lines start a chain; pending_conditions: narrow its root
	  lines when only pending rows are wanted
	- can_start: lines without a previous stage start a chain (always true for the first stage)
	- warehouse_fields: what the Warehouse filter matches on its root lines
	- document_filter: the filter that picks one of its documents, keeping only the chains starting at it
	"""

	# Every row's own document's value, else the nearest one's above it
	reference_fields = ()
	# The row's own line's in Tree View, the chain's first line's in the flat view
	line_fields = ("warehouse",)

	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or dict())
		self.filters.qty_field = self.filters.qty_field or "Stock Qty"
		self.show_item_name = frappe.defaults.get_global_default("item_naming_by") != "Item Name"
		self.stages = [frappe._dict(stage) for stage in self.get_stages()]
		self.stage_keys = [stage.key for stage in self.stages]
		self.shown_fields = set()

		if self.filters.get("project") and isinstance(self.filters.project, str):
			self.filters.project = [self.filters.project]
		if self.filters.cost_center:
			self.filters.cost_centers = get_cost_centers_with_children(self.filters.cost_center)

	def get_stages(self):
		raise NotImplementedError

	def run(self):
		self.get_lines()
		self.link_lines()
		self.prepare_data()
		columns = self.get_columns()

		return columns, self.data

	def get_lines(self):
		self.lines = {}

		previous_stage = None
		for i, stage in enumerate(self.stages):
			lines = []
			if not i or stage.can_start:
				lines += self.get_root_lines(stage)

			parent_lines = self.lines.get(previous_stage.key) if previous_stage else None
			if parent_lines:
				lines += self.get_child_lines(stage, parent_lines)

			for d in lines:
				d.stage = stage.key

			self.lines[stage.key] = lines
			previous_stage = stage

	def get_root_lines(self, stage):
		pending_only = self.is_pending_stage_selected()
		if pending_only and stage.key == self.stage_keys[-1]:
			return []

		conditions = list(stage.get("conditions") or []) + list(stage.get("root_conditions") or [])
		if stage.link_field:
			conditions.append(f"ifnull({stage.link_field}, '') = ''")
		if pending_only and stage.get("pending_conditions"):
			conditions += stage.pending_conditions

		conditions += self.get_filter_conditions(stage)

		lines = self.query_lines(stage, conditions, self.filters)
		for d in lines:
			d.is_root = 1

		return lines

	def is_pending_stage_selected(self):
		if not self.filters.stage:
			return False

		pending_stages = [stage.labels["pending"] for stage in self.stages if stage.labels.get("pending")]
		return self.filters.stage == "Pending" or self.filters.stage in pending_stages

	def get_child_lines(self, stage, parent_lines):
		conditions = list(stage.get("conditions") or [])
		conditions.append(f"{stage.link_field} in %(parent_lines)s")
		if stage.get("link_document_field"):
			conditions.append(f"{stage.link_document_field} in %(parent_documents)s")

		return self.query_lines(stage, conditions, {
			"parent_lines": [d.line for d in parent_lines],
			"parent_documents": list({d.document for d in parent_lines}),
		})

	def query_lines(self, stage, conditions, values):
		fields = {
			"line": "i.name" if stage.item_doctype else "p.name",
			"parent_line": stage.link_field or "NULL",
			"document": "p.name",
			"creation": "p.creation",
			"idx": "i.idx" if stage.item_doctype else "0",
			"brand": "im.brand",
			"item_group": "im.item_group",
			**stage.fields,
		}
		select = ",\n".join(f"{expr or 'NULL'} as `{fieldname}`" for fieldname, expr in fields.items())

		if stage.item_doctype:
			from_clause = f"`tab{stage.item_doctype}` i inner join `tab{stage.doctype}` p on p.name = i.parent"
		else:
			from_clause = f"`tab{stage.doctype}` p"

		conditions = ["p.docstatus = 1", *conditions]

		return frappe.db.sql(f"""
			select {select}
			from {from_clause}
			inner join `tabItem` im on im.name = {stage.fields["item_code"]}
			where {" and ".join(conditions)}
		""", values, as_dict=1)

	def get_filter_conditions(self, stage):
		conditions = []
		fields = stage.fields

		if self.filters.company:
			conditions.append(f"{fields['company']} = %(company)s")

		if self.filters.from_date:
			conditions.append(f"{fields['date']} >= %(from_date)s")
		if self.filters.to_date:
			conditions.append(f"{fields['date']} <= %(to_date)s")

		if self.filters.item_code:
			if frappe.db.get_value("Item", self.filters.item_code, "has_variants"):
				conditions.append("im.variant_of = %(item_code)s")
			else:
				conditions.append(f"{fields['item_code']} = %(item_code)s")

		if self.filters.item_group:
			lft, rgt = frappe.db.get_value("Item Group", self.filters.item_group, ["lft", "rgt"])
			conditions.append("""im.item_group in (select name from `tabItem Group`
				where lft >= {0} and rgt <= {1})""".format(lft, rgt))

		if self.filters.brand:
			conditions.append("im.brand = %(brand)s")

		if self.filters.get("warehouse"):
			lft, rgt = frappe.db.get_value("Warehouse", self.filters.warehouse, ["lft", "rgt"])
			warehouse_conditions = [
				f"{field} in (select name from `tabWarehouse` where lft >= {lft} and rgt <= {rgt})"
				for field in stage.get("warehouse_fields") or [fields["warehouse"]]
			]
			conditions.append("({0})".format(" or ".join(warehouse_conditions)))

		for document_stage in self.stages:
			fieldname = document_stage.get("document_filter")
			if fieldname and self.filters.get(fieldname):
				conditions.append(f"p.name = %({fieldname})s" if document_stage is stage else "1 = 0")

		if match_conditions := get_report_match_conditions(stage.doctype, alias="p"):
			conditions.append(match_conditions)

		return conditions

	def link_lines(self):
		self.roots = []

		lines_by_name = {}
		for stage in self.stages:
			for d in sorted(self.lines[stage.key], key=lambda d: (getdate(d.date), d.creation, d.idx)):
				d.children = []
				lines_by_name[stage.key, d.line] = d

				parent_stage = self.get_previous_stage_key(stage.key)
				parent = lines_by_name.get((parent_stage, d.parent_line)) if not d.is_root else None
				if parent:
					parent.children.append(d)
				elif d.is_root:
					self.roots.append(d)

		self.roots.sort(key=lambda d: (getdate(d.date), d.creation, d.idx))

	def get_previous_stage_key(self, stage_key):
		i = self.stage_keys.index(stage_key)
		return self.stage_keys[i - 1] if i else None

	def get_shares(self, node):
		"""Splits a line's quantity into shares by the furthest stage each reached, crediting this stage's column with
		at most the line's quantity: anything over it was fulfilled beyond what this stage asked for"""
		shares = []
		for child in node.children:
			shares += self.get_shares(child)

		passed_qty = sum(flt(child.qty) for child in node.children)
		remaining_qty = flt(flt(node.qty) - passed_qty, QTY_PRECISION)
		if remaining_qty > 0 or not shares:
			shares.append(frappe._dict({"qty": max(remaining_qty, 0), "path": {}, "stage_qty": {}}))

		available_qty = flt(node.qty)
		for share in shares:
			credit = flt(min(share.qty, max(available_qty, 0)), QTY_PRECISION)
			available_qty -= credit
			share.stage_qty[node.stage] = credit
			share.path[node.stage] = node

		return shares

	def prepare_data(self):
		self.data = []
		last_stage = self.stage_keys[-1]

		for root in self.roots:
			shares = self.get_shares(root)
			for share in shares:
				share.lines = [share.path[key] for key in self.stage_keys if key in share.path]
				share.end_stage = share.lines[-1].stage
				share.stage_label = self.get_stage_label(root, share.end_stage)
				share.pending_qty = 0
				if share.stage_label != "Stopped":
					share.pending_qty = max(share.stage_qty.get(root.stage, 0) - share.stage_qty.get(last_stage, 0), 0)

			# Filtered here, not in the query: a share's last document may differ from its first
			shares = [share for share in shares if self.is_stage_selected(share) and self.is_share_selected(share)]
			if not shares:
				continue

			if self.filters.tree_view:
				self.add_tree_rows(root, shares, root, 0)
			else:
				self.add_flat_rows(root, shares)

	def add_flat_rows(self, root, shares):
		"""A row for each part of the chain's first line, by the furthest document it reached"""
		counted_lines = set()
		for share in shares:
			*ancestors, line = share.lines
			row = self.get_row(root, line, ancestors, [share], root)
			self.set_document_quantities(row, root, share, counted_lines)
			self.data.append(row)

	def set_document_quantities(self, row, root, share, counted_lines):
		"""A flat row shows its documents' own quantities, each on the first row that reaches it so totals count it
		once. The first stage's is Order Qty."""
		for key in self.stage_keys[1:]:
			row[f"{key}_qty"] = None

		for line in share.lines:
			if line.stage != self.stage_keys[0] and id(line) not in counted_lines:
				counted_lines.add(id(line))
				row[f"{line.stage}_qty"] = self.convert_qty(line.qty, root)

	def is_share_selected(self, share):
		*ancestors, line = share.lines
		values = self.get_reference_values(line, ancestors)
		if self.filters.get("project") and "project" in values and values["project"] not in self.filters.project:
			return False
		if self.filters.branch and "branch" in values and values["branch"] != self.filters.branch:
			return False
		if self.filters.cost_center and "cost_center" in values and values["cost_center"] not in self.filters.cost_centers:
			return False
		return True

	def get_stage_label(self, root, end_stage):
		stage = self.stages[self.stage_keys.index(end_stage)]
		if end_stage == self.stage_keys[-1]:
			return stage.labels["completed"]
		if end_stage == root.stage and root.stopped:
			return "Stopped"
		return stage.labels["pending"]

	def is_stage_selected(self, share):
		if not self.filters.stage:
			return True
		if self.filters.stage == "Pending":
			return share.pending_qty > 0
		return share.stage_label == self.filters.stage

	def add_tree_rows(self, root, shares, line, indent, ancestors=()):
		line_shares = [share for share in shares if share.path.get(line.stage) is line]

		row = self.get_row(root, line, ancestors, line_shares, line)
		row.indent = indent
		row.reference_type = self.stages[self.stage_keys.index(line.stage)].doctype
		row.reference = line.document
		if line is not root:
			row._excludeFromTotal = 1
		self.data.append(row)

		for child in line.children:
			if any(share.path.get(child.stage) is child for share in line_shares):
				self.add_tree_rows(root, shares, child, indent + 1, (*ancestors, line))

	def get_row(self, root, line, ancestors, shares, own_line):
		"""A row for a line: the documents above it, the line's own values else the nearest ones above, and a summary of
		the shares through it. own_line gives the date, warehouses and quantities from its stage on: the line itself in
		Tree View, the chain's first line in the flat view, where a row stands for its whole chain."""
		row = frappe._dict({
			"date": own_line.date,
			"item_code": root.item_code,
			"item_name": root.item_name,
			"item_group": root.item_group,
			"brand": root.brand,
			"uom": self.get_uom(root),
			"order_qty": self.convert_qty(root.qty, root),
			"disable_item_formatter": cint(self.show_item_name),
		})

		for fieldname in self.line_fields:
			self.set_value(row, fieldname, self.get_line_value(root, own_line, fieldname))

		previous = None
		for d in (*ancestors, line):
			self.set_document_values(row, d, previous)
			previous = d
		self.set_later_stage_values(row, line, shares)

		for fieldname, value in self.get_reference_values(line, ancestors).items():
			self.set_value(row, fieldname, value)
		row.schedule_date = self.get_inherited_value(line, ancestors, "schedule_date")

		# The documents' own quantities: the line's, and the later lines' under it
		for key in self.stage_keys[self.stage_keys.index(own_line.stage):]:
			lines = list({id(share.path[key]): share.path[key] for share in shares if key in share.path}.values())
			row[f"{key}_qty"] = self.convert_qty(sum(flt(d.qty) for d in lines), root) if lines else None

		# A Tree View child row shows the quantities of the documents above it, as it shows their dates
		for d in ancestors:
			if self.stage_keys.index(d.stage) < self.stage_keys.index(own_line.stage):
				row[f"{d.stage}_qty"] = self.convert_qty(d.qty, root)

		pending_qty = sum(share.pending_qty for share in shares)
		row.pending_qty = self.convert_qty(pending_qty, root)
		row.stage = self.get_least_advanced_stage(shares)
		self.set_delay_days(row, root, pending_qty)

		return row

	def get_line_value(self, root, line, fieldname):
		return line.get(fieldname)

	def get_reference_values(self, line, ancestors):
		return {fieldname: self.get_inherited_value(line, ancestors, fieldname) for fieldname in self.reference_fields}

	def get_inherited_value(self, line, ancestors, fieldname):
		# A line's own value, else the nearest document's above it (a Send line has no Sales Order of its own)
		return next((d.get(fieldname) for d in (line, *reversed(ancestors)) if d.get(fieldname)), None)

	def set_value(self, row, fieldname, value):
		row[fieldname] = value
		if value:
			self.shown_fields.add(fieldname)

	def set_document_values(self, row, line, previous):
		row[f"{line.stage}_document"] = line.document
		row[f"{line.stage}_date"] = line.date
		if previous:
			row[f"{line.stage}_days"] = date_diff(line.date, previous.date)

	def set_later_stage_values(self, row, line, shares):
		"""The stages after a row's line: their document when there's only one, their latest date, and the days between
		the dates the row shows"""
		previous_date = line.date
		for key in self.stage_keys[self.stage_keys.index(line.stage) + 1:]:
			lines = list({id(share.path[key]): share.path[key] for share in shares if key in share.path}.values())
			if not lines:
				break

			if len(lines) == 1:
				row[f"{key}_document"] = lines[0].document

			date = max(getdate(d.date) for d in lines)
			row[f"{key}_date"] = date
			row[f"{key}_days"] = date_diff(date, previous_date)
			previous_date = date

	def get_least_advanced_stage(self, shares):
		labels = [self.get_label_order(share) for share in shares]
		return min(labels)[1] if labels else None

	def get_label_order(self, share):
		order = self.stage_keys.index(share.end_stage)
		if share.stage_label == "Stopped":
			order = len(self.stage_keys)
		return order, share.stage_label

	def set_delay_days(self, row, root, pending_qty):
		if pending_qty > 0:
			row.delay_days = max((getdate() - getdate(root.schedule_date or root.date)).days, 0)

	def get_uom(self, root):
		if self.filters.qty_field == "Contents Qty":
			return root.alt_uom or root.stock_uom
		if self.filters.qty_field == "Transaction Qty":
			return root.uom
		return root.stock_uom

	def convert_qty(self, stock_qty, root):
		if stock_qty is None:
			return None
		if self.filters.qty_field == "Contents Qty":
			return flt(stock_qty) * (flt(root.alt_uom_size) if root.alt_uom else 1)
		if self.filters.qty_field == "Transaction Qty":
			return flt(stock_qty) / root.conversion_factor if root.conversion_factor else 0
		return flt(stock_qty)

	def get_columns(self):
		columns = []
		if self.filters.tree_view:
			columns.append({"label": _("Reference"), "fieldname": "reference", "fieldtype": "Dynamic Link",
				"options": "reference_type", "width": 150, "sticky": 1})

		columns += [
			{"label": _("Date") if self.filters.tree_view else _("Order Date"), "fieldname": "date", "fieldtype": "Date",
				"width": 80},
			{"label": _("Item Code"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item",
				"width": 100 if self.show_item_name else 150},
		]
		if self.show_item_name:
			columns.append({"label": _("Item Name"), "fieldname": "item_name", "fieldtype": "Data", "width": 150})

		columns += self.get_warehouse_columns()
		columns += [
			{"label": _("UOM"), "fieldname": "uom", "fieldtype": "Link", "options": "UOM", "width": 50},
			# Repeated on a flat view's split rows, shown once per chain in Tree View
			{"label": _("Order Qty"), "fieldname": "order_qty", "fieldtype": "Float", "width": 80,
				"disable_total": cint(not self.filters.tree_view)},
		]

		for stage in self.stages[1:]:
			columns.append({"label": _(stage.labels["qty"]), "fieldname": f"{stage.key}_qty", "fieldtype": "Float",
				"width": 80})

		columns += [
			{"label": _("Pending"), "fieldname": "pending_qty", "fieldtype": "Float", "width": 80},
			{"label": _("Stage"), "fieldname": "stage", "fieldtype": "Data", "width": 90},
		]

		for stage in self.stages:
			columns += [
				{"label": _(stage.labels["document"]), "fieldname": f"{stage.key}_document", "fieldtype": "Link",
					"options": stage.doctype, "width": 115},
				{"label": _(stage.labels["date"]), "fieldname": f"{stage.key}_date", "fieldtype": "Date", "width": 90},
			]

		columns.append({"label": _("Required By"), "fieldname": "schedule_date", "fieldtype": "Date", "width": 90})
		for stage in self.stages[1:]:
			columns.append({"label": _(stage.labels["days"]), "fieldname": f"{stage.key}_days", "fieldtype": "Int",
				"width": 80, "disable_total": 1})
		columns.append({"label": _("Delay Days"), "fieldname": "delay_days", "fieldtype": "Int", "width": 80,
			"disable_total": 1})

		columns += [c for c in self.get_reference_columns() if c["fieldname"] in self.shown_fields]
		columns += [
			{"label": _("Item Group"), "fieldname": "item_group", "fieldtype": "Link", "options": "Item Group",
				"width": 90},
			{"label": _("Brand"), "fieldname": "brand", "fieldtype": "Link", "options": "Brand", "width": 60},
		]

		return columns

	def get_warehouse_columns(self):
		return [{"label": _("Warehouse"), "fieldname": "warehouse", "fieldtype": "Link", "options": "Warehouse",
			"width": 150}]

	def get_reference_columns(self):
		return []
