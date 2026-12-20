// Copyright (c) 2026, ParaLogic and Contributors
// For license information, please see license.txt

frappe.query_reports["Sales Tracker"] = erpnext.order_tracker.get_report({
	report_name: "Sales Tracker",
	date_options: [
		{value: "order", label: __("Order Date")},
		{value: "delivery", label: __("Delivered Date")},
		{value: "invoice", label: __("Billed Date")},
	],
	stages: [
		{value: "To Order", label: __("To Order"), color: "var(--red-700)"},
		{value: "To Deliver", label: __("To Deliver"), color: "var(--purple-600)"},
		{value: "To Deliver (Billed)", label: __("To Deliver (Billed)"), color: "var(--orange-600)"},
		{value: "To Bill", label: __("To Bill"), color: "var(--blue-700)"},
		{value: "Completed", label: __("Completed"), color: "var(--green-800)"},
		{value: "Credited", label: __("Credited")},
		{value: "Returned", label: __("Returned")},
	],
	filters: [
		{
			fieldname: "quotation",
			label: __("Quotation"),
			fieldtype: "Link",
			options: "Quotation",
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
