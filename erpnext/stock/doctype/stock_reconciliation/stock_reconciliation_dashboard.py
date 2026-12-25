from frappe import _


def get_data():
	return {
		"fieldname": "stock_reconciliation",
		"transactions": [
			{
				"label": _("Stock Cost Adjustments"),
				"items": ["Journal Entry"],
			},
		],
	}
