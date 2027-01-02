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
			fieldname: "movement_class",
			label: __("Movement Class"),
			fieldtype: "Link",
			options: "Item Movement Class",
		},
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: ["", "Backorder", "Out of Stock", "Low Stock", "On Order", "OK", "Excess", "No Levels"]
				.map((status) => (status ? {value: status, label: __(status)} : "")),
		},
		{
			fieldname: "show_only",
			label: __("Show Only"),
			fieldtype: "Select",
			options: ["", "Stocked", "With Stock", "To Order", "With Excess", "Excluded from Reordering"]
				.map((option) => (option ? {value: option, label: __(option)} : "")),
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
			fieldname: "branch",
			label: __("Branch"),
			fieldtype: "Link",
			options: "Branch",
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

		if (data && column.fieldname == "status") {
			let color = erpnext.stock.reorder.status_colors[data.status];
			if (color) {
				style["color"] = erpnext.stock.reorder.theme_color(color);
			}

			value = data.status ? __(data.status) : value;
		}

		let plan_link_fields = ["movement_class", "picks_12m", "qty_12m", "status", "suggested_qty"];
		if (data && data.name && data.status && plan_link_fields.includes(column.fieldname)) {
			options.link_href = `/app/item-reorder-plan/${encodeURIComponent(data.name)}`;
			options.link_target = "_blank";
		}

		let stock_link = data?.name && frappe.query_reports["Item Reorder Status"].get_stock_link(column.fieldname, data);
		if (stock_link) {
			options.link_href = stock_link;
			options.link_target = "_blank";
		}

		if (data && column.fieldname == "lead_time_source" && data.lead_time_source) {
			if (data.lead_time_source == "Policy") {
				style["color"] = "var(--yellow-700)";
			}
			value = __(data.lead_time_source);
		}

		if (data && column.fieldname == "movement_class" && data.movement_class_color) {
			style["color"] = erpnext.stock.reorder.theme_color(data.movement_class_color);
		}

		let level_fields = ["forecast", "safety_stock", "reorder_level", "max_level"];
		if (data && level_fields.includes(column.fieldname) && !flt(value)) {
			style["color"] = "var(--gray-500)";
		}

		if (data && column.fieldname == "actual_qty" && flt(value) <= 0) {
			let is_shortage = flt(value) < 0 || flt(data.reorder_level) > 0;
			style["color"] = is_shortage ? "var(--red-600)" : "var(--gray-500)";
		}

		let incoming_fields = ["total_ordered_qty", "indented_qty", "in_transit_qty"];
		let balance_fields = ["projected_qty", "available_qty"];
		let quantity_fields = [...incoming_fields, "total_reserved_qty", ...balance_fields, "suggested_qty"];
		if (data && quantity_fields.includes(column.fieldname)) {
			if (!flt(value)) {
				style["color"] = "var(--gray-500)";
			} else if (balance_fields.includes(column.fieldname) && flt(value) < 0) {
				style["color"] = "var(--red-600)";
			} else if (incoming_fields.includes(column.fieldname) && flt(value) > 0) {
				style["color"] = erpnext.stock.reorder.theme_color("blue");
			} else if (column.fieldname == "indented_qty" && flt(value) < 0) {
				style["color"] = "var(--yellow-700)";
			} else if (column.fieldname == "suggested_qty") {
				style["font-weight"] = "bold";
			}
		}

		if (data && column.fieldname == "expired_qty") {
			style["color"] = flt(value) > 0 ? "var(--red-600)" : "var(--gray-500)";
		}

		if (data && column.fieldname == "valuation_rate" && flt(value) <= 0) {
			style["color"] = "var(--red-600)";
		}

		if (data && column.fieldname == "stock_value" && flt(value) <= 0) {
			let is_missing = flt(value) < 0 || flt(data.actual_qty) > 0;
			style["color"] = is_missing ? "var(--red-600)" : "var(--gray-500)";
		}

		if (data && ["excess_qty", "excess_value"].includes(column.fieldname)) {
			style["color"] = flt(value) > 0 ? "var(--orange-600)" : "var(--gray-500)";
		}

		if (data && /^m\d{2}$/.test(column.fieldname) && flt(value) <= 0) {
			style["color"] = flt(value) < 0 ? "var(--red-600)" : "var(--gray-500)";
		}

		if (data && ["picks_12m", "qty_12m"].includes(column.fieldname) && flt(value) <= 0) {
			style["color"] = "var(--red-600)";
		}

		options.css = style;
		return default_formatter(value, row, column, data, options);
	},

	get_stock_link(fieldname, data) {
		let item_code = data.item_code;
		let company = data.company;
		let links = {
			actual_qty: ["query-report/Stock Balance", {company, item_code}],
			expired_qty: ["query-report/Batch Item Expiry Status", {company, item_code, status: "Expired"}],
			projected_qty: ["query-report/Stock Projected Qty", {company, item_code}],
			ordered_qty: ["query-report/Purchase Items To Be Received", {company, item_code}],
			planned_qty: ["query-report/Production Items To Be Produced", {company, item_code}],
			in_transit_qty: ["query-report/Transit Items To Be Received", {company, item_code}],
			indented_qty: ["query-report/Requested Items To Be Ordered", {company, item_code}],
			reserved_qty: ["query-report/Sales Items To Be Delivered", {company, item_code}],
			packed_qty_for_customers: ["query-report/Packed Items To Be Delivered", {company, item_code, packed_for_customers: 1}],
			reserved_qty_for_production: ["query-report/Production Items To Be Consumed", {company, item_code}],
			reserved_qty_for_sub_contract: ["purchase-order", {
				company,
				"Purchase Order Item Supplied.rm_item_code": item_code,
				docstatus: 1,
				status: ["!=", "Closed"],
				receipt_status: "To Receive",
			}],
		};

		let total_parts = {
			total_ordered_qty: ["ordered_qty", "planned_qty"],
			total_reserved_qty: [
				"reserved_qty",
				"packed_qty_for_customers",
				"reserved_qty_for_production",
				"reserved_qty_for_sub_contract",
			],
		};

		// A total opens its only part's report
		let parts = total_parts[fieldname];
		if (parts) {
			let used_parts = parts.filter((part) => flt(data[part]));
			fieldname = used_parts.length == 1 ? used_parts[0] : "projected_qty";
		}

		let link = links[fieldname];
		if (!link) {
			return null;
		}

		let [route, filters] = link;
		let query_string = Object.entries(filters)
			.filter(([, value]) => value)
			.map(([key, value]) => {
				value = typeof value === "string" ? value : JSON.stringify(value);
				return `${encodeURIComponent(key)}=${encodeURIComponent(value)}`;
			})
			.join("&");
		return `/app/${route}?${query_string}`;
	},

	initial_depth: 0,
};
