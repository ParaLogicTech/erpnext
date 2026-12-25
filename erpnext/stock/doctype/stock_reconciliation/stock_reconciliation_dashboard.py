from frappe import _


def get_data():
	return {
		"fieldname": "stock_reconciliation",
		"transactions": [
			{
				"label": _("Stock Accounting Adjustments"),
				"items": ["Journal Entry"],
			},
		],
	}
