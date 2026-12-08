// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["Item Reorder Status"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			bold: 1,
			default: frappe.defaults.get_user_default("Company"),
		},
		{
			fieldname: "reorder_area",
			label: __("Reorder Area"),
			fieldtype: "Link",
			options: "Reorder Area",
			get_query() {
				let filters = {};
				let company = frappe.query_report.get_filter_value("company");
				let branch = frappe.query_report.get_filter_value("branch");
				if (company) {
					filters.company = company;
				}
				if (branch) {
					filters.branch = branch;
				}
				return {filters: filters};
			},
		},
		{
			fieldname: "branch",
			label: __("Branch"),
			fieldtype: "Link",
			options: "Branch",
		},
		{
			fieldname: "movement_class",
			label: __("Movement Class"),
			fieldtype: "Link",
			options: "Item Movement Class",
		},
		{
			fieldname: "item_code",
			label: __("Item"),
			fieldtype: "Link",
			options: "Item",
			get_query() {
				return {query: "erpnext.controllers.queries.item_query"};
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
			fieldname: "default_supplier",
			label: __("Default Supplier"),
			fieldtype: "Link",
			options: "Supplier",
		},
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			// Values stay fixed keys for the server; only the labels are translated
			options: ["", "Backorder", "Out of Stock", "Low Stock", "On Order", "OK", "Excess", "No Levels"]
				.map((status) => (status ? {value: status, label: __(status)} : "")),
		},
		{
			fieldname: "items_filter",
			label: __("Items Filter"),
			fieldtype: "Select",
			options: ["", "Stocked", "With Stock", "To Order", "With Excess"]
				.map((option) => (option ? {value: option, label: __(option)} : "")),
		},
		{
			fieldname: "group_by_1",
			label: __("Group By Level 1"),
			fieldtype: "Select",
			options: ["", "Group by Reorder Area", "Group by Class", "Group by Status", "Group by Item", "Group by Item Group", "Group by Brand", "Group by Default Supplier"],
			default: "",
		},
		{
			fieldname: "group_by_2",
			label: __("Group By Level 2"),
			fieldtype: "Select",
			options: ["", "Group by Reorder Area", "Group by Class", "Group by Status", "Group by Item", "Group by Item Group", "Group by Brand", "Group by Default Supplier"],
			default: "",
		},
		{
			fieldname: "show_monthly",
			label: __("Show Monthly Demand"),
			fieldtype: "Check",
		},
	],

	formatter(value, row, column, data, default_formatter) {
		let style = {};
		let options = {};
		// Same shades as other erpnext reports: green and blue need darker ones to read as text
		let shades = {green: 800, blue: 700};
		let theme_color = (color) => `var(--${color}-${shades[color] || 600})`;

		if (data && column.fieldname == "status") {
			let colors = {
				"Backorder": "orange",
				"Out of Stock": "red",
				"Low Stock": "orange",
				"On Order": "blue",
				"OK": "green",
				"Excess": "purple",
			};
			if (colors[data.status]) {
				style["color"] = theme_color(colors[data.status]);
			}

			// The status is a fixed key in the data: show it translated
			value = data.status ? __(data.status) : value;
		}

		// The plan explains the class, the status and the suggested qty: its demand, calculation and live stock.
		// Group rows have no single plan.
		if (data && data.name && data.status && ["movement_class", "status", "suggested_qty"].includes(column.fieldname)) {
			options.link_href = `/app/item-reorder-plan/${encodeURIComponent(data.name)}`;
			options.link_target = "_blank";
		}

		if (data && column.fieldname == "lead_time_source" && data.lead_time_source) {
			// A fallback: neither the item nor its supplier has a lead time
			if (data.lead_time_source == "Policy") {
				style["color"] = "var(--yellow-700)";
			}
			value = __(data.lead_time_source);
		}

		if (data && column.fieldname == "movement_class" && data.movement_class_color) {
			style["color"] = theme_color(data.movement_class_color);
		}

		if (data && ["forecast", "safety_stock", "reorder_level", "max_level"].includes(column.fieldname) && !flt(value)) {
			style["color"] = "var(--gray-500)";
		}

		// An empty shelf matters only for items that should be stocked
		if (data && column.fieldname == "actual_qty" && flt(value) <= 0) {
			let is_shortage = flt(value) < 0 || flt(data.reorder_level) > 0;
			style["color"] = is_shortage ? "var(--red-600)" : "var(--gray-500)";
		}

		if (data && ["ordered_qty", "indented_qty", "reserved_qty", "projected_qty", "suggested_qty"].includes(column.fieldname)) {
			if (!flt(value)) {
				style["color"] = "var(--gray-500)";
			} else if (column.fieldname == "projected_qty" && flt(value) < 0) {
				style["color"] = "var(--red-600)";
			} else if (column.fieldname == "suggested_qty") {
				style["font-weight"] = "bold";
			}
		}

		// Without a rate the item gets the cheapest cost band and its stock and orders have no value
		if (data && column.fieldname == "valuation_rate" && flt(value) <= 0) {
			style["color"] = "var(--red-600)";
		}

		// Stock without value means a missing rate; no stock means no value
		if (data && column.fieldname == "stock_value" && flt(value) <= 0) {
			let is_missing = flt(value) < 0 || flt(data.actual_qty) > 0;
			style["color"] = is_missing ? "var(--red-600)" : "var(--gray-500)";
		}

		if (data && ["excess_qty", "excess_value"].includes(column.fieldname)) {
			style["color"] = flt(value) > 0 ? "var(--orange-600)" : "var(--gray-500)";
		}

		// Monthly demand: no demand fades out, net returns stand out
		if (data && /^m\d{2}$/.test(column.fieldname) && flt(value) <= 0) {
			style["color"] = flt(value) < 0 ? "var(--red-600)" : "var(--gray-500)";
		}

		if (data && ["picks_12m", "qty_12m"].includes(column.fieldname) && flt(value) <= 0) {
			style["color"] = "var(--red-600)";
		}

		options.css = style;
		return default_formatter(value, row, column, data, options);
	},

	initial_depth: 0,
};
