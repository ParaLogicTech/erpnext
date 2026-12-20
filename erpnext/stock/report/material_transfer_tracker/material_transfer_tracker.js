// Copyright (c) 2026, ParaLogic and Contributors
// For license information, please see license.txt

frappe.query_reports["Material Transfer Tracker"] = erpnext.order_tracker.get_report({
	report_name: "Material Transfer Tracker",
	date_options: [
		{value: "send", label: __("Sent Date")},
		{value: "receive", label: __("Received Date")},
	],
	stages: [
		{value: "To Send", label: __("To Send"), color: "var(--red-700)"},
		{value: "In Transit", label: __("In Transit"), color: "var(--purple-600)"},
		{value: "Received", label: __("Received"), color: "var(--green-800)"},
	],
	material_request_type: "Material Transfer",
});
