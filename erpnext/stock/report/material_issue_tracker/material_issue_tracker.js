// Copyright (c) 2026, ParaLogic and Contributors
// For license information, please see license.txt

frappe.query_reports["Material Issue Tracker"] = erpnext.order_tracker.get_report({
	report_name: "Material Issue Tracker",
	date_options: [
		{value: "issue", label: __("Issued Date")},
	],
	stages: [
		{value: "To Issue", label: __("To Issue"), color: "var(--red-700)"},
		{value: "Issued", label: __("Issued"), color: "var(--green-800)"},
	],
	material_request_type: "Material Issue",
});
