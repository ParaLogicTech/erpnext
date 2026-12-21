// Copyright (c) 2026, ParaLogic and Contributors
// For license information, please see license.txt

frappe.query_reports["Requested Items To Be Ordered"] = {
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
			fieldname: "qty_field",
			label: __("Quantity Type"),
			fieldtype: "Select",
			options: ["Stock Qty", "Contents Qty", "Transaction Qty"],
			default: "Stock Qty",
			reqd: 1,
		},
		{
			fieldname: "name",
			label: __("Material Request"),
			fieldtype: "Link",
			options: "Material Request",
		},
		{
			fieldname: "material_request_type",
			label: __("Request Type"),
			fieldtype: "Select",
			options: ["", "Purchase", "Material Transfer", "Material Issue", "Manufacture", "Customer Provided"],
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
	],
	formatter: function(value, row, column, data, default_formatter) {
		let style = {};

		if (column.fieldname == "remaining_qty") {
			style["font-weight"] = "bold";
		}

		if (column.fieldname == "ordered_qty") {
			if (flt(value)) {
				style["color"] = "blue";
			} else {
				value = null;
			}
		}

		if (column.fieldname == "delay_days") {
			if (flt(value) > 0) {
				style["color"] = "red";
			}
		}

		return default_formatter(value, row, column, data, {css: style});
	},
};
