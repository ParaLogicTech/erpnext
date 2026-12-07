// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["Supplier Lead Time"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			bold: 1,
			reqd: 1,
			default: frappe.defaults.get_user_default("Company"),
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: frappe.datetime.add_months(frappe.datetime.get_today(), -12),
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
			fieldname: "supplier",
			label: __("Supplier"),
			fieldtype: "Link",
			options: "Supplier",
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
			fieldname: "branch",
			label: __("Branch"),
			fieldtype: "Link",
			options: "Branch",
		},
		{
			fieldname: "warehouse",
			label: __("Receiving Warehouse"),
			fieldtype: "Link",
			options: "Warehouse",
			get_query() {
				let company = frappe.query_report.get_filter_value("company");
				return {filters: company ? {company: company} : {}};
			},
		},
		{
			fieldname: "orders",
			label: __("Orders"),
			fieldtype: "Select",
			options: [
				"",
				{value: "For Stock", label: __("For Stock")},
				// The DocType names are translated on their own, the same as everywhere else
				{value: "For Sales Order or Project", label: __("For {0} or {1}", [__("Sales Order"), __("Project")])},
			],
		},
		{
			fieldname: "min_orders",
			label: __("Min Orders"),
			fieldtype: "Int",
			default: 3,
		},
		{
			fieldname: "group_by_1",
			label: __("Group By Level 1"),
			fieldtype: "Select",
			options: ["Group by Supplier", "Group by Item"],
			default: "Group by Supplier",
		},
		{
			fieldname: "group_by_2",
			label: __("Group By Level 2"),
			fieldtype: "Select",
			options: ["", "Group by Supplier", "Group by Item"],
			default: "",
		},
	],

	onload(report) {
		if (!frappe.model.can_write("Supplier") && !frappe.model.can_write("Item")) {
			return;
		}

		report.page.add_inner_button(__("Set Lead Times"), () => {
			frappe.query_reports["Supplier Lead Time"].show_set_lead_times_dialog(report);
		});
	},

	show_set_lead_times_dialog(report) {
		let filters = report.get_filter_values();
		let group_by = filters.group_by_1 == "Group by Item" ? "Item" : "Supplier";

		// Only the first level: suppliers, or items when grouped by item first
		let rows = (report.data || [])
			.map((d) => (d._isGroup ? d.totals : d))
			.filter((d) => d && d.reference && cint(d.suggested_days) != cint(d.current_days));

		if (!rows.length) {
			frappe.msgprint(__("Every {0} in the report already has its suggested lead time.", [__(group_by)]));
			return;
		}

		let notes = [__("Lead times from {0} to {1}.", [
			frappe.datetime.str_to_user(filters.from_date), frappe.datetime.str_to_user(filters.to_date),
		])];
		if (filters.orders != "For Stock") {
			notes.push(`<span class="text-warning">${__("Orders is not set to For Stock: job orders, which often arrive faster, are included. Reorder planning should use stock orders.")}</span>`);
		}
		if (group_by == "Item") {
			notes.push(__("An Item's lead time overrides its supplier's for that item: use it for real exceptions."));
		}
		notes.push(__("Rows with fewer than 5 orders are left unticked."));

		let dialog = new frappe.ui.Dialog({
			title: __("Set {0} Lead Times", [__(group_by)]),
			size: "extra-large",
			fields: [
				{fieldtype: "HTML", fieldname: "notes", options: `<p class="text-muted small">${notes.join("<br>")}</p>`},
				{
					fieldtype: "Table",
					fieldname: "lead_times",
					cannot_add_rows: true,
					cannot_delete_rows: true,
					in_place_edit: true,
					data: rows.map((d) => ({
						// The grid's own row tick boxes select what to apply
						__checked: cint(d.orders) >= 5 ? 1 : 0,
						reference: d.reference,
						title: d.reference_name,
						orders: d.orders,
						current_days: cint(d.current_days),
						lead_time_days: cint(d.suggested_days),
					})),
					fields: [
						{fieldtype: "Data", fieldname: "reference", label: __(group_by), read_only: 1, in_list_view: 1, columns: 1},
						{fieldtype: "Data", fieldname: "title", label: __("{0} Name", [__(group_by)]), read_only: 1, in_list_view: 1, columns: 5},
						{fieldtype: "Int", fieldname: "orders", label: __("Orders"), read_only: 1, in_list_view: 1, columns: 1},
						{fieldtype: "Int", fieldname: "current_days", label: __("Current"), read_only: 1, in_list_view: 1, columns: 1},
						{fieldtype: "Int", fieldname: "lead_time_days", label: __("New Lead Time"), in_list_view: 1, columns: 2},
					],
				},
			],
			primary_action_label: __("Apply"),
			primary_action() {
				let lead_times = dialog.fields_dict.lead_times.grid.get_selected_children()
					.map((d) => ({name: d.reference, lead_time_days: cint(d.lead_time_days)}));
				if (!lead_times.length) {
					frappe.msgprint(__("Tick the rows to apply."));
					return;
				}

				frappe.call({
					method: "erpnext.buying.report.supplier_lead_time.supplier_lead_time.set_lead_times",
					args: {doctype: group_by, lead_times: lead_times},
					freeze: true,
					callback(r) {
						dialog.hide();
						frappe.show_alert({message: __("{0} lead times updated", [cint(r.message)]), indicator: "green"});
						report.refresh();
					},
				});
			},
		});

		dialog.show();
	},

	formatter(value, row, column, data, default_formatter) {
		let options = {css: {}};

		// Set lead time far from what the receipts show
		if (data && column.fieldname == "current_days" && cint(data.suggested_days)) {
			if (!cint(value)) {
				options.css["color"] = "var(--gray-500)";
			} else if (Math.abs(cint(value) - cint(data.suggested_days)) > Math.max(2, cint(data.suggested_days) / 2)) {
				options.css["color"] = "var(--orange-600)";
			}
		}

		if (data && column.fieldname == "suggested_days") {
			options.css["font-weight"] = "bold";
		}

		return default_formatter(value, row, column, data, options);
	},

	initial_depth: 0,
};
