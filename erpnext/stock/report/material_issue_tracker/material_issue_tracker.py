from frappe import _

from erpnext.accounts.report.utils import get_item_or_document_field
from erpnext.stock.report.item_tracker import ItemTracker


def execute(filters=None):
	return MaterialIssueTracker(filters).run()


class MaterialIssueTracker(ItemTracker):
	reference_fields = ("sales_order", "project", "branch", "cost_center")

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
					"pending": "To Issue",
				},
				"fields": get_request_fields(),
				"conditions": ["p.material_request_type = 'Material Issue'"],
				"document_filter": "material_request",
				"pending_conditions": ["i.received_qty < i.stock_qty", "p.status != 'Stopped'"],
			},
			{
				"key": "issue",
				"doctype": "Stock Entry",
				"item_doctype": "Stock Entry Detail",
				"labels": {
					"document": "Issue Entry",
					"date": "Issued On",
					"qty": "Issued",
					"days": "Days to Issue",
					"completed": "Issued",
				},
				"fields": {
					**get_stock_entry_fields(),
					"warehouse": "i.s_warehouse",
				},
				"link_field": "i.material_request_item",
				"link_document_field": "i.material_request",
				"root_conditions": ["p.purpose = 'Material Issue'"],
				"can_start": True,
			},
		]

	def get_reference_columns(self):
		return get_reference_columns()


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


def get_stock_entry_fields():
	return {
		"date": "p.posting_date",
		"qty": "i.stock_qty",
		"item_code": "i.item_code",
		"item_name": "i.item_name",
		"company": "p.company",
		"uom": "i.uom",
		"stock_uom": "i.stock_uom",
		"conversion_factor": "i.conversion_factor",
		"alt_uom": "i.alt_uom",
		"alt_uom_size": "i.alt_uom_size",
		"schedule_date": "NULL",
		"sales_order": "NULL",
		**get_dimension_fields("Stock Entry", "Stock Entry Detail"),
		"stopped": "0",
	}


def get_dimension_fields(doctype, item_doctype):
	return {
		fieldname: get_item_or_document_field(fieldname, doctype, item_doctype)
		for fieldname in ("project", "branch", "cost_center")
	}


def get_reference_columns():
	return [
		{"label": _("Sales Order"), "fieldname": "sales_order", "fieldtype": "Link", "options": "Sales Order",
			"width": 110},
		{"label": _("Project"), "fieldname": "project", "fieldtype": "Link", "options": "Project", "width": 100},
		{"label": _("Branch"), "fieldname": "branch", "fieldtype": "Link", "options": "Branch", "width": 100},
		{"label": _("Cost Center"), "fieldname": "cost_center", "fieldtype": "Link", "options": "Cost Center",
			"width": 120},
	]
