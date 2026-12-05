import frappe

DOCTYPES = [
	"Cash Flow Mapper",
	"Cash Flow Mapping",
	"Cash Flow Mapping Accounts",
	"Cash Flow Mapping Template",
	"Cash Flow Mapping Template Details",
]


def execute():
	for doctype in DOCTYPES:
		frappe.delete_doc("DocType", doctype, ignore_missing=True, force=True)

	# Deleting a DocType leaves its role permissions behind
	frappe.db.delete("Custom DocPerm", {"parent": ("in", DOCTYPES)})
