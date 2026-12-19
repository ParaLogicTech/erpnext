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
			options: ["", "Stocked", "With Stock", "To Order", "With Excess", "Excluded from Reordering"]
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
		let theme_color = erpnext.stock.reorder.theme_color;

		if (data && column.fieldname == "status") {
			let color = erpnext.stock.reorder.status_colors[data.status];
			if (color) {
				style["color"] = theme_color(color);
			}

			value = data.status ? __(data.status) : value;
		}

		// Group rows have no single plan
		if (data && data.name && data.status && ["movement_class", "picks_12m", "qty_12m", "status", "suggested_qty"].includes(column.fieldname)) {
			options.link_href = `/app/item-reorder-plan/${encodeURIComponent(data.name)}`;
			options.link_target = "_blank";
		}

		let stock_link = data?.name && frappe.query_reports["Item Reorder Status"].get_stock_link(column.fieldname, data);
		if (stock_link) {
			options.link_href = stock_link;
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

		if (data && ["total_ordered_qty", "indented_qty", "in_transit_qty", "total_reserved_qty", "projected_qty", "available_qty",
			"suggested_qty"].includes(column.fieldname)) {
			if (!flt(value)) {
				style["color"] = "var(--gray-500)";
			} else if (["projected_qty", "available_qty"].includes(column.fieldname) && flt(value) < 0) {
				style["color"] = "var(--red-600)";
			} else if (["total_ordered_qty", "indented_qty", "in_transit_qty"].includes(column.fieldname) && flt(value) > 0) {
				style["color"] = erpnext.stock.reorder.theme_color("blue");
			} else if (column.fieldname == "indented_qty" && flt(value) < 0) {
				style["color"] = "var(--yellow-700)";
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

	get_stock_link(fieldname, data) {
		let item_code = data.item_code;
		let company = data.company;
		let links = {
			actual_qty: ["query-report/Stock Balance", {company, item_code}],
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

		// A total opens the report of its only part, else Stock Projected Qty, which shows each part
		let parts = {
			total_ordered_qty: ["ordered_qty", "planned_qty"],
			total_reserved_qty: ["reserved_qty", "packed_qty_for_customers", "reserved_qty_for_production",
				"reserved_qty_for_sub_contract"],
		}[fieldname];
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
