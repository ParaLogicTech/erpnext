from frappe import _


def get_data():
	return {
		"fieldname": "pick_list",
		"internal_links": {
			"Sales Order": ["locations", "sales_order"],
		},
		"transactions": [
			{
				"label": _("Fulfilment"),
				"items": ["Delivery Note", "Stock Entry"],
			},
			{
				"label": _("Previous Documents"),
				"items": ["Sales Order"],
			},
		],
	}
