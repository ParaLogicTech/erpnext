import frappe

# Their DocTypes were deleted by remove_cash_flow_mapper and remove_bank_statement_transaction_entry,
# which left the tables behind
DOCTYPES = [
	"Bank Statement Settings",
	"Bank Statement Settings Item",
	"Bank Statement Transaction Entry",
	"Bank Statement Transaction Invoice Item",
	"Bank Statement Transaction Payment Item",
	"Bank Statement Transaction Settings",
	"Bank Statement Transaction Settings Item",
	"Cash Flow Mapper",
	"Cash Flow Mapping",
	"Cash Flow Mapping Accounts",
	"Cash Flow Mapping Template",
	"Cash Flow Mapping Template Details",
]


def execute():
	for name in DOCTYPES:
		if frappe.db.exists("DocType", name):
			continue

		frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `tab{name}`")
