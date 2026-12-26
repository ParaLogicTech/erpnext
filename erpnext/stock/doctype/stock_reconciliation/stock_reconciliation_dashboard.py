from frappe import _


def get_data():
	return {
		"fieldname": "adjustment_source",
		"dynamic_links": {
			"adjustment_source": ["Stock Reconciliation", "adjustment_source_type"],
		},
		"transactions": [
			{
				"label": _("Stock Accounting Adjustments"),
				"items": ["Journal Entry"],
			},
		],
	}
