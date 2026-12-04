import frappe

DOCTYPES = [
	"Bank Statement Transaction Entry",
	"Bank Statement Transaction Invoice Item",
	"Bank Statement Transaction Payment Item",
	"Bank Statement Settings",
	"Bank Statement Settings Item",
	"Bank Statement Transaction Settings",
	"Bank Statement Transaction Settings Item",
]


def execute():
	for doctype in DOCTYPES:
		frappe.delete_doc("DocType", doctype, ignore_missing=True, force=True)

	# Deleting a DocType leaves its role permissions behind
	frappe.db.delete("Custom DocPerm", {"parent": ("in", DOCTYPES)})
