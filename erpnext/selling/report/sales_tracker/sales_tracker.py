import frappe
from frappe import _
from frappe.utils import date_diff, flt, getdate

from erpnext.stock.report.order_tracker import QTY_PRECISION, OrderTracker, get_dimension_fields

# As the order counts it: the order's line decides, else the invoice's own
DELIVERS = """(p.update_stock = 1 or i.delivered_by_supplier = 1 or ifnull(i.asset, '') != '' or if(ifnull(i.sales_order_item, '') = '',
	i.skip_delivery_note = 1 or p.delivery_note_required = 0,
	ifnull((select so.skip_delivery_note from `tabSales Order Item` so where so.name = i.sales_order_item), 0) = 1))"""
# A depreciation share, or a claim billed to someone else, bills an amount only, as the order counts it
BILLS_QTY = """(not (ifnull(p.depreciation_type, '') = 'Depreciation Amount Only' and i.ignore_depreciation = 0)
	and ifnull(ifnull((select dn.claim_customer from `tabDelivery Note Item` dn where dn.name = i.delivery_note_item),
		(select so.claim_customer from `tabSales Order Item` so where so.name = i.sales_order_item)), '')
		in ('', if(ifnull(p.bill_to, '') = '', p.customer, p.bill_to)))"""
QUOTATION_STATUS_LABELS = {"Lost": "Lost", "Expired": "Expired"}
# The order line's own figures: on its first row, repeated greyed on the others
ORDER_LINE_QTY_FIELDS = ("requested_qty", "backorder_qty", "received_qty", "packed_qty")


def execute(filters=None):
	return SalesTracker(filters).run()


