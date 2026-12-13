import frappe

DOCTYPES = [
	"Lower Deduction Certificate",
	"Tax Withholding Account",
	"Tax Withholding Category",
	"Tax Withholding Rate",
]

REMOVED_FIELDS = {
	"Purchase Invoice": ["apply_tds", "tax_withholding_category"],
	"Supplier": ["pan", "tax_withholding_category"],
}


def execute():
	for name in DOCTYPES:
		frappe.delete_doc("DocType", name, ignore_missing=True, force=True, delete_permanently=True)

	# Deleting a DocType leaves its role permissions, customisations and its table behind
	frappe.db.delete("Custom DocPerm", {"parent": ("in", DOCTYPES)})
	frappe.db.delete("Custom Field", {"dt": ("in", DOCTYPES)})
	frappe.db.delete("Property Setter", {"doc_type": ("in", DOCTYPES)})
	for name in DOCTYPES:
		frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `tab{name}`")

	for doctype, fieldnames in REMOVED_FIELDS.items():
		frappe.db.delete("Property Setter", {"doc_type": doctype, "field_name": ("in", fieldnames)})
