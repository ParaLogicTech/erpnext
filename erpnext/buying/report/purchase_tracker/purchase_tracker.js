// Copyright (c) 2026, ParaLogic and Contributors
// For license information, please see license.txt

frappe.query_reports["Purchase Tracker"] = erpnext.order_tracker.get_report({
	report_name: "Purchase Tracker",
	date_options: [
		{value: "order", label: __("Order Date")},
		{value: "receipt", label: __("Received Date")},
		{value: "invoice", label: __("Billed Date")},
	],
	stages: [
		{value: "To Order", label: __("To Order"), color: "var(--red-700)"},
		{value: "To Receive", label: __("To Receive"), color: "var(--purple-600)"},
		{value: "To Receive (Billed)", label: __("To Receive (Billed)"), color: "var(--orange-600)"},
		{value: "To Bill", label: __("To Bill"), color: "var(--blue-700)"},
		{value: "Billed", label: __("Billed"), color: "var(--green-800)"},
		{value: "Received", label: __("Received")},
		{value: "Debited", label: __("Debited")},
		{value: "Returned", label: __("Returned")},
	],
	material_request_type: "Purchase",
	filters: [
		{
			fieldname: "purchase_order",
			label: __("Purchase Order"),
			fieldtype: "Link",
			options: "Purchase Order",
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
			fieldname: "supplier",
			label: __("Supplier"),
			fieldtype: "Link",
			options: "Supplier",
		},
	],
});
