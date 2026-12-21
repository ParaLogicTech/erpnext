from functools import partial

import frappe
from frappe import _, unscrub
from frappe.utils import cint, date_diff, flt, getdate

from erpnext.accounts.report.financial_statements import get_cost_centers_with_children
from erpnext.accounts.report.utils import get_item_or_document_field, validate_date_range
from erpnext.permissions import get_report_match_conditions

QTY_PRECISION = 9


class OrderTracker:
	"""Follows item lines through a chain of document stages. Each share of a line's quantity is a row at the furthest
	stage it reached. Quantity columns show each document's own quantity once, so column totals add up in both the flat
	and the tree view.

	A subclass returns its stages from get_stages(). A stage is a dict:
	- key, doctype, item_doctype (None when the document itself is the line)
	- labels: document, date, qty (its quantity column), days (from the previous stage), pending (the stage of a share
	  that stopped here), stopped (of one stopped here at a stopped or closed document, default Stopped), completed (for
	  the last stage)
	- fields: SQL for the line's values: date, qty (stock UOM), item_code, item_name, warehouse, company, stopped
	  (whether its document was stopped or closed), and on a stage that can start a chain the root's uom, stock_uom,
	  conversion_factor, alt_uom, alt_uom_size, schedule_date and the reference and line fields
	- link_field: the field holding the previous stage's line (None on the first stage); link_document_field: the one
	  holding its document, when only that one is indexed
	- conditions: always applied; root_conditions: when its lines start a chain; pending_conditions: narrow its root
	  lines when only pending rows are wanted (a stage without a pending label has none to find)
	- can_start: lines without a previous stage start a chain (always true for the first stage)
	- warehouse_fields: what the Warehouse filter matches on its root lines
	- document_filter: the filter that picks one of its documents, keeping only the chains starting at it
	- parent_links: (stage key, field) pairs holding its parent line, first set first, when it may skip a stage; the
	  previous stage's link_field by default
	- optional: its columns show only when a row has one of its documents, for a stage few chains use
	- sources: stage-like dicts (doctype, item_doctype, fields, conditions, ...) for a stage whose lines come from
	  documents of several types; a stage left with none (no app added one) is dropped

	stages_hook names the hook whose functions get the stages to change, add or fill in (other apps' sources).
	link_filters_hook names the hook listing other apps' link fields that filter the chains by the document their first
	line names (the fields their filters set).

	The date_based_on filter picks what the date range applies to: the chain's first line (start), a stage's lines, or
	any line (activity). For stages, the chains are found from their lines in the range up, and only their parts
	through such a line are shown. A pending stage filter on start or activity shows all pending parts up to To Date.

	parallel_billing: the stages after the arrival stage may come before it; a part billed before it arrived stays
	pending at the last stage.
	"""

	# Every row's own document's value, else the nearest one's above it
	reference_fields = ()
	# The row's own line's in Tree View, the chain's first line's in the flat view
	line_fields = ("warehouse",)
	# Order Qty (the chain's first line's, on every row) in place of the first stage's own column
	show_order_qty = True
	# The flat view's first column: the chain's first line's date
	first_date_label = "Start Date"
	# Tree View's first column: wide enough for its documents' names and indents
	reference_width = 150
	# The stage whose date ends a delay (the item arriving), the last stage by default
	arrival_stage = None
	parallel_billing = False
	stages_hook = None
	link_filters_hook = None

	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or dict())
		self.filters.qty_field = self.filters.qty_field or "Stock Qty"
		self.show_item_name = frappe.defaults.get_global_default("item_naming_by") != "Item Name"
		self.stages = self.prepare_stages(self.get_stages())
		self.link_filters = frappe.get_hooks(self.link_filters_hook) if self.link_filters_hook else []
		self.stage_keys = [stage.key for stage in self.stages]
		self.shown_fields = set()

		if self.filters.get("project") and isinstance(self.filters.project, str):
			self.filters.project = [self.filters.project]
		if self.filters.cost_center:
			self.filters.cost_centers = get_cost_centers_with_children(self.filters.cost_center)

		# A project's or document's chains are few enough to read whatever their dates
		validate_date_range(self.filters, {
			"project": "Project",
			**{fieldname: unscrub(fieldname) for fieldname in self.get_document_filters()},
		})
		self.date_range = (self.filters.from_date or getdate("1900-01-01"), self.filters.to_date or getdate("2999-12-31"))
		self.date_stages = []
		if self.filters.date_based_on == "activity" and not self.is_pending_stage_selected():
			self.date_stages = self.stages
		elif self.filters.date_based_on in self.stage_keys[1:]:
			self.date_stages = [self.stages[self.stage_keys.index(self.filters.date_based_on)]]

	def get_stages(self):
		raise NotImplementedError

	def prepare_stages(self, stages):
		for method in frappe.get_hooks(self.stages_hook) if self.stages_hook else []:
			frappe.get_attr(method)(stages)

		prepared = []
		for stage in stages:
			stage = frappe._dict(stage)
			if stage.get("sources") is not None:
				if not stage.sources:
					continue
				stage.sources = [frappe._dict(stage, sources=None, **source) for source in stage.sources]
			prepared.append(stage)

		return prepared

	def get_sources(self, stage):
		return stage.get("sources") or [stage]

	def run(self):
		self.get_lines()
		self.link_lines()
		self.prepare_data()
		columns = self.get_columns()

		return columns, self.data

	def get_lines(self):
		self.lines = {}
		# A picked document or project finds its own chains faster; their dates and references are checked on the rows
		root_lines = None
		if self.get_reference_filters():
			root_lines = self.get_reference_root_line_names()
		elif self.date_stages and not self.is_document_selected():
			root_lines = self.get_root_line_names(self.date_stages, self.get_date_conditions)
		self.filters.root_lines = root_lines

		previous_stage = None
		for i, stage in enumerate(self.stages):
			lines = []
			if not i or stage.can_start:
				lines += self.get_root_lines(stage)

			if previous_stage:
				lines += self.get_child_lines(stage, self.lines[previous_stage.key])

			for d in lines:
				d.stage = stage.key

			self.lines[stage.key] = lines
			previous_stage = stage

	def get_root_lines(self, stage):
		if stage.get("sources"):
			return [d for source in stage.sources for d in self.get_root_lines(source)]

		pending_only = self.is_pending_stage_selected()
		if pending_only and not stage.labels.get("pending"):
			return []

		conditions = list(stage.get("conditions") or []) + list(stage.get("root_conditions") or [])
		if stage.link_field:
			conditions.append(f"ifnull({stage.link_field}, '') = ''")
		if pending_only and stage.get("pending_conditions"):
			conditions += stage.pending_conditions

		conditions += self.get_filter_conditions(stage)
		if self.filters.root_lines is not None:
			if not self.filters.root_lines:
				return []
			conditions.append(f"{get_line_field(stage)} in %(root_lines)s")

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
		if stage.get("sources"):
			return [d for source in stage.sources if source.link_field
				for d in self.get_child_lines(source, parent_lines)]

		if not parent_lines:
			return []

		conditions = list(stage.get("conditions") or [])
		conditions.append(f"{stage.link_field} in %(parent_lines)s")
		if stage.get("link_document_field"):
			conditions.append(f"{stage.link_document_field} in %(parent_documents)s")

		return self.query_lines(stage, conditions, {
			"parent_lines": [d.line for d in parent_lines],
			"parent_documents": list({d.document for d in parent_lines}),
		})

	def get_root_line_names(self, stages, get_conditions):
		"""The first lines of the chains with a line at the stages meeting any of the conditions, found from those lines
		up"""
		sources = [source for stage in stages for source in self.get_date_stage_sources(stage)]
		lines = []
		for source in sources:
			for condition in get_conditions(source):
				conditions = [condition, *(source.get("conditions") or [])]
				if self.filters.company:
					conditions.append(f"{source.fields['company']} = %(company)s")
				if self.filters.item_code:
					conditions.append(f"{source.fields['item_code']} = %(item_code)s")
				lines += self.query_parent_links(source, conditions, {
					"from_date": self.filters.from_date or "1900-01-01",
					"to_date": self.filters.to_date or "2999-12-31",
					"company": self.filters.company,
					"item_code": self.filters.item_code,
					"project": self.filters.get("project"),
					"branch": self.filters.branch,
					"cost_centers": self.filters.get("cost_centers"),
					"from_creation": self.filters.get("from_creation"),
				})

		root_lines = set()
		while lines:
			parent_lines = {}
			for d in lines:
				if d.parent_stage:
					parent_lines.setdefault(d.parent_stage, set()).add(d.parent_line)
				else:
					root_lines.add(d.line)

			lines = []
			for key, names in parent_lines.items():
				for source in self.get_sources(self.stages[self.stage_keys.index(key)]):
					lines += self.query_parent_links(source, [f"{get_line_field(source)} in %(names)s"],
						{"names": list(names)})

		return list(root_lines)

	def get_date_conditions(self, source):
		return [source.get("date_condition") or f"{source.fields['date']} between %(from_date)s and %(to_date)s"]

	def get_reference_root_line_names(self):
		"""The chains through a line with each filter's value. By start date, of the lines created since the first chain
		in the dates started: a document is created after the one it was made from, whatever its date."""
		self.filters.from_creation = None
		if not self.date_stages and self.filters.from_date:
			self.filters.from_creation = self.get_first_creation()
			if not self.filters.from_creation:
				return []

		root_lines = None
		for fieldname, condition in self.get_reference_filters():
			names = self.get_root_line_names(self.stages, partial(self.get_reference_conditions, fieldname, condition))
			root_lines = names if root_lines is None else list(set(root_lines) & set(names))
		return root_lines

	def get_first_creation(self):
		creations = []
		sources = [source for i, stage in enumerate(self.stages) if not i or stage.can_start
			for source in self.get_sources(stage)]
		for source in sources:
			conditions = ["p.docstatus = 1", f"{source.fields['date']} between %(from_date)s and %(to_date)s"]
			if self.filters.company:
				conditions.append(f"{source.fields['company']} = %(company)s")
			creations += frappe.db.sql_list(f"""
				select min(p.creation)
				from `tab{source.doctype}` p
				where {" and ".join(conditions)}
			""", {
				"from_date": self.filters.from_date,
				"to_date": self.filters.to_date or "2999-12-31",
				"company": self.filters.company,
			})
		creations = [d for d in creations if d]
		return min(creations) if creations else None

	def get_reference_filters(self):
		# Pending rows and a picked document are checked once read
		if self.is_pending_stage_selected() or self.is_document_selected():
			return []

		filters = [("project", "in %(project)s", self.filters.get("project"))]
		# By another date, a branch's or cost center's chains are more than the dates' (a project's are few)
		if not self.date_stages:
			filters += [
				("branch", "= %(branch)s", self.filters.branch),
				("cost_center", "in %(cost_centers)s", self.filters.get("cost_centers")),
			]
		return [(fieldname, condition) for fieldname, condition, value in filters
			if value and fieldname in self.reference_fields]

	def get_reference_conditions(self, fieldname, condition, source):
		# The item's and the document's value apart, each by its own index: the rows are checked on their own value
		if not source.fields.get(fieldname):
			return []

		creation_condition = " and p.creation >= %(from_creation)s" if self.filters.from_creation else ""
		return [f"{alias}.{fieldname} {condition}{creation_condition}"
			for alias, doctype in (("i", source.item_doctype), ("p", source.doctype))
			if doctype and frappe.get_meta(doctype).has_field(fieldname)]

	def is_document_selected(self):
		return any(self.filters.get(fieldname) for fieldname in self.get_document_filters())

	def get_document_filters(self):
		document_filters = [source.document_filter for stage in self.stages for source in self.get_sources(stage)
			if source.get("document_filter")]
		return [*document_filters, *self.link_filters]

	def get_date_stage_sources(self, stage):
		"""The stage-like dicts whose lines are the stage's lines, for a subclass that finds them in more places. A source's
		date_condition, when it has one, finds its lines within the dates in place of its date field."""
		return self.get_sources(stage)

	def query_parent_links(self, stage, conditions, values):
		parent_links = stage.get("parent_links")
		if parent_links is None:
			parent_links = [(self.get_previous_stage_key(stage.key), stage.link_field)] if stage.link_field else []

		select = [f"{get_line_field(stage)} as line"]
		select += [f"{field} as link_{i}" for i, (key, field) in enumerate(parent_links)]
		if stage.item_doctype:
			from_clause = f"`tab{stage.item_doctype}` i inner join `tab{stage.doctype}` p on p.name = i.parent"
		else:
			from_clause = f"`tab{stage.doctype}` p"

		lines = frappe.db.sql(f"""
			select {", ".join(select)}
			from {from_clause}
			where {" and ".join(["p.docstatus = 1", *conditions])}
		""", values, as_dict=1)

		for d in lines:
			d.parent_stage, d.parent_line = next(((key, d.get(f"link_{i}")) for i, (key, field) in enumerate(parent_links)
				if d.get(f"link_{i}")), (None, None))

		return lines

	def query_lines(self, stage, conditions, values):
		fields = {
			"line": get_line_field(stage),
			"parent_line": stage.link_field or "NULL",
			"document": "p.name",
			"doctype": frappe.db.escape(stage.doctype),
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

		# Found by the date stage's dates instead; whatever is still pending, however old
		if not self.date_stages:
			if self.filters.from_date and not self.is_pending_stage_selected():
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

		for document_source in [source for document_stage in self.stages for source in self.get_sources(document_stage)]:
			fieldname = document_source.get("document_filter")
			if fieldname and self.filters.get(fieldname):
				conditions.append(f"p.name = %({fieldname})s" if document_source is stage else "1 = 0")

		for fieldname in self.link_filters:
			if self.filters.get(fieldname):
				conditions.append(self.get_link_filter_condition(stage, fieldname))

		if match_conditions := get_report_match_conditions(stage.doctype, alias="p"):
			conditions.append(match_conditions)

		return conditions

	def get_link_filter_condition(self, stage, fieldname):
		# On the line's item, else its document; a stage of documents without the field has none of its chains
		for alias, doctype in (("i", stage.item_doctype), ("p", stage.doctype)):
			if doctype and frappe.get_meta(doctype).has_field(fieldname):
				return f"{alias}.`{fieldname}` = %({fieldname})s"
		return "1 = 0"

	def link_lines(self):
		self.roots = []

		# A parent may be at a later stage (a delivery made from its invoice)
		lines_by_name = {}
		for stage in self.stages:
			for d in self.lines[stage.key]:
				d.children = []
				lines_by_name[stage.key, d.line] = d

		for stage in self.stages:
			for d in sorted(self.lines[stage.key], key=lambda d: (getdate(d.date), d.creation, d.idx)):
				# A line may skip a stage: an invoice against the order, without a receipt
				parent_stage = d.get("parent_stage") or self.get_previous_stage_key(stage.key)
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
		if self.parallel_billing:
			shares = self.pair_shares(node, shares)
			if self.is_before_arrival(node.stage):
				passed_qty = max(sum(self.get_track_qty(node, share, billing) for share in shares
					if not share.get("billed_beyond")) for billing in (0, 1))

		remaining_qty = flt(flt(node.qty) - passed_qty, QTY_PRECISION)
		if remaining_qty > 0 or not shares:
			shares += self.get_remainder_shares(node, max(remaining_qty, 0))

		# Furthest first: a proforma whose invoice was credited and billed again mustn't take the quantity
		if self.parallel_billing:
			shares.sort(key=self.get_share_progress, reverse=True)

		available_qty = flt(node.qty)
		credited_shares = []
		for share in shares:
			credit = flt(min(share.qty, max(available_qty, 0)), QTY_PRECISION)
			available_qty -= credit
			if self.is_billed_beyond_arrival(node, share, credit):
				# Billed beyond what's left here. Returned to its reopened order: the bill stays with it, as its document
				# counts it, and takes none of the order's quantity. Otherwise it pairs with another arrival.
				part, rest = self.split_share(share, credit) if credit > 0 else (None, share)
				if flt(node.get("stock_qty")) > flt(node.qty):
					rest.update({"settled": "Returned", "billed_beyond": True})
					rest.stage_qty[node.stage] = 0
					rest.path[node.stage] = node
				credited_shares += [part, rest] if part else [rest]
				share = part
				if not share:
					continue
			else:
				credited_shares.append(share)

			share.stage_qty[node.stage] = credit
			share.path[node.stage] = node

		return credited_shares

	def is_billed_beyond_arrival(self, node, share, credit):
		return (self.parallel_billing and node.stage == self.get_arrival_stage_key() and not node.is_root
			and flt(share.qty - credit, QTY_PRECISION) > 0
			and any(not self.is_before_arrival(key) and key != node.stage for key in share.path))

	def get_share_progress(self, share):
		if not share.path:
			return (1, 0, 0, -1)
		return (int(not share.get("billed_beyond")), int(self.stage_keys[-1] in share.path),
			int(self.get_arrival_stage_key() in share.path), self.stage_keys.index(self.get_last_key(share)))

	def get_remainder_shares(self, node, qty):
		# Returned without reopening its order: done with, as its document counts it
		returned_qty = min(flt(node.get("returned_qty")), qty)
		if returned_qty <= 0:
			return [frappe._dict({"qty": qty, "path": {}, "stage_qty": {}})]

		returned = frappe._dict({"qty": returned_qty, "path": {}, "stage_qty": {}, "settled": "Returned"})
		if qty > returned_qty:
			return [frappe._dict({"qty": flt(qty - returned_qty, QTY_PRECISION), "path": {}, "stage_qty": {}}), returned]
		return [returned]

	def get_arrival_stage_key(self):
		return self.arrival_stage or self.stage_keys[-1]

	def is_before_arrival(self, stage_key):
		return self.stage_keys.index(stage_key) < self.stage_keys.index(self.get_arrival_stage_key())

	def get_track_keys(self, node, share, billing):
		start = self.stage_keys.index(node.stage)
		arrival = self.stage_keys.index(self.get_arrival_stage_key())
		return [key for key in self.stage_keys if key in share.path
			and (self.stage_keys.index(key) > arrival if billing else start < self.stage_keys.index(key) <= arrival)]

	def get_track_qty(self, node, share, billing):
		keys = self.get_track_keys(node, share, billing)
		return share.stage_qty.get(keys[0], 0) if keys else 0

	def pair_shares(self, node, shares):
		# Only arrived with only billed, and a proforma with an invoice not made from it
		if self.is_before_arrival(node.stage):
			shares = self.pair(shares,
				lambda share: self.get_track_keys(node, share, 0) and not self.get_track_keys(node, share, 1),
				lambda share: self.get_track_keys(node, share, 1) and not self.get_track_keys(node, share, 0),
				lambda share: self.get_track_qty(node, share, 0),
				lambda share: self.get_track_qty(node, share, 1))

		last_stage = self.stage_keys[-1]
		for key in self.stage_keys[self.stage_keys.index(self.get_arrival_stage_key()) + 1:-1]:
			shares = self.pair(shares,
				lambda share, key=key: key in share.path and self.get_last_key(share) == key,
				lambda share, key=key: last_stage in share.path and key not in share.path,
				lambda share, key=key: share.stage_qty.get(key, 0),
				lambda share: share.stage_qty.get(last_stage, 0))

		return shares

	def get_last_key(self, share):
		return max(share.path, key=self.stage_keys.index)

	def pair(self, shares, is_first, is_second, get_first_qty, get_second_qty):
		first = [share for share in shares if not share.get("settled") and is_first(share)]
		second = [share for share in shares if not share.get("settled") and is_second(share)]
		if not first or not second:
			return shares

		unpaired_ids = {id(share) for share in first + second}
		paired = [share for share in shares if id(share) not in unpaired_ids]
		uncredited = []
		while first and second:
			first_qty = get_first_qty(first[0])
			second_qty = get_second_qty(second[0])
			if first_qty <= 0 or second_qty <= 0:
				uncredited.append(first.pop(0) if first_qty <= 0 else second.pop(0))
				continue

			qty = min(first_qty, second_qty)
			first_part, first[0] = self.split_share(first[0], qty)
			second_part, second[0] = self.split_share(second[0], qty)
			paired.append(frappe._dict({
				"qty": qty,
				"path": {**first_part.path, **second_part.path},
				"stage_qty": {**first_part.stage_qty, **second_part.stage_qty},
			}))
			first = [share for share in first if share]
			second = [share for share in second if share]

		return paired + first + second + uncredited

	def split_share(self, share, qty):
		part = frappe._dict({"qty": qty, "path": dict(share.path), "stage_qty": {}})
		rest = frappe._dict({"qty": flt(share.qty - qty, QTY_PRECISION), "path": dict(share.path), "stage_qty": {}})
		for key, credit in share.stage_qty.items():
			part.stage_qty[key] = flt(min(credit, qty), QTY_PRECISION)
			rest.stage_qty[key] = flt(credit - part.stage_qty[key], QTY_PRECISION)

		return part, rest if rest.qty > 0 else None

	def prepare_data(self):
		self.data = []

		for root in self.roots:
			shares = self.get_shares(root)
			for share in shares:
				share.lines = [share.path[key] for key in self.stage_keys if key in share.path]
				share.end_stage = share.lines[-1].stage
				self.set_share_status(share, root)

			# Filtered here, not in the query: a share's last document may differ from its first
			shares = [share for share in shares
				if self.is_stage_selected(share) and self.is_share_selected(share) and self.is_in_date_range(share)]
			if not shares:
				continue

			if self.filters.tree_view:
				self.add_tree_rows(root, shares, [root], 0)
			else:
				self.add_flat_rows(root, shares)

	def set_share_status(self, share, root):
		last_stage = self.stage_keys[-1]
		if self.parallel_billing:
			self.set_parallel_share_status(share, root)
		else:
			share.stopped = share.end_stage != last_stage and cint(share.lines[-1].stopped)
			share.stopped_stage = share.end_stage
			share.pending_qty = 0
			if not share.stopped:
				share.pending_qty = max(share.stage_qty.get(root.stage, 0) - share.stage_qty.get(last_stage, 0), 0)

		share.stage_label = self.get_stage_label(share)
		if self.parallel_billing:
			self.set_settled_status(share)

	def set_settled_status(self, share):
		# Reversed or returned in full: an invoice that updates stock takes the goods back too
		last_stage = self.stages[-1]
		last_line = share.path.get(last_stage.key)
		if last_line and flt(last_line.qty) <= 0:
			share.settled = last_stage.labels["reversed"]
		arrival_line = share.path.get(self.get_arrival_stage_key())
		if arrival_line and (arrival_line.document or arrival_line.get("update_stock")) and flt(arrival_line.qty) <= 0:
			share.settled = "Returned"

		if share.get("settled") or self.is_settled(share):
			share.stopped = 0
			share.pending_qty = 0
			share.stage_label = share.get("settled") or last_stage.labels["completed"]

	def is_settled(self, share):
		return False

	def set_parallel_share_status(self, share, root):
		# Ordered beyond the request, or arrived beyond the order, by a document of its own: as the document counts it
		ordered_qty = share.stage_qty.get(root.stage, 0)
		for line in share.lines:
			if line.document and self.is_before_arrival(line.stage):
				ordered_qty = max(ordered_qty, share.stage_qty.get(line.stage, 0))
		arrived_qty = share.stage_qty.get(self.get_arrival_stage_key(), 0)
		billed_qty = share.stage_qty.get(self.stage_keys[-1], 0)
		arrival_line = share.path.get(self.get_arrival_stage_key())
		expected_qty = max(ordered_qty, arrived_qty) if arrival_line and arrival_line.document else ordered_qty
		share.arrived = flt(arrived_qty - ordered_qty, QTY_PRECISION) >= 0
		share.billed = flt(billed_qty - expected_qty, QTY_PRECISION) >= 0

		waiting_line = None
		if not share.arrived:
			waiting_line = next((d for d in reversed(share.lines) if self.is_before_arrival(d.stage)
				or d.stage == self.get_arrival_stage_key()), share.lines[-1])
		elif not share.billed:
			waiting_line = share.lines[-1]

		share.stopped = cint(waiting_line and waiting_line.stopped)
		share.stopped_stage = waiting_line.stage if waiting_line else share.end_stage
		share.pending_qty = 0
		if not share.stopped:
			share.pending_qty = max(flt(expected_qty - min(arrived_qty, billed_qty), QTY_PRECISION), 0)

	def add_flat_rows(self, root, shares):
		"""A row for each part of the chain's first line, by the furthest document it reached"""
		counted_lines = set()
		for row_shares in self.group_shares(shares):
			*ancestors, line = row_shares[0].lines
			row = self.get_row(root, line, ancestors, row_shares, root)
			self.set_document_quantities(row, root, row_shares, counted_lines)
			self.data.append(row)

	def group_shares(self, shares):
		# A document splitting a line into several (by packing slip, warehouse or batch) gives one row
		groups = {}
		for share in shares:
			key = (share.stage_label, tuple(self.get_document_key(d) for d in share.lines))
			groups.setdefault(key, []).append(share)
		return list(groups.values())

	def group_lines(self, lines):
		groups = {}
		for d in lines:
			groups.setdefault(self.get_document_key(d), []).append(d)
		return list(groups.values())

	def get_document_key(self, line):
		# A line without a document of its own comes from a document's line of the same date
		return line.stage, line.doctype, line.document or getdate(line.date)

	def set_document_quantities(self, row, root, shares, counted_lines):
		"""A flat row shows its documents' own quantities, each on the first row that reaches it so totals count it
		once. Later rows get it as {stage}_qty_repeated, which the report script shows greyed."""
		for key in self.stage_keys:
			row[f"{key}_qty"] = None

		for key, lines in self.get_path_lines(shares).items():
			new_lines = [d for d in lines if id(d) not in counted_lines]
			if new_lines:
				row[f"{key}_qty"] = self.convert_qty(sum(flt(d.qty) for d in new_lines), root)
			else:
				row[f"{key}_qty_repeated"] = self.convert_qty(sum(flt(d.qty) for d in lines), root)
			counted_lines.update(id(d) for d in lines)

	def get_path_lines(self, shares):
		lines = {}
		for share in shares:
			for key, d in share.path.items():
				lines.setdefault(key, {})[id(d)] = d
		return {key: list(lines[key].values()) for key in self.stage_keys if key in lines}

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

	def is_in_date_range(self, share):
		if not self.date_stages:
			return True

		from_date, to_date = self.date_range
		lines = [share.path[stage.key] for stage in self.date_stages if stage.key in share.path]
		return any(from_date <= getdate(d.date) <= to_date for d in lines)

	def get_stage_label(self, share):
		if share.stopped:
			return self.stages[self.stage_keys.index(share.stopped_stage)].labels.get("stopped") or "Stopped"

		stage = self.stages[self.stage_keys.index(share.end_stage)]
		# Nothing left of what its line asked for (a part beyond it, or a line of no quantity)
		if self.parallel_billing and share.arrived and share.billed:
			return self.stages[-1].labels["completed"]
		if share.end_stage == self.stage_keys[-1]:
			if self.parallel_billing and not share.arrived:
				return stage.labels["pending"]
			return stage.labels["completed"]
		return stage.labels["pending"]

	def is_stage_selected(self, share):
		if not self.filters.stage:
			return True
		if self.filters.stage == "Pending":
			return share.pending_qty > 0
		# Every part that stopped at a stopped or closed document, whatever its stage's label
		if self.filters.stage == "Closed":
			return bool(share.stopped)
		return share.stage_label == self.filters.stage

	def add_tree_rows(self, root, shares, lines, indent, ancestors=(), has_parent_row=False):
		"""A row for a document's lines, and their children's rows below it"""
		line = lines[0]
		line_ids = {id(d) for d in lines}
		line_shares = [share for share in shares if id(share.path.get(line.stage)) in line_ids]

		# A line without a document of its own (a receipt made by its invoice) shows on its children's rows
		child_indent = indent
		if line.document:
			row = self.get_row(root, line, ancestors, line_shares, line)
			for fieldname in self.line_fields:
				if len({self.get_line_value(root, d, fieldname) for d in lines}) > 1:
					row[fieldname] = None
			row.indent = indent
			row.reference_type = line.doctype
			row.reference = line.document
			if has_parent_row:
				row._excludeFromTotal = 1
			self.data.append(row)
			child_indent += 1

		children = [child for d in lines for child in d.children
			if any(share.path.get(child.stage) is child for share in line_shares)]
		for child_lines in self.group_lines(children):
			self.add_tree_rows(root, shares, child_lines, child_indent, (*ancestors, line),
				has_parent_row or bool(line.document))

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
			"first_qty": self.convert_qty(root.qty, root),
			"disable_item_formatter": cint(self.show_item_name),
		})

		for fieldname in self.line_fields:
			self.set_value(row, fieldname, self.get_line_value(root, own_line, fieldname))

		# Days count from the last document before: the receipt an invoice made is the invoice itself
		document_dates = {}
		for d in sorted((*ancestors, line), key=lambda d: self.stage_keys.index(d.stage)):
			self.set_document_values(row, d, self.get_previous_date(d.stage, d.date, document_dates))
			if d.document:
				document_dates[d.stage] = getdate(d.date)
		self.set_later_stage_values(row, line, ancestors, shares, document_dates)

		for fieldname, value in self.get_reference_values(line, ancestors).items():
			self.set_value(row, fieldname, value)
		row.schedule_date = self.get_inherited_value(line, ancestors, "schedule_date")

		# The documents' own quantities: of the lines its parts went through, above it and under it as well
		path_lines = self.get_path_lines(shares)
		for key in self.stage_keys:
			lines = path_lines.get(key)
			row[f"{key}_qty"] = self.convert_qty(sum(flt(d.qty) for d in lines), root) if lines else None

		pending_qty = sum(share.pending_qty for share in shares)
		row.pending_qty = self.convert_qty(pending_qty, root)
		row.stage = self.get_least_advanced_stage(shares)
		self.set_arrival_days(row, root, shares)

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

	def set_document_values(self, row, line, previous_date):
		row[f"{line.stage}_document"] = line.document
		self.set_document_type(row, line)
		row[f"{line.stage}_date"] = line.date
		if previous_date:
			row[f"{line.stage}_days"] = date_diff(line.date, previous_date)

	def set_document_type(self, row, line):
		# For a stage of several document types, whose document column links by it
		if self.stages[self.stage_keys.index(line.stage)].get("sources"):
			row[f"{line.stage}_doctype"] = line.doctype

	def get_previous_date(self, stage_key, date, document_dates):
		i = self.stage_keys.index(stage_key)
		dates = [d for key, d in document_dates.items() if self.stage_keys.index(key) < i and d <= getdate(date)]
		return max(dates) if dates else None

	def set_later_stage_values(self, row, line, ancestors, shares, document_dates):
		"""The stages under a row's line: their document when there's only one, their latest date, and the days between
		the dates the row shows"""
		shown_stages = {line.stage, *(d.stage for d in ancestors)}
		for key in self.stage_keys:
			if key in shown_stages:
				continue
			lines = list({id(share.path[key]): share.path[key] for share in shares if key in share.path}.values())
			if not lines:
				continue

			if len({(d.doctype, d.document) for d in lines}) == 1:
				row[f"{key}_document"] = lines[0].document
				self.set_document_type(row, lines[0])

			date = max(getdate(d.date) for d in lines)
			row[f"{key}_date"] = date
			previous_date = self.get_previous_date(key, date, document_dates)
			row[f"{key}_days"] = date_diff(date, previous_date) if previous_date else None
			if any(d.document for d in lines):
				document_dates[key] = date

	def get_least_advanced_stage(self, shares):
		labels = [self.get_label_order(share) for share in shares]
		return min(labels)[1] if labels else None

	def get_label_order(self, share):
		order = self.stage_keys.index(share.end_stage)
		if self.parallel_billing and not share.arrived:
			order = min(order, self.stage_keys.index(self.get_arrival_stage_key()) - 0.5)
		if share.stopped:
			order = len(self.stage_keys)
		return order, share.stage_label

	def set_arrival_days(self, row, root, shares):
		"""Days from the chain's start (total) and after the row's Required By (delay) the item arrived, or today while it's
		pending; none for a part stopped or done without arriving"""
		arrival_dates = []
		for share in shares:
			arrival_date = self.get_arrival_date(share)
			if arrival_date or share.pending_qty:
				arrival_dates.append(arrival_date or getdate())

		if not arrival_dates:
			row.total_days = row.delay_days = None
			return

		required_by = getdate(row.schedule_date or root.date)
		row.total_days = max(date_diff(d, root.date) for d in arrival_dates)
		row.delay_days = max(max(date_diff(d, required_by), 0) for d in arrival_dates)

	def get_arrival_date(self, share):
		arrival_stage = self.get_arrival_stage_key()
		if self.parallel_billing:
			return getdate(share.path[arrival_stage].date) if arrival_stage in share.path else None

		# A skipped arrival stage counts as passed (an invoice for goods billed before they were received)
		for key in self.stage_keys[self.stage_keys.index(arrival_stage):]:
			if key in share.path:
				return getdate(share.path[key].date)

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
				"options": "reference_type", "width": self.reference_width, "sticky": 1})

		columns += [
			{"label": _("Date") if self.filters.tree_view else _(self.first_date_label), "fieldname": "date", "fieldtype": "Date",
				"width": 80},
			{"label": _("Item Code"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item",
				"width": 100 if self.show_item_name else 150},
		]
		if self.show_item_name:
			columns.append({"label": _("Item Name"), "fieldname": "item_name", "fieldtype": "Data", "width": 150})

		columns += self.get_warehouse_columns()
		columns.append({"label": _("UOM"), "fieldname": "uom", "fieldtype": "Link", "options": "UOM", "width": 50})
		if self.show_order_qty:
			# Repeated on a flat view's split rows, shown once per chain in Tree View
			columns.append({"label": _("Order Qty"), "fieldname": "first_qty", "fieldtype": "Float", "width": 80,
				"disable_total": cint(not self.filters.tree_view)})

		unused_stages = {stage.key for stage in self.stages
			if stage.get("optional") and not any(row.get(f"{stage.key}_document") for row in self.data)}
		stages = [stage for stage in self.stages if stage.key not in unused_stages]

		for stage in [stage for stage in stages if stage is not self.stages[0]] if self.show_order_qty else stages:
			columns.append({"label": _(stage.labels["qty"]), "fieldname": f"{stage.key}_qty", "fieldtype": "Float",
				"width": 80})

		columns += [
			{"label": _("Pending"), "fieldname": "pending_qty", "fieldtype": "Float", "width": 80},
			{"label": _("Stage"), "fieldname": "stage", "fieldtype": "Data", "width": 90},
		]

		for stage in stages:
			doctypes = {source.doctype for source in self.get_sources(stage)}
			document_column = {"fieldtype": "Link", "options": doctypes.pop()} if len(doctypes) == 1 \
				else {"fieldtype": "Dynamic Link", "options": f"{stage.key}_doctype"}
			columns += [
				{"label": _(stage.labels["document"]), "fieldname": f"{stage.key}_document", **document_column,
					"width": 115},
				{"label": _(stage.labels["date"]), "fieldname": f"{stage.key}_date", "fieldtype": "Date", "width": 90},
			]
			# Days count from the stage before: none without the first
			if stage is not stages[0]:
				columns.append({"label": _(stage.labels["days"]), "fieldname": f"{stage.key}_days", "fieldtype": "Int",
					"width": 55, "disable_total": 1})

		columns.append({"label": _("Required By"), "fieldname": "schedule_date", "fieldtype": "Date", "width": 90})
		columns.append({"label": _("Delay Days"), "fieldname": "delay_days", "fieldtype": "Int", "width": 60,
			"disable_total": 1})
		columns.append({"label": _("Total Days"), "fieldname": "total_days", "fieldtype": "Int", "width": 60,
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
			"width": 120}]

	def get_reference_columns(self):
		return []


def get_request_fields():
	return {
		"date": "p.transaction_date",
		"qty": "i.stock_qty",
		"item_code": "i.item_code",
		"item_name": "i.item_name",
		"warehouse": "i.warehouse",
		"company": "p.company",
		"uom": "i.uom",
		"stock_uom": "i.stock_uom",
		"conversion_factor": "i.conversion_factor",
		"alt_uom": "i.alt_uom",
		"alt_uom_size": "i.alt_uom_size",
		"schedule_date": "i.schedule_date",
		"sales_order": "i.sales_order",
		**get_dimension_fields("Material Request", "Material Request Item"),
		"stopped": "p.status = 'Stopped'",
	}


def get_dimension_fields(doctype, item_doctype):
	return {
		fieldname: get_item_or_document_field(fieldname, doctype, item_doctype)
		for fieldname in ("project", "branch", "cost_center")
	}


def get_line_field(stage):
	return "i.name" if stage.item_doctype else "p.name"