class SalesTracker(OrderTracker):
	reference_fields = ("customer", "customer_name", "project", "branch", "cost_center")
	show_order_qty = False
	reference_width = 180
	arrival_stage = "delivery"
	parallel_billing = True
	link_filters_hook = "sales_tracker_link_filters"

	def __init__(self, filters=None):
		super().__init__(filters)
		self.show_customer_name = frappe.defaults.get_global_default("cust_master_name") == "Naming Series"
		self.counted_quotation_lines = set()

		delivery = self.stages[self.stage_keys.index("delivery")]
		proforma = self.stages[self.stage_keys.index("proforma")]
		invoice = self.stages[self.stage_keys.index("invoice")]
		invoice_conditions = ["p.is_return = 0", BILLS_QTY]

		self.delivering_invoice_stage = frappe._dict(invoice, key="delivery", link_field="i.sales_order_item",
			link_document_field="i.sales_order", root_conditions=["ifnull(i.proforma_invoice_item, '') = ''"],
			conditions=["p.is_return = 0", f"({BILLS_QTY} or ifnull(i.sales_order_item, '') != '')",
				"ifnull(i.delivery_note_item, '') = ''", DELIVERS],
			parent_links=[("proforma", "i.proforma_invoice_item"), ("order", "i.sales_order_item")])
		self.proforma_order_stage = frappe._dict(proforma, link_field="i.sales_order_item",
			link_document_field="i.sales_order", conditions=["ifnull(i.delivery_note_item, '') = ''"])
		self.invoice_proforma_stage = frappe._dict(invoice, link_field="i.proforma_invoice_item",
			link_document_field="i.proforma_invoice", conditions=["p.is_return = 0"])
		self.invoice_delivery_stage = frappe._dict(invoice, link_field="i.delivery_note_item",
			link_document_field="i.delivery_note", conditions=[*invoice_conditions, "ifnull(i.proforma_invoice_item, '') = ''"])
		self.invoice_order_stage = frappe._dict(invoice, link_field="i.sales_order_item", link_document_field="i.sales_order",
			conditions=[*invoice_conditions, "ifnull(i.proforma_invoice_item, '') = ''",
				"ifnull(i.delivery_note_item, '') = ''", f"not {DELIVERS}"])
		self.delivery_invoice_stage = frappe._dict(delivery, link_field="i.sales_invoice_item",
			link_document_field="i.sales_invoice", conditions=["p.is_return = 0", "ifnull(i.sales_invoice_item, '') != ''"],
			parent_links=[("invoice", "i.sales_invoice_item")])

	def get_stages(self):
		return [
			{
				"key": "quotation",
				"doctype": "Quotation",
				"item_doctype": "Quotation Item",
				"labels": {
					"document": "Quotation",
					"date": "Quoted On",
					"qty": "Quoted",
					"pending": "To Order",
					"stopped": "Not Ordered",
				},
				"fields": {
					**get_sales_fields("Quotation", "Quotation Item"),
					"date": "p.transaction_date",
					"qty": "i.stock_qty",
					"schedule_date": "p.delivery_date",
					"customer": "if(p.quotation_to = 'Customer', p.party_name, null)",
					"status": "p.status",
					"stopped": "p.status not in ('Open', 'Approved')",
				},
				# Ordered lines start at their orders, whose item or unit often differs. count(*) with the index: exists
				# scanned ranges, and without the hint a long list of lines turned the lookups into scans
				"root_conditions": [
					"""(select count(*)
						from `tabSales Order Item` so force index (quotation_item)
						where so.quotation_item = i.name and so.docstatus = 1) = 0""",
					"""(select count(*)
						from `tabSales Invoice Item` si force index (quotation_item)
						where si.quotation_item = i.name and si.docstatus = 1) = 0""",
				],
				# From the open quotations, as the status has no index
				"pending_conditions": ["""i.parent in (select q.name
					from `tabQuotation` q
					where q.docstatus = 1 and q.status in ('Open', 'Approved'))"""],
				"optional": True,
			},
			{
				"key": "order",
				"doctype": "Sales Order",
				"item_doctype": "Sales Order Item",
				"labels": {
					"document": "Sales Order",
					"date": "Ordered On",
					"qty": "Ordered",
					"days": "Days to Order",
					"pending": "To Deliver",
					"stopped": "Closed",
				},
				"fields": {
					**get_sales_fields("Sales Order", "Sales Order Item"),
					"date": "p.transaction_date",
					"qty": "i.stock_qty",
					"schedule_date": "i.delivery_date",
					"skip_delivery_note": "i.skip_delivery_note",
					"delivery_status": "p.delivery_status",
					"billing_status": "p.billing_status",
					"packed_qty": "i.packed_qty * i.conversion_factor",
					**get_quotation_fields(),
				},
				"link_field": None,
				"pending_conditions": [
					# Short of delivery or billing, or with a Delivery Note still to bill whatever the order's status says
					"""(p.status in ('To Deliver and Bill', 'To Deliver', 'To Bill', 'On Hold', 'Closed')
						and (i.delivered_qty < i.qty or i.billed_qty < i.qty)
						or i.name in (select d.sales_order_item
							from `tabDelivery Note Item` d
							inner join `tabDelivery Note` dp on dp.name = d.parent
							where dp.docstatus = 1 and dp.status = 'To Bill'))""",
				],
				"document_filter": "sales_order",
				"can_start": True,
			},
			{
				"key": "delivery",
				"doctype": "Delivery Note",
				"item_doctype": "Delivery Note Item",
				"labels": {
					"document": "Delivery Note",
					"date": "Delivered On",
					"qty": "Delivered",
					"days": "Days to Deliver",
					"pending": "To Bill",
					"stopped": "Closed",
				},
				"fields": {
					**get_sales_fields("Delivery Note", "Delivery Note Item", "delivery_note_item"),
					"skip_sales_invoice": "i.skip_sales_invoice",
					"status": "p.status",
					"stock_qty": "i.stock_qty",
					"returned_qty": """-(select ifnull(sum(r.stock_qty), 0)
						from `tabDelivery Note Item` r force index (delivery_note_item)
						inner join `tabDelivery Note` rp on rp.name = r.parent
						where r.delivery_note_item = i.name and rp.docstatus = 1 and rp.is_return = 1
							and rp.reopen_order = 0)""",
				},
				"link_field": "i.sales_order_item",
				"link_document_field": "i.sales_order",
				"conditions": ["p.is_return = 0", "ifnull(i.sales_invoice_item, '') = ''"],
				"pending_conditions": ["p.status = 'To Bill'", "i.billed_qty < i.qty"],
				"can_start": True,
			},
			{
				"key": "proforma",
				"doctype": "Proforma Invoice",
				"item_doctype": "Proforma Invoice Item",
				"labels": {
					"document": "Proforma Invoice",
					"date": "Proforma On",
					"qty": "Proforma",
					"days": "Days to Proforma",
					"pending": "To Bill",
					"stopped": "Closed",
				},
				"fields": {
					**get_sales_fields("Proforma Invoice", "Proforma Invoice Item"),
					"date": "p.transaction_date",
					"qty": "i.stock_qty",
				},
				"link_field": "i.delivery_note_item",
				"link_document_field": "i.delivery_note",
				"parent_links": [("delivery", "i.delivery_note_item"), ("order", "i.sales_order_item")],
				"root_conditions": ["ifnull(i.sales_order_item, '') = ''"],
				"pending_conditions": ["p.status = 'To Bill'"],
				"optional": True,
				"can_start": True,
			},
			{
				"key": "invoice",
				"doctype": "Sales Invoice",
				"item_doctype": "Sales Invoice Item",
				"labels": {
					"document": "Sales Invoice",
					"date": "Billed On",
					"qty": "Billed",
					"days": "Days to Bill",
					"pending": "To Deliver (Billed)",
					"completed": "Completed",
					"reversed": "Credited",
				},
				"fields": {
					**get_sales_fields("Sales Invoice", "Sales Invoice Item", "sales_invoice_item"),
					**get_quotation_fields(),
					"stopped": "0",
					"update_stock": "p.update_stock",
				},
				"link_field": "i.delivery_note_item",
				"link_document_field": "i.delivery_note",
				"parent_links": [
					("proforma", "i.proforma_invoice_item"),
					("delivery", "i.delivery_note_item"),
					("order", "i.sales_order_item"),
				],
				"conditions": ["p.is_return = 0", BILLS_QTY],
				"root_conditions": [
					"ifnull(i.sales_order_item, '') = ''",
					"ifnull(i.proforma_invoice_item, '') = ''",
					f"not {DELIVERS}",
				],
				"pending_conditions": [
					"""i.parent in (select si.name
						from `tabSales Invoice` si
						where si.docstatus = 1 and si.delivery_status = 'To Deliver')""",
					"i.delivered_qty < i.qty",
				],
				"can_start": True,
			},
		]

	def get_lines(self):
		super().get_lines()
		self.add_deliveries_from_invoices()
		self.set_supply_quantities()
		self.amount_only_invoices = self.get_amount_only_invoices()
		self.shown_amount_only_invoices = set()

	def add_deliveries_from_invoices(self):
		# The link has no index: only invoices showing a delivery, in deliveries since the first of them
		invoice_lines = [d for d in self.lines["invoice"] if d.document and d.delivered_later]
		if not invoice_lines:
			return

		from_date = min(getdate(d.date) for d in invoice_lines)
		stage = frappe._dict(self.delivery_invoice_stage, conditions=[*self.delivery_invoice_stage.conditions,
			f"p.posting_date >= {frappe.db.escape(str(from_date))}"])
		for d in super().get_child_lines(stage, invoice_lines):
			d.stage = "delivery"
			d.parent_stage = "invoice"
			self.lines["delivery"].append(d)

	def set_supply_quantities(self):
		"""Requested, on backorder and received for each order line, by purchase or transfer, of its own item"""
		lines = {}
		for d in self.lines["order"]:
			if d.document:
				lines.setdefault(d.line, []).append(d)
		if not lines:
			return

		values = {"lines": list(lines), "orders": list({d[0].document for d in lines.values()})}
		requests = frappe.db.sql("""
			select i.name, i.parent, i.sales_order_item, i.item_code, i.stock_qty, p.material_request_type
			from `tabMaterial Request Item` i
			inner join `tabMaterial Request` p on p.name = i.parent
			where p.docstatus = 1 and p.material_request_type in ('Purchase', 'Material Transfer')
				and i.sales_order in %(orders)s and i.sales_order_item in %(lines)s
		""", values, as_dict=1)
		for d in requests:
			add_line_qty(lines[d.sales_order_item], d.item_code, "requested_qty", d.stock_qty)

		purchase_order_lines = frappe.db.sql("""
			select i.name, i.sales_order_item, i.item_code, i.stock_qty, p.status
			from `tabPurchase Order Item` i
			inner join `tabPurchase Order` p on p.name = i.parent
			where p.docstatus = 1 and i.sales_order_item in %(lines)s
		""", values, as_dict=1)
		received_qty = get_purchase_received_qty(purchase_order_lines)
		for d in purchase_order_lines:
			received = received_qty.get(d.name, 0)
			# A closed order's rest won't come
			backorder = max(flt(d.stock_qty) - received, 0) if d.status != "Closed" else 0
			add_line_qty(lines[d.sales_order_item], d.item_code, "backorder_qty", backorder)
			add_line_qty(lines[d.sales_order_item], d.item_code, "received_qty", received)

		transfer_requests = [d for d in requests if d.material_request_type == "Material Transfer"]
		in_transit_qty, transferred_qty = get_transferred_qty(transfer_requests)
		for d in transfer_requests:
			add_line_qty(lines[d.sales_order_item], d.item_code, "backorder_qty", in_transit_qty.get(d.name))
			add_line_qty(lines[d.sales_order_item], d.item_code, "received_qty", transferred_qty.get(d.name))

	def get_amount_only_invoices(self):
		invoice = self.stages[self.stage_keys.index("invoice")]
		conditions = ["p.is_return = 0", f"not {BILLS_QTY}", "i.base_net_amount != 0", "abs(ifnull(i.returned_qty, 0)) < abs(i.qty)"]
		invoices = {}
		for key, link_field, document_field, link_conditions in [
			("delivery", "i.delivery_note_item", "i.delivery_note", []),
			("proforma", "i.proforma_invoice_item", "i.proforma_invoice", ["ifnull(i.delivery_note_item, '') = ''"]),
			("order", "i.sales_order_item", "i.sales_order",
				["ifnull(i.delivery_note_item, '') = ''", "ifnull(i.proforma_invoice_item, '') = ''"]),
		]:
			stage = frappe._dict(invoice, link_field=link_field, link_document_field=document_field,
				conditions=[*conditions, *link_conditions])
			for d in super().get_child_lines(stage, [d for d in self.lines[key] if d.document]):
				d.stage = "invoice"
				invoices.setdefault((key, d.parent_line), []).append(d)

		return invoices

	def get_root_lines(self, stage):
		lines = super().get_root_lines(stage)

		if stage.key == "delivery" and not self.is_pending_stage_selected():
			lines += get_deliveries_by_invoice(super().get_root_lines(self.delivering_invoice_stage))

		return lines

	def get_child_lines(self, stage, parent_lines):
		if stage.key == "order":
			return []

		if stage.key == "delivery":
			lines = super().get_child_lines(stage, parent_lines)
			delivering_invoices = super().get_child_lines(
				frappe._dict(self.delivering_invoice_stage,
					conditions=[*self.delivering_invoice_stage.conditions, "ifnull(i.proforma_invoice_item, '') = ''"]),
				parent_lines,
			)
			return lines + get_deliveries_by_invoice(delivering_invoices)

		if stage.key == "proforma":
			lines = super().get_child_lines(stage, [d for d in parent_lines if d.document])
			for d in super().get_child_lines(self.proforma_order_stage, self.lines["order"]):
				d.parent_stage = "order"
				lines.append(d)
			return lines

		if stage.key == "invoice":
			return self.get_invoice_lines()

		return super().get_child_lines(stage, parent_lines)

	def get_invoice_lines(self):
		lines = []

		for d in super().get_child_lines(self.invoice_proforma_stage, self.lines["proforma"]):
			if d.delivers and (d.bills_qty or d.order_line):
				delivery = frappe._dict(d, stage="delivery", document=None, parent_stage="proforma", is_root=0,
					amount_only=not d.bills_qty)
				self.lines["delivery"].append(delivery)
				if d.bills_qty:
					lines.append(frappe._dict(d, parent_stage="delivery", parent_line=d.line))
			elif d.bills_qty:
				lines.append(frappe._dict(d, parent_stage="proforma"))

		deliveries = [d for d in self.lines["delivery"] if d.document]
		for d in super().get_child_lines(self.invoice_delivery_stage, deliveries):
			d.parent_stage = "delivery"
			lines.append(d)

		lines += [frappe._dict(d.invoice_line, parent_line=d.line, parent_stage="delivery", is_root=0)
			for d in self.lines["delivery"] if d.invoice_line]

		for d in super().get_child_lines(self.invoice_order_stage, self.lines["order"]):
			d.parent_stage = "order"
			lines.append(d)

		return lines

	def get_date_stage_sources(self, stage):
		if stage.key == "delivery":
			return [stage, self.delivering_invoice_stage, self.delivery_invoice_stage]

		return super().get_date_stage_sources(stage)

	def get_filter_conditions(self, stage):
		conditions = super().get_filter_conditions(stage)

		if self.filters.customer:
			conditions.append(f"{stage.fields['customer']} = %(customer)s")

		# Its lines not ordered, and the documents made from it
		if self.filters.quotation:
			if stage.key == "quotation":
				conditions.append("p.name = %(quotation)s")
			elif frappe.get_meta(stage.item_doctype).has_field("quotation"):
				conditions.append("i.quotation = %(quotation)s")
			else:
				conditions.append("1 = 0")

		return conditions

	def is_document_selected(self):
		return bool(self.filters.sales_order or self.filters.quotation) or super().is_document_selected()

	def is_share_selected(self, share):
		# The second invoice of a depreciation pair delivering again
		delivery = share.path.get("delivery")
		if delivery and delivery.amount_only and not share.stage_qty.get(share.lines[0].stage):
			return False

		order = share.path.get("order")
		if self.filters.sales_order and (not order or order.document != self.filters.sales_order):
			return False

		if self.filters.customer:
			*ancestors, line = share.lines
			if self.get_inherited_value(line, ancestors, "customer") != self.filters.customer:
				return False

		return super().is_share_selected(share)

	def is_settled(self, share):
		# After pairing, as its last document counts itself (allowances, deliveries not to be billed)
		if share.stopped or not share.pending_qty:
			return False

		order = share.path.get("order")
		if order and not share.arrived and not order.skip_delivery_note and order.delivery_status == "Delivered":
			return True

		line = share.lines[-1]
		if share.end_stage == "delivery" and line.document:
			return bool(line.skip_sales_invoice or line.status == "Completed")
		if share.end_stage == "order" and line.skip_delivery_note:
			return line.billing_status == "Billed"
		return False

	def get_stage_label(self, share):
		if share.stopped and share.stopped_stage == "quotation":
			return QUOTATION_STATUS_LABELS.get(share.lines[0].status) or super().get_stage_label(share)

		if share.pending_qty and share.end_stage == "order" and share.lines[-1].skip_delivery_note:
			return "To Bill"

		return super().get_stage_label(share)

	def get_row(self, root, line, ancestors, shares, own_line):
		row = super().get_row(root, line, ancestors, shares, own_line)

		if root.quotation:
			row.quotation_document = root.quotation
			row.quotation_date = root.quotation_date
			if root.stage == "order" and getdate(root.quotation_date) <= getdate(root.date):
				row.order_days = date_diff(root.date, root.quotation_date)
			if self.filters.tree_view and own_line is root:
				self.set_once(row, "quotation_qty", root.quotation_line, self.convert_qty(root.quotation_qty, root))

		if root.stage == "order" and own_line is root:
			for fieldname in ORDER_LINE_QTY_FIELDS:
				if root.get(fieldname):
					self.set_value(row, fieldname, self.convert_qty(root.get(fieldname), root))

		return row

	def add_flat_rows(self, root, shares):
		counted_lines = set()
		for row_shares in self.group_shares(shares):
			*ancestors, line = row_shares[0].lines
			row = self.get_row(root, line, ancestors, row_shares, root)
			self.set_document_quantities(row, root, row_shares, counted_lines)
			self.data.append(row)

			for lines in self.get_path_lines(row_shares).values():
				for d in lines:
					self.data += self.get_amount_only_rows(row, root, d)

	def add_tree_rows(self, root, shares, lines, indent, ancestors=(), has_parent_row=False):
		start = len(self.data)
		super().add_tree_rows(root, shares, lines, indent, ancestors, has_parent_row)

		if lines[0].document and len(self.data) > start:
			for line in lines:
				for row in self.get_amount_only_rows(self.data[start], root, line):
					row.update({"indent": indent + 1, "reference_type": "Sales Invoice", "reference": row.invoice_document,
						"_excludeFromTotal": 1})
					self.data.append(row)

	def get_amount_only_rows(self, part_row, root, line):
		rows = []
		for invoice in self.amount_only_invoices.get((line.stage, line.line), []):
			if invoice.line in self.shown_amount_only_invoices:
				continue
			self.shown_amount_only_invoices.add(invoice.line)

			row = frappe._dict(part_row)
			for fieldname in [f"{key}_qty" for key in self.stage_keys] + list(ORDER_LINE_QTY_FIELDS):
				value = row.get(fieldname)
				row[f"{fieldname}_repeated"] = value if value is not None else row.get(f"{fieldname}_repeated")
				row[fieldname] = None

			document_dates = {key: getdate(row[f"{key}_date"]) for key in self.stage_keys
				if key != "invoice" and row.get(f"{key}_document") and row.get(f"{key}_date")}
			previous_date = self.get_previous_date("invoice", invoice.date, document_dates)
			row.update({
				"invoice_document": invoice.document,
				"invoice_date": invoice.date,
				"invoice_days": date_diff(invoice.date, previous_date) if previous_date else None,
				"invoice_qty_repeated": self.convert_qty(invoice.qty, root),
				"pending_qty": None,
				"delay_days": None,
				"total_days": None,
			})
			for fieldname in self.reference_fields:
				if invoice.get(fieldname):
					row[fieldname] = invoice.get(fieldname)
			rows.append(row)

		return rows

	def set_document_quantities(self, row, root, shares, counted_lines):
		super().set_document_quantities(row, root, shares, counted_lines)

		if root.quotation:
			self.set_once(row, "quotation_qty", root.quotation_line, self.convert_qty(root.quotation_qty, root))

		if root.stage != "order":
			return
		for fieldname in ORDER_LINE_QTY_FIELDS:
			if root.get(fieldname):
				qty = self.convert_qty(root.get(fieldname), root)
				row[fieldname] = qty if row.get("order_qty") is not None else None
				if row[fieldname] is None:
					row[f"{fieldname}_repeated"] = qty

	def set_once(self, row, fieldname, key, value):
		# A quotation line ordered by several order lines counts once
		if value is None:
			return
		if key in self.counted_quotation_lines:
			row[f"{fieldname}_repeated"] = value
		else:
			self.counted_quotation_lines.add(key)
			row[fieldname] = value

	def get_columns(self):
		columns = super().get_columns()

		i = [c["fieldname"] for c in columns].index("order_qty") + 1
		order_line_columns = [
			{"label": _("Requested"), "fieldname": "requested_qty", "fieldtype": "Float", "width": 80},
			{"label": _("Backorder"), "fieldname": "backorder_qty", "fieldtype": "Float", "width": 80},
			{"label": _("Received"), "fieldname": "received_qty", "fieldtype": "Float", "width": 80},
			{"label": _("Packed"), "fieldname": "packed_qty", "fieldtype": "Float", "width": 80},
		]
		columns[i:i] = [c for c in order_line_columns if c["fieldname"] in self.shown_fields]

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
			{"label": _("Project"), "fieldname": "project", "fieldtype": "Link", "options": "Project", "width": 100},
			{"label": _("Branch"), "fieldname": "branch", "fieldtype": "Link", "options": "Branch", "width": 100},
			{"label": _("Cost Center"), "fieldname": "cost_center", "fieldtype": "Link", "options": "Cost Center",
				"width": 120},
		]


