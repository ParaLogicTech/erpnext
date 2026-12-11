import frappe

from erpnext.permissions import VALUATION_PERMLEVEL


def execute():
	# Valuation fields moved to VALUATION_PERMLEVEL, which follows Stock Settings' Restrict Valuation to Role. Sites
	# that set that role and had moved these fields to another level by Property Setter would keep them there, out of
	# the role's reach. Sites without a role keep theirs: their own permission levels are what hides valuation there.
	if not frappe.db.get_single_value("Stock Settings", "restrict_stock_valuation_to_role"):
		return

	valuation_fields = frappe.get_all("DocField", filters={"permlevel": VALUATION_PERMLEVEL},
		fields=["parent", "fieldname"])
	for d in valuation_fields:
		for name in frappe.get_all("Property Setter", filters={
			"doc_type": d.parent,
			"field_name": d.fieldname,
			"property": "permlevel",
		}, pluck="name"):
			frappe.delete_doc("Property Setter", name)
