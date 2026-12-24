from frappe import _


def get_data():
	return {
		"fieldname": "reorder_policy",
		"transactions": [
			{
				"label": _("Used By"),
				"items": ["Reorder Area"],
			},
		],
	}
