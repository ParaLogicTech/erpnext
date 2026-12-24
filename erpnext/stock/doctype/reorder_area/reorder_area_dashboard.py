from frappe import _


def get_data():
	return {
		"fieldname": "reorder_area",
		"transactions": [
			{
				"label": _("Reordering"),
				"items": ["Reorder Proposal"],
			},
		],
	}