def get_sales_fields(doctype, item_doctype, return_against_field=None):
	qty = "i.stock_qty"
	if return_against_field:
		# Without the hint the few reopening returns drive the join, read for every line
		qty += f""" + (select ifnull(sum(r.stock_qty), 0)
			from `tab{item_doctype}` r force index ({return_against_field})
			inner join `tab{doctype}` rp on rp.name = r.parent
			where r.{return_against_field} = i.name and rp.docstatus = 1 and rp.is_return = 1 and rp.reopen_order = 1)"""
	if doctype == "Delivery Note":
		# A credit note that updates stock returns the goods too
		qty += """ + (select ifnull(sum(r.stock_qty), 0)
			from `tabSales Invoice Item` r force index (delivery_note_item)
			inner join `tabSales Invoice` rp on rp.name = r.parent
			where r.delivery_note_item = i.name and rp.docstatus = 1 and rp.is_return = 1 and rp.update_stock = 1
				and rp.reopen_order = 1)"""

	fields = {
		"date": "p.posting_date",
		"qty": qty,
		"item_code": "i.item_code",
		"item_name": "i.item_name",
		"warehouse": "i.warehouse",
		"company": "p.company",
		"uom": "i.uom",
		"stock_uom": "i.stock_uom",
		"conversion_factor": "i.conversion_factor",
		"alt_uom": "i.alt_uom",
		"alt_uom_size": "i.alt_uom_size",
		"customer": "p.customer",
		"customer_name": "p.customer_name",
		**get_dimension_fields(doctype, item_doctype),
		"stopped": "p.status = 'Closed'",
	}
	if doctype == "Sales Invoice":
		fields["delivers"] = f"ifnull(i.delivery_note_item, '') = '' and {DELIVERS}"
		fields["bills_qty"] = BILLS_QTY
		fields["order_line"] = "i.sales_order_item"
		fields["delivered_later"] = "p.update_stock = 0 and ifnull(i.delivery_note_item, '') = '' and i.delivered_qty > 0"

	return fields


