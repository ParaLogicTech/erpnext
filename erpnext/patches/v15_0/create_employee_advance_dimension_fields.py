import frappe

from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import make_dimension_field_for_doctype


def execute():
	dts = ["Employee Advance"]
	dimensions = frappe.get_all("Accounting Dimension", pluck="name", order_by="creation")
	for dimension_count, dimension_name in enumerate(dimensions):
		dimension_doc = frappe.get_doc("Accounting Dimension", dimension_name)
		for doctype in dts:
			make_dimension_field_for_doctype(doctype, dimension_doc, dimension_count=dimension_count)
