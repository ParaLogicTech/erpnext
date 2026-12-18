// Copyright (c) 2026, ParaLogic and Contributors
// For license information, please see license.txt

frappe.query_reports["Purchase Tracker"] = {
	"filters": [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			bold: 1,
		},
		{
			fieldname: "date_based_on",
			label: __("Date Based On"),
			fieldtype: "Select",
			options: [
				{value: "activity", label: __("Activity Date")},
				{value: "start", label: __("Start Date")},
				{value: "order", label: __("Order Date")},
				{value: "receipt", label: __("Received Date")},
				{value: "invoice", label: __("Billed Date")},
			],
			default: "activity",
			reqd: 1,
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "qty_field",
			label: __("Quantity Type"),
			fieldtype: "Select",
			options: ["Stock Qty", "Contents Qty", "Transaction Qty"],
			default: "Stock Qty",
			reqd: 1,
		},
		{
			fieldname: "stage",
			label: __("Stage"),
			fieldtype: "Select",
			options: [
				"",
				{value: "Pending", label: __("Pending")},
				{value: "To Order", label: __("To Order")},
				{value: "To Receive", label: __("To Receive")},
				{value: "To Bill", label: __("To Bill")},
				{value: "Billed", label: __("Billed")},
				{value: "Received", label: __("Received")},
				{value: "Closed", label: __("Closed")},
			],
			default: "Pending",
		},
		{
			fieldname: "material_request",
			label: __("Material Request"),
			fieldtype: "Link",
			options: "Material Request",
			get_query: function() {
				return {
					filters: {
						"company": frappe.query_report.get_filter_value("company"),
						"material_request_type": "Purchase",
						"docstatus": 1,
					},
				};
			},
		},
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
		{
			fieldname: "warehouse",
			label: __("Warehouse"),
			fieldtype: "Link",
			options: "Warehouse",
			get_query: function() {
				return {
					filters: {"company": frappe.query_report.get_filter_value("company")},
				};
			},
		},
		{
			fieldname: "item_code",
			label: __("Item"),
			fieldtype: "Link",
			options: "Item",
			get_query: function() {
				return {
					query: "erpnext.controllers.queries.item_query",
					filters: {"include_disabled": 1, "include_templates": 1},
				};
			},
		},
		{
			fieldname: "item_group",
			label: __("Item Group"),
			fieldtype: "Link",
			options: "Item Group",
		},
		{
			fieldname: "brand",
			label: __("Brand"),
			fieldtype: "Link",
			options: "Brand",
		},
		{
			fieldname: "project",
			label: __("Project"),
			fieldtype: "Link",
			options: "Project",
		},
		{
			fieldname: "branch",
			label: __("Branch"),
			fieldtype: "Link",
			options: "Branch",
		},
		{
			fieldname: "cost_center",
			label: __("Cost Center"),
			fieldtype: "Link",
			options: "Cost Center",
			get_query: function() {
				return {
					filters: {"company": frappe.query_report.get_filter_value("company")},
				};
			},
		},
		{
			fieldname: "tree_view",
			label: __("Tree View"),
			fieldtype: "Check",
		},
	],
	formatter: function(value, row, column, data, default_formatter) {
		let style = {};

		// A document's quantity already counted on an earlier row
		if (value == null && data && data[`${column.fieldname}_repeated`] != null) {
			value = data[`${column.fieldname}_repeated`];
			style["color"] = "var(--gray-500)";
		}

		if (column.fieldname == "pending_qty" && value != null) {
			style["font-weight"] = "bold";
			style["color"] = flt(value) > 0 ? "var(--orange-500)" : "var(--blue-700)";
		}

		if (column.fieldname == "stage") {
			let colors = {
				"To Order": "var(--red-700)",
				"To Receive": "var(--purple-600)",
				"To Bill": "var(--blue-700)",
				"Billed": "var(--green-800)",
			};
			if (colors[value]) {
				style["color"] = colors[value];
			}
		}

		if (column.fieldname == "delay_days") {
			if (flt(value) > 0) {
				style["color"] = "var(--red-600)";
			}
		}

		return default_formatter(value, row, column, data, {css: style});
	},
	"initial_depth": 0,
};
