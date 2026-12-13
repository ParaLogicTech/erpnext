
from frappe import _


def get_data():
	return {
		"fieldname": "bank",
		"transactions": [
			{
				"label": _("Bank Details"),
				"items": ["Bank Account"],
			},
			{
				"label": _("Payments"),
				"items": ["Payment Entry", "Payment Request"],
			},
		],
	}
