import frappe

DOCTYPES = [
	"Account Subtype",
	"Bank Guarantee",
	"Cashier Closing",
	"Cashier Closing Payments",
]


def execute():
	for name in DOCTYPES:
		frappe.delete_doc("DocType", name, ignore_missing=True, force=True, delete_permanently=True)

	# Deleting a DocType leaves its role permissions, customisations and its table behind
	frappe.db.delete("Custom DocPerm", {"parent": ("in", DOCTYPES)})
	frappe.db.delete("Custom Field", {"dt": ("in", DOCTYPES)})
	frappe.db.delete("Property Setter", {"doc_type": ("in", DOCTYPES)})
	for name in DOCTYPES:
		frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `tab{name}`")

	frappe.db.delete("Property Setter", {"doc_type": "Bank Account", "field_name": "account_subtype"})
