import frappe

DOCTYPES = [
	"C-Form",
	"C-Form Invoice Detail",
	"GST HSN Code",
	"GST Settings",
	"GSTR 3B Report",
	"Import Supplier Invoice",
]

REPORTS = [
	"Electronic Invoice Register",
	"Eway Bill",
	"Fichier des Ecritures Comptables [FEC]",
	"GST Itemised Purchase Register",
	"GST Itemised Sales Register",
	"GST Purchase Register",
	"GST Sales Register",
	"GSTR-1",
	"GSTR-2",
	"HSN-wise-summary of outward supplies",
]

PRINT_FORMATS = [
	"GST Purchase Invoice",
	"Purchase eInvoice",
]


def execute():
	for name in PRINT_FORMATS:
		frappe.delete_doc("Print Format", name, ignore_missing=True, force=True)

	for name in REPORTS:
		frappe.delete_doc("Report", name, ignore_missing=True, force=True)

	for name in DOCTYPES:
		frappe.delete_doc("DocType", name, ignore_missing=True, force=True)

	# Deleting a DocType leaves its role permissions and a Single's values behind
	frappe.db.delete("Custom DocPerm", {"parent": ("in", DOCTYPES)})
	frappe.db.delete("Singles", {"doctype": ("in", DOCTYPES)})
