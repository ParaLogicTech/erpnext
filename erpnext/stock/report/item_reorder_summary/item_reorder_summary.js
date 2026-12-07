// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["Item Reorder Summary"] = {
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
			fieldname: "group_by_1",
			label: __("Group By Level 1"),
			fieldtype: "Select",
			options: ["Group by Class", "Group by Status"],
			default: "Group by Class",
		},
		{
			fieldname: "group_by_2",
			label: __("Group By Level 2"),
			fieldtype: "Select",
			options: ["", "Group by Class", "Group by Status"],
			default: "",
		},
	],

	onload(report) {
		report.page.add_inner_button(__("Item Reorder Status"), () => {
			frappe.set_route("query-report", "Item Reorder Status", report.get_filter_values());
		});
	},

	formatter(value, row, column, data, default_formatter) {
		let options = {
			css: {},
			link_target: "_blank",
		};
		let is_data_row = data && !data.is_total_row;

		// Same shades as other erpnext reports: green and blue need darker ones to read as text
		let theme_color = (color) => `var(--${color}-${{green: 800, blue: 700}[color] || 600})`;

		if (column.fieldname == "group_value" && is_data_row) {
			if (data.group_field == "movement_class") {
				if (data.indicator_color) {
					options.css["color"] = theme_color(data.indicator_color);
				}
				options.link_href = `/app/item-movement-class/${encodeURIComponent(data.group_value)}`;
			} else if (data.group_field == "status") {
				let status_colors = {
					"Backorder": "orange",
					"Out of Stock": "red",
					"Low Stock": "orange",
					"On Order": "blue",
					"OK": "green",
					"Excess": "purple",
					"No Rate": "red",
				};
				if (status_colors[data.group_value]) {
					options.css["color"] = theme_color(status_colors[data.group_value]);
				}
				value = __(data.group_value);
			}

			return default_formatter(value, row, column, data, options);
		}

		if (column.fieldname == "out_of_stock" && is_data_row && !flt(value) && cint(data.stocked_items)) {
			// Every stocked item has stock: only meaningful where items are kept on the shelf
			options.css["color"] = "var(--green-800)";
		} else if (is_data_row && !flt(value)) {
			options.css["color"] = "var(--gray-500)";
		} else if (column.fieldname == "out_of_stock" && flt(value) > 0) {
			options.css["color"] = "var(--red-600)";
		} else if (["backorders", "excess_value"].includes(column.fieldname) && flt(value) > 0) {
			options.css["color"] = "var(--orange-600)";
		} else if (column.fieldname == "suggested_value" && flt(value) > 0) {
			options.css["font-weight"] = "bold";
		}

		// URLS: each value opens the Item Reorder Status rows it counts
		if (is_data_row && data.group_field && column.fieldname) {
			let filters = frappe.query_report.get_filter_values();
			delete filters.group_by_1;
			delete filters.group_by_2;

			// A row under a group carries both its own and its parent's group value
			if (data.movement_class) {
				filters.movement_class = data.movement_class;
			}
			if (data.status) {
				filters.status = data.status;
			}

			let items_filter_by_column = {
				stocked_items: "Stocked",
				items_with_stock: "With Stock",
				stock_value: "With Stock",
				stock_value_percent: "With Stock",
				items_to_order: "To Order",
				suggested_value: "To Order",
				excess_value: "With Excess",
			};
			if (items_filter_by_column[column.fieldname]) {
				filters.items_filter = items_filter_by_column[column.fieldname];
			}

			let status_by_column = {
				out_of_stock: "Out of Stock",
				backorders: "Backorder",
			};
			if (status_by_column[column.fieldname]) {
				filters.status = status_by_column[column.fieldname];
			}

			const query_string = Object.entries(filters)
				.map(([key, val]) => `${key}=${encodeURIComponent(val)}`)
				.join("&");
			options.link_href = `/app/query-report/Item Reorder Status?${query_string}`;
		}

		return default_formatter(value, row, column, data, options);
	},
};
