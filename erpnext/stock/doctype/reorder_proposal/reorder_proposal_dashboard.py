from frappe import _


def get_data():
	return {
		"fieldname": "reorder_proposal",
		"transactions": [
			{
				"label": _("Ordering"),
				"items": ["Material Request"],
			},
		],
	}
