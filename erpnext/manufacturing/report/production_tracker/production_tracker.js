// Copyright (c) 2026, ParaLogic and Contributors
// For license information, please see license.txt

frappe.query_reports["Production Tracker"] = erpnext.order_tracker.get_report({
	report_name: "Production Tracker",
	date_options: [
		{value: "work_order", label: __("Work Order Date")},
		{value: "production", label: __("Produced Date")},
		{value: "packing", label: __("Packed Date")},
	],
	stages: [
		{value: "To Plan", label: __("To Plan"), color: "var(--red-700)"},
		{value: "To Produce", label: __("To Produce"), color: "var(--purple-600)"},
		{value: "To Pack", label: __("To Pack"), color: "var(--blue-700)"},
		{value: "Completed", label: __("Completed"), color: "var(--green-800)"},
	],
	material_request_type: "Manufacture",
	filters: [
		{
			fieldname: "work_order",
			label: __("Work Order"),
			fieldtype: "Link",
			options: "Work Order",
			get_query: function() {
				return {
					filters: {
						"company": frappe.query_report.get_filter_value("company"),
						"docstatus": 1,
					},
				};
			},
		},
		{
			fieldname: "sales_order",
			label: __("Sales Order"),
			fieldtype: "Link",
			options: "Sales Order",
			get_query: function() {
				return {
					filters: {
						"company": frappe.query_report.get_filter_value("company"),
						"docstatus": 1,
					},
				};
			},
		},
		{
			fieldname: "customer",
			label: __("Customer"),
			fieldtype: "Link",
			options: "Customer",
		},
	],
});
