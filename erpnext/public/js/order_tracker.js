frappe.provide("erpnext.order_tracker");

// A tracker report's script is built from options: its report name, its later stages' dates, its stages and their
// colours, the Material Request type it starts from (if any), and its own filters, shown after the Material Request
// filter and the ones other apps add
erpnext.order_tracker = {
	// Filters for other apps' stages, by report name, added from their bundles with add_filters (labels translated
	// when the report loads)
	extra_filters: {},

	add_filters: function(report_name, filters) {
		let extra_filters = erpnext.order_tracker.extra_filters;
		extra_filters[report_name] = [...(extra_filters[report_name] || []), ...filters];
	},

	get_report: function(options) {
		return {
			filters: erpnext.order_tracker.get_filters(options),
			formatter: function(value, row, column, data, default_formatter) {
				return erpnext.order_tracker.format_value(value, row, column, data, default_formatter, options.stages);
			},
			initial_depth: 0,
		};
	},

	format_value: function(value, row, column, data, default_formatter, stages) {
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
			let stage = stages.find((d) => d.value == value);
			if (stage && stage.color) {
				style["color"] = stage.color;
			}
		}

		if (column.fieldname == "delay_days" && flt(value) > 0) {
			style["color"] = "var(--red-600)";
		}

		return default_formatter(value, row, column, data, {css: style});
	},

	get_filters: function(options) {
		return [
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
					...options.date_options,
				],
				default: "activity",
				reqd: 1,
			},
			{
				fieldname: "from_date",
				label: __("From Date"),
				fieldtype: "Date",
				default: frappe.datetime.add_months(frappe.datetime.get_today(), -1),
				bold: 1,
			},
			{
				fieldname: "to_date",
				label: __("To Date"),
				fieldtype: "Date",
				default: frappe.datetime.get_today(),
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
				fieldname: "stage",
				label: __("Stage"),
				fieldtype: "Select",
				options: [
					"",
					{value: "Pending", label: __("Pending")},
					...options.stages.map((d) => ({value: d.value, label: d.label})),
					{value: "Closed", label: __("Closed")},
				],
			},
			...(options.material_request_type ? [{
				fieldname: "material_request",
				label: __("Material Request"),
				fieldtype: "Link",
				options: "Material Request",
				get_query: function() {
					return {
						filters: {
							"company": frappe.query_report.get_filter_value("company"),
							"material_request_type": options.material_request_type,
							"docstatus": 1,
						},
					};
				},
			}] : []),
			...(erpnext.order_tracker.extra_filters[options.report_name] || []).map((d) => ({...d, label: __(d.label)})),
			...(options.filters || []),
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
		];
	},
};
