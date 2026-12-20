import frappe
from frappe import _

from erpnext.stock.report.order_tracker import OrderTracker, get_dimension_fields, get_request_fields

RECEIVABLE = "(i.is_stock_item = 1 or i.is_fixed_asset = 1)"


def execute(filters=None):
	return PurchaseTracker(filters).run()


class PurchaseTracker(OrderTracker):
	reference_fields = (
		"supplier", "supplier_name", "sales_order", "project", "supplier_quotation", "branch", "cost_center",
	)
	show_order_qty = False
	reference_width = 180
	arrival_stage = "receipt"
	parallel_billing = True

	def __init__(self, filters=None):
		super().__init__(filters)
		self.show_supplier_name = frappe.defaults.get_global_default("supp_master_name") == "Naming Series"

		# An invoice line receives too when it updates stock or its item isn't received (as the order counts it)
		invoice = self.stages[self.stage_keys.index("invoice")]
		invoice_conditions = ["p.is_return = 0", "ifnull(i.purchase_receipt_item, '') = ''"]
		self.receiving_invoice_stage = frappe._dict(invoice, key="receipt", link_field="i.purchase_order_item",
			link_document_field="i.purchase_order", root_conditions=[],
			conditions=[*invoice_conditions, f"(p.update_stock = 1 or not {RECEIVABLE})"])
		self.order_invoice_stage = frappe._dict(invoice, link_field="i.purchase_order_item",
			link_document_field="i.purchase_order",
			conditions=[*invoice_conditions, "p.update_stock = 0", RECEIVABLE])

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
					"pending": "To Order",
				},
				"fields": {
					**get_request_fields(),
					"supplier": "i.supplier",
					"supplier_name": "(select supplier_name from `tabSupplier` where name = i.supplier)",
				},
				"conditions": ["p.material_request_type = 'Purchase'"],
				"document_filter": "material_request",
				"optional": True,
				"pending_conditions": ["""(i.ordered_qty < i.stock_qty or exists(select po.name
					from `tabPurchase Order Item` po
					where po.material_request_item = i.name and po.docstatus = 1 and po.billed_qty < po.qty))"""],
			},
			{
				"key": "order",
				"doctype": "Purchase Order",
				"item_doctype": "Purchase Order Item",
				"labels": {
					"document": "Purchase Order",
					"date": "Ordered On",
					"qty": "Ordered",
					"days": "Days to Order",
					"pending": "To Receive",
					"stopped": "Closed",
				},
				"fields": {
					**get_purchase_fields("Purchase Order", "Purchase Order Item"),
					"date": "p.transaction_date",
					"qty": "i.stock_qty",
					"schedule_date": "i.schedule_date",
					"sales_order": "i.sales_order",
					"supplier_quotation": "i.supplier_quotation",
				},
				"link_field": "i.material_request_item",
				"link_document_field": "i.material_request",
				# Short of billing, or with a receipt still to bill whatever the order's quantities say
				"pending_conditions": ["""(i.billed_qty < i.qty
					or i.name in (select r.purchase_order_item
						from `tabPurchase Receipt Item` r
						inner join `tabPurchase Receipt` rp on rp.name = r.parent
						where rp.docstatus = 1 and rp.status = 'To Bill'))"""],
				"can_start": True,
			},
			{
				"key": "receipt",
				"doctype": "Purchase Receipt",
				"item_doctype": "Purchase Receipt Item",
				"labels": {
					"document": "Purchase Receipt",
					"date": "Received On",
					"qty": "Received",
					"days": "Days to Receive",
					"pending": "To Bill",
					"stopped": "Closed",
				},
				"fields": {
					**get_purchase_fields("Purchase Receipt", "Purchase Receipt Item", "purchase_receipt_item"),
					"stock_qty": "i.stock_qty",
					"returned_qty": """-(select ifnull(sum(r.stock_qty), 0)
						from `tabPurchase Receipt Item` r
						inner join `tabPurchase Receipt` rp on rp.name = r.parent
						where r.purchase_receipt_item = i.name and rp.docstatus = 1 and rp.is_return = 1
							and rp.reopen_order = 0)""",
				},
				"link_field": "i.purchase_order_item",
				"link_document_field": "i.purchase_order",
				"conditions": ["p.is_return = 0"],
				"pending_conditions": ["i.billed_qty < i.qty"],
				"can_start": True,
			},
			{
				"key": "invoice",
				"doctype": "Purchase Invoice",
				"item_doctype": "Purchase Invoice Item",
				"labels": {
					"document": "Purchase Invoice",
					"date": "Billed On",
					"qty": "Billed",
					"days": "Days to Bill",
					"pending": "To Receive (Billed)",
					"completed": "Billed",
					"reversed": "Debited",
				},
				"fields": {
					**get_purchase_fields("Purchase Invoice", "Purchase Invoice Item", "purchase_invoice_item"),
					"stopped": "0",
					"update_stock": "p.update_stock",
				},
				"link_field": "i.purchase_receipt_item",
				"link_document_field": "i.purchase_receipt",
				"parent_links": [("receipt", "i.purchase_receipt_item"), ("order", "i.purchase_order_item")],
				"conditions": ["p.is_return = 0"],
				"root_conditions": ["ifnull(i.purchase_order_item, '') = ''", "p.update_stock = 0", RECEIVABLE],
				"can_start": True,
			},
		]

	def get_root_lines(self, stage):
		lines = super().get_root_lines(stage)

		if stage.key == "receipt" and not self.is_pending_stage_selected():
			lines += get_receipts_by_invoice(super().get_root_lines(self.receiving_invoice_stage))

		return lines

	def is_document_selected(self):
		return bool(self.filters.purchase_order) or super().is_document_selected()

	def get_date_stage_sources(self, stage):
		if stage.key == "receipt":
			return [stage, self.receiving_invoice_stage]

		return super().get_date_stage_sources(stage)

	def get_child_lines(self, stage, parent_lines):
		if stage.key == "receipt":
			lines = super().get_child_lines(stage, parent_lines)
			lines += get_receipts_by_invoice(super().get_child_lines(self.receiving_invoice_stage, parent_lines))
			return lines

		if stage.key == "invoice":
			lines = super().get_child_lines(stage, [d for d in parent_lines if d.document])
			lines += [frappe._dict(d.invoice_line, parent_line=d.line, is_root=0) for d in parent_lines if d.invoice_line]
			# Billed against the order before it was received
			for d in super().get_child_lines(self.order_invoice_stage, self.lines["order"]):
				d.parent_stage = "order"
				lines.append(d)
			return lines

		return super().get_child_lines(stage, parent_lines)

	def get_filter_conditions(self, stage):
		conditions = super().get_filter_conditions(stage)

		# The chains through the order: its own, and its requests' parts it ordered
		if self.filters.purchase_order:
			if stage.key == "request":
				conditions.append("""exists(select po.name from `tabPurchase Order Item` po
					where po.material_request_item = i.name and po.parent = %(purchase_order)s)""")
			elif stage.key == "order":
				conditions.append("p.name = %(purchase_order)s")
			else:
				conditions.append("1 = 0")

		return conditions

	def is_stage_selected(self, share):
		# To Bill and Billed: whatever arrived, closed receipts too
		if self.filters.stage == "Received":
			return bool(self.get_arrival_date(share))

		return super().is_stage_selected(share)

	def is_share_selected(self, share):
		order = share.path.get("order")
		if self.filters.purchase_order and (not order or order.document != self.filters.purchase_order):
			return False

		if self.filters.supplier:
			*ancestors, line = share.lines
			if self.get_inherited_value(line, ancestors, "supplier") != self.filters.supplier:
				return False

		return super().is_share_selected(share)

	def get_reference_columns(self):
		columns = [
			{"label": _("Supplier"), "fieldname": "supplier", "fieldtype": "Link", "options": "Supplier",
				"width": 100 if self.show_supplier_name else 150},
		]
		if self.show_supplier_name:
			columns.append({"label": _("Supplier Name"), "fieldname": "supplier_name", "fieldtype": "Data",
				"width": 150})

		return columns + [
			{"label": _("Sales Order"), "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order",
				"width": 110},
			{"label": _("Project"), "fieldname": "project", "fieldtype": "Link", "options": "Project", "width": 100},
			{"label": _("Supplier Quotation"), "fieldname": "supplier_quotation", "fieldtype": "Link",
				"options": "Supplier Quotation", "width": 110},
			{"label": _("Branch"), "fieldname": "branch", "fieldtype": "Link", "options": "Branch", "width": 100},
			{"label": _("Cost Center"), "fieldname": "cost_center", "fieldtype": "Link", "options": "Cost Center",
				"width": 120},
		]


def get_purchase_fields(doctype, item_doctype, return_against_field=None):
	qty = "i.stock_qty"
	if return_against_field:
		# Returns that reopen the order take back what they return, as the order counts them
		qty += f""" + (select ifnull(sum(r.stock_qty), 0)
			from `tab{item_doctype}` r
			inner join `tab{doctype}` rp on rp.name = r.parent
			where r.{return_against_field} = i.name and rp.docstatus = 1 and rp.is_return = 1 and rp.reopen_order = 1)"""

	return {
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
		"supplier": "p.supplier",
		"supplier_name": "p.supplier_name",
		**get_dimension_fields(doctype, item_doctype),
		"stopped": "p.status = 'Closed'",
	}


def get_receipts_by_invoice(invoice_lines):
	# Received by the invoice: no receipt document of its own, the invoice line follows it
	return [frappe._dict(d, document=None, invoice_line=d) for d in invoice_lines]