def get_quotation_fields():
	return {
		"quotation": "i.quotation",
		"quotation_line": "i.quotation_item",
		"quotation_date": "(select transaction_date from `tabQuotation` where name = i.quotation)",
		"quotation_qty": """(select q.stock_qty
			from `tabQuotation Item` q
			where q.name = i.quotation_item and q.item_code = i.item_code)""",
	}


def add_line_qty(lines, item_code, fieldname, qty):
	# Another item's quantity can't be compared with the line's
	for d in lines:
		if d.item_code == item_code and qty:
			d[fieldname] = flt(d.get(fieldname)) + flt(qty)


def get_purchase_received_qty(purchase_order_lines):
	if not purchase_order_lines:
		return {}

	received = frappe.db.sql("""
		select i.purchase_order_item, i.stock_qty
		from `tabPurchase Receipt Item` i
		where i.docstatus = 1 and i.purchase_order_item in %(purchase_order_lines)s
		union all
		select i.purchase_order_item, i.stock_qty
		from `tabPurchase Invoice Item` i
		inner join `tabPurchase Invoice` p on p.name = i.parent
		where p.docstatus = 1 and p.update_stock = 1 and i.purchase_order_item in %(purchase_order_lines)s
	""", {"purchase_order_lines": [d.name for d in purchase_order_lines]})

	received_qty = {}
	for purchase_order_line, qty in received:
		received_qty[purchase_order_line] = received_qty.get(purchase_order_line, 0) + flt(qty)
	return received_qty


