from frappe import _


def get_data():
	return {
		"fieldname": "stock_adjustment_source",
		"dynamic_links": {
			"stock_adjustment_source": ["Stock Reconciliation", "stock_adjustment_source_type"],
		},
		"transactions": [
			{
				"label": _("Stock Accounting Adjustments"),
				"items": ["Journal Entry"],
			},
		],
	}
