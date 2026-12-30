// Copyright (c) 2016, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["Batch Item Expiry Status"] = {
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
			fieldname: "date",
			label: __("As on Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: ["", "Expired", "Near Expiry", "Not Expired"]
				.map((status) => (status ? {value: status, label: __(status)} : "")),
		},
		{
			fieldname: "item_code",
			label: __("Item"),
			fieldtype: "Link",
			options: "Item",
			get_query() {
				return {
					query: "erpnext.controllers.queries.item_query",
					filters: {has_batch_no: 1},
				};
			},
		},
		{
			fieldname: "warehouse",
			label: __("Warehouse"),
			fieldtype: "Link",
			options: "Warehouse",
			get_query() {
				let company = frappe.query_report.get_filter_value("company");
				return {filters: company ? {company: company} : {}};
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
			fieldname: "near_expiry_days",
			label: __("Default Near Expiry Days"),
			fieldtype: "Int",
			default: 90,
		},
		{
			fieldname: "group_by_1",
			label: __("Group By Level 1"),
			fieldtype: "Select",
			options: ["", "Group by Status", "Group by Item", "Group by Item Group", "Group by Brand", "Group by Warehouse"],
			default: "Group by Status",
		},
		{
			fieldname: "group_by_2",
			label: __("Group By Level 2"),
			fieldtype: "Select",
			options: ["", "Group by Status", "Group by Item", "Group by Item Group", "Group by Brand", "Group by Warehouse"],
			default: "",
		},
		{
			fieldname: "totals_only",
			label: __("Group Totals Only"),
			fieldtype: "Check",
		},
		{
			fieldname: "show_without_expiry_date",
			label: __("Show Batches Without Expiry Date"),
			fieldtype: "Check",
		},
	],

	onload(report) {
		if (frappe.model.can_create("Stock Entry")) {
			report.page.add_inner_button(__("Write Off Expired Stock"), () => {
				frappe.query_reports["Batch Item Expiry Status"].write_off_expired_stock(report);
			});
		}
	},

	write_off_expired_stock(report) {
		return frappe.call({
			method: "erpnext.stock.doctype.stock_entry.stock_entry.make_expired_stock_write_off",
			args: {
				filters: report.get_filter_values(),
			},
			freeze: 1,
			callback: (r) => {
				if (r.message) {
					let doc = frappe.model.sync(r.message)[0];
					frappe.set_route("Form", doc.doctype, doc.name);
				}
			},
		});
	},

	formatter(value, row, column, data, default_formatter) {
		let options = {css: {}};
		let status_colors = {
			"Expired": "var(--red-600)",
			"Near Expiry": "var(--orange-600)",
			"Not Expired": "var(--green-800)",
		};

		let is_status_group = column.fieldname == "reference" && !data?.reference_type;
		let is_status_column = ["status", "expiry_date", "days_to_expiry"].includes(column.fieldname);
		if (data?.status && (is_status_group || is_status_column)) {
			options.css["color"] = status_colors[data.status] || "var(--gray-600)";
		}
		if (data?.status && column.fieldname == "status") {
			value = __(data.status);
		}

		return default_formatter(value, row, column, data, options);
	},

	initial_depth: 1,
};