def get_transferred_qty(transfer_requests):
	"""In transit (sent, not yet received) and received by each transfer request line, as the Material Transfer
	Tracker counts them: a receipt against its send, or a one-step transfer"""
	if not transfer_requests:
		return {}, {}

	entries = frappe.db.sql("""
		select i.name, i.parent, i.material_request_item, i.stock_qty, p.purpose
		from `tabStock Entry Detail` i
		inner join `tabStock Entry` p on p.name = i.parent
		where p.docstatus = 1 and p.purpose in ('Send to Warehouse', 'Material Transfer')
			and i.material_request in %(requests)s and i.material_request_item in %(request_lines)s
	""", {
		"requests": list({d.parent for d in transfer_requests}),
		"request_lines": [d.name for d in transfer_requests],
	}, as_dict=1)
	sends = [d for d in entries if d.purpose == "Send to Warehouse"]

	received_by_send = {}
	if sends:
		receipts = frappe.db.sql("""
			select i.ste_detail, i.stock_qty
			from `tabStock Entry Detail` i
			inner join `tabStock Entry` p on p.name = i.parent
			where p.docstatus = 1 and p.purpose = 'Receive at Warehouse'
				and i.against_stock_entry in %(send_entries)s and i.ste_detail in %(send_lines)s
		""", {"send_entries": list({d.parent for d in sends}), "send_lines": [d.name for d in sends]})
		for send_line, qty in receipts:
			received_by_send[send_line] = received_by_send.get(send_line, 0) + flt(qty)

	in_transit_qty, transferred_qty = {}, {}
	for d in entries:
		received = flt(d.stock_qty) if d.purpose == "Material Transfer" else received_by_send.get(d.name, 0)
		transferred_qty[d.material_request_item] = transferred_qty.get(d.material_request_item, 0) + received
		if d.purpose == "Send to Warehouse":
			in_transit = max(flt(d.stock_qty) - received, 0)
			in_transit_qty[d.material_request_item] = in_transit_qty.get(d.material_request_item, 0) + in_transit
	return in_transit_qty, transferred_qty


def get_deliveries_by_invoice(invoice_lines):
	return [frappe._dict(d, document=None, invoice_line=d if d.bills_qty else None, amount_only=not d.bills_qty)
		for d in invoice_lines]
