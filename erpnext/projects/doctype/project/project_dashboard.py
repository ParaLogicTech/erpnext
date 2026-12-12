from frappe import _


def get_data():
	return {
		"heatmap": False,
		"heatmap_message": _("This is based on the Time Sheets created against this project"),
		"fieldname": "project",
		"transactions": [
			{
				"label": _("Sales"),
				"items": ["Quotation", "Sales Order", "Proforma Invoice", "Sales Invoice"],
			},
			{
				"label": _("Material"),
				"items": ["Material Request", "Pick List", "Stock Entry", "Delivery Note"],
			},
			{
				"label": _("Tasks"),
				"items": ["Task", "Issue", "Timesheet"],
			},
			{
				"label": _("Purchase"),
				"items": ["Purchase Order", "Purchase Receipt", "Purchase Invoice"],
			},
			{
				"label": _("Accounting"),
				"items": ["Journal Entry", "Payment Entry", "Payment Request"],
			},
			{
				"label": _("Expenses"),
				"items": ["Employee Advance", "Expense Claim", "Service Warranty"],
			},
		],
	}
