// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["Item Default Supplier"] = {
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
			fieldname: "min_receipts",
			label: __("Min Receipts"),
			fieldtype: "Int",
			default: 3,
		},
		{
			fieldname: "threshold",
			label: __("Suggest Above (%)"),
			fieldtype: "Percent",
			default: 70,
		},
		{
			fieldname: "recent_months",
			label: __("Recent Months"),
			fieldtype: "Int",
			default: 3,
		},
		{
			fieldname: "group_by_1",
			label: __("Group By Level 1"),
			fieldtype: "Select",
			options: ["Group by Item", "Group by Brand", "Group by Item Group"],
			default: "Group by Item",
		},
		{
			fieldname: "group_by_2",
			label: __("Group By Level 2"),
			fieldtype: "Select",
			options: ["", ...["Group by Item", "Group by Brand", "Group by Item Group"]],
			default: "",
		},
	],

	onload(report) {
		if (!frappe.model.can_write("Item") && !frappe.model.can_create("Item Default Rule")) {
			return;
		}

		report.page.add_inner_button(__("Set Default Suppliers"), () => {
			frappe.query_reports["Item Default Supplier"].show_set_default_suppliers_dialog(report);
		});
	},

	show_set_default_suppliers_dialog(report) {
		let filters = report.get_filter_values();

		// With two levels the inner rows act; the outer ones only summarise
		let rows = [];
		for (let d of report.data || []) {
			if (d._isGroup) {
				rows.push(...(d.rows || []));
			} else {
				rows.push(d);
			}
		}
		rows = rows.filter((d) => d && d.action);

		if (!rows.length) {
			frappe.msgprint(__("Nothing to set: no row has an action."));
			return;
		}

		let notes = [__("Based on receipts from {0} to {1}.", [
			frappe.datetime.str_to_user(filters.from_date), frappe.datetime.str_to_user(filters.to_date),
		])];
		if (filters.orders != "For Stock") {
			notes.push(`<span class="text-warning">${__("Orders is not set to For Stock: suppliers of job orders are included.")}</span>`);
		}
		notes.push(__("Set on Item changes only that item. Create Rule and Update Rule set the supplier for every item of the brand or item group, in purchase transactions too."));

		let dialog = new frappe.ui.Dialog({
			title: __("Set Default Suppliers"),
			size: "extra-large",
			fields: [
				{fieldtype: "HTML", fieldname: "notes", options: `<p class="text-muted small">${notes.join("<br>")}</p>`},
				{
					fieldtype: "Table",
					fieldname: "suppliers",
					cannot_add_rows: true,
					cannot_delete_rows: true,
					in_place_edit: true,
					data: rows.map((d) => ({
						// The grid's own row tick boxes select what to apply
						__checked: 1,
						group: d.item_code || [d.brand, d.item_group].filter(Boolean).join(" / "),
						item_code: d.item_code,
						brand: d.brand,
						item_group: d.item_group,
						action: __(d.action),
						items: d.items || 1,
						share: d.share,
						supplier: d.suggested_supplier,
					})),
					fields: [
						{fieldtype: "Data", fieldname: "group", label: __("Item / Group"), read_only: 1, in_list_view: 1, columns: 3},
						{fieldtype: "Data", fieldname: "action", label: __("Action"), read_only: 1, in_list_view: 1, columns: 2},
						{fieldtype: "Int", fieldname: "items", label: __("Items"), read_only: 1, in_list_view: 1, columns: 1},
						{fieldtype: "Percent", fieldname: "share", label: __("Share"), read_only: 1, in_list_view: 1, columns: 1},
						{fieldtype: "Link", fieldname: "supplier", label: __("Supplier"), options: "Supplier", in_list_view: 1, columns: 3},
					],
				},
			],
			primary_action_label: __("Apply"),
			primary_action() {
				let selected = dialog.fields_dict.suppliers.grid.get_selected_children()
					.map((d) => ({item_code: d.item_code, brand: d.brand, item_group: d.item_group, supplier: d.supplier}));
				if (!selected.length) {
					frappe.msgprint(__("Tick the rows to apply."));
					return;
				}

				frappe.call({
					method: "erpnext.buying.report.item_default_supplier.item_default_supplier.set_default_suppliers",
					args: {company: filters.company, rows: selected},
					freeze: true,
					callback(r) {
						dialog.hide();
						let result = r.message || {};
						frappe.show_alert({
							message: __("Items updated: {0}, rules created: {1}, rules updated: {2}",
								[result.items, result.rules_created, result.rules_updated]),
							indicator: "green",
						});
						report.refresh();
					},
				});
			},
		});

		dialog.show();
	},

	formatter(value, row, column, data, default_formatter) {
		let options = {css: {}};

		// Supplier columns show the name in place of the code, still linking to the supplier
		if (data?.supplier_names && column.options == "Supplier" && value && data.supplier_names[value]) {
			frappe.utils.add_link_title("Supplier", value, data.supplier_names[value]);
		}

		if (data && column.fieldname == "status") {
			let colors = {
				"Matches": "var(--green-800)",
				"Suggest": "var(--blue-700)",
				"Changed": "var(--orange-600)",
				"Mixed": "var(--gray-500)",
			};
			if (colors[data.status]) {
				options.css["color"] = colors[data.status];
			}
			// The status is a fixed key in the data: show it translated
			value = data.status ? __(data.status) : value;
		}

		if (data && column.fieldname == "action" && data.action) {
			options.css["color"] = "var(--blue-700)";
			value = __(data.action);
		} else if (data && column.fieldname == "action" && data.action_note) {
			options.css["color"] = "var(--gray-500)";
			value = data.action_note;
		}

		if (data && column.fieldname == "suggested_supplier") {
			options.css["font-weight"] = "bold";
		}

		let html = default_formatter(value, row, column, data, options);

		if (data?.based_on_recent && column.fieldname == "share") {
			let title = __("Share of the last {0} receipts", [data.recent_receipts]);
			html = `<span class="text-muted small float-left" title="${title}">${__("recent")}</span>${html}`;
		}

		return html;
	},

	initial_depth: 0,
};
