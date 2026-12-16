// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.query_reports["Stock Projected Qty"] = {
	"filters": [
		{
			"fieldname": "company",
			"label": __("Company"),
			"fieldtype": "Link",
			"options": "Company",
			"default": frappe.defaults.get_user_default("Company"),
		},
		{
			"fieldname": "qty_field",
			"label": __("Stock Qty or Contents Qty"),
			"fieldtype": "Select",
			"options": "Stock Qty\nContents Qty",
			"default": "Stock Qty",
		},
		{
			"fieldname": "warehouse",
			"label": __("Warehouse"),
			"fieldtype": "Link",
			"options": "Warehouse",
		},
		{
			"fieldname": "item_code",
			"label": __("Item"),
			"fieldtype": "Link",
			"options": "Item",
			"get_query": function() {
				return {
					query: "erpnext.controllers.queries.item_query",
					filters: {"include_disabled": 1, "include_templates": 1},
				};
			},
		},
		{
			"fieldname": "item_group",
			"label": __("Item Group"),
			"fieldtype": "Link",
			"options": "Item Group",
		},
		{
			"fieldname": "brand",
			"label": __("Brand"),
			"fieldtype": "Link",
			"options": "Brand",
		},
		{
			"fieldname": "include_uom",
			"label": __("Include UOM"),
			"fieldtype": "Link",
			"options": "UOM",
		},
		{
			fieldname: "for_customer",
			label: __("Available for Customer"),
			fieldtype: "Link",
			options: "Customer",
		},
		{
			fieldname: "reference_doctype",
			label: __("Available for Document Type"),
			fieldtype: "Link",
			options: "DocType",
			get_query: () => {
				return {
					filters: {name: ["in", erpnext.utils.stock_availability_doctypes]},
				};
			},
		},
		{
			fieldname: "reference_name",
			label: __("Available for Document"),
			fieldtype: "Dynamic Link",
			options: "reference_doctype",
		},
		{
			fieldname: "customer_provided_items",
			label: __("Customer Provided Items"),
			fieldtype: "Select",
			options: [
				"",
				"Customer Provided Items Only",
				"Exclude Customer Provided Items",
			],
		},
		{
			fieldname: "customer",
			label: __("Provided by Customer"),
			fieldtype: "Link",
			options: "Customer",
		},
		{
			fieldname: "group_by_1",
			label: __("Group By Level 1"),
			fieldtype: "Select",
			options: ["", "Group by Item", "Group by Warehouse", "Group by Item Group", "Group by Brand"],
			default: "",
		},
		{
			fieldname: "group_by_2",
			label: __("Group By Level 2"),
			fieldtype: "Select",
			options: ["", "Group by Item", "Group by Warehouse", "Group by Item Group", "Group by Brand"],
			default: "",
		},
	],
	formatter: function(value, row, column, data, default_formatter) {
		let options = {
			css: {},
			link_target: "_blank",
		};

		if (["actual_qty", "projected_qty", "available_qty", "pickable_qty", "shortage_qty"].includes(column.fieldname)) {
			if (flt(value) < 0) {
				options.css["background-color"] = "pink";
				options.css["font-weight"] = "bold";
			}
		}

		if (["projected_qty", "total_ordered_qty", "ordered_qty", "planned_qty", "indented_qty", "in_transit_qty"].includes(column.fieldname)) {
			if (flt(value) > 0) {
				options.css["color"] = "var(--green-700)";
			} else if (flt(value) < 0 && column.fieldname !== "projected_qty") {
				options.css["color"] = "var(--red-500)";
			}
		}

		if (["total_reserved_qty", "reserved_qty", "packed_qty_for_customers", "reserved_qty_for_production", "reserved_qty_for_sub_contract", "packed_qty_for_open_orders"].includes(column.fieldname)) {
			if (flt(value) > 0) {
				options.css["color"] = "var(--red-500)";
			} else if (flt(value) < 0) {
				options.css["color"] = "var(--green-700)";
			}
		}

		if (data?.item_code) {
			options.link_href = frappe.query_reports["Stock Projected Qty"].get_link(column.fieldname, data);
		}

		return default_formatter(value, row, column, data, options);
	},
	get_link: function(fieldname, data) {
		let item_code = data.item_code;
		let warehouse = data.warehouse;
		let open_work_order = ["not in", ["Completed", "Stopped"]];
		let packages = {
			"Packing Slip Item.item_code": item_code,
			warehouse: warehouse,
			docstatus: 1,
			status: ["in", ["In Stock", "Rejected"]],
		};

		let links = {
			actual_qty: ["query-report/Stock Balance", {item_code: item_code, warehouse: warehouse}],
			reserved_qty: ["query-report/Sales Items To Be Delivered", {item_code: item_code, warehouse: warehouse}],
			ordered_qty: ["query-report/Purchase Items To Be Received", {item_code: item_code, warehouse: warehouse}],
			in_transit_qty: ["query-report/Transit Items To Be Received", {item_code: item_code, to_warehouse: warehouse}],
			planned_qty: ["work-order", {
				production_item: item_code,
				fg_warehouse: warehouse,
				docstatus: 1,
				status: open_work_order,
			}],
			reserved_qty_for_production: ["work-order", {
				"Work Order Item.item_code": item_code,
				docstatus: 1,
				status: open_work_order,
			}],
			indented_qty: ["material-request", {
				"Material Request Item.item_code": item_code,
				"Material Request Item.warehouse": warehouse,
				docstatus: 1,
				status: ["!=", "Stopped"],
				per_ordered: ["<", 100],
			}],
			reserved_qty_for_sub_contract: ["purchase-order", {
				"Purchase Order Item Supplied.rm_item_code": item_code,
				"Purchase Order Item Supplied.reserve_warehouse": warehouse,
				docstatus: 1,
				status: ["!=", "Closed"],
				receipt_status: "To Receive",
			}],
			packed_qty: ["packing-slip", packages],
			packed_qty_for_customers: ["packing-slip", packages],
			packed_qty_for_open_orders: ["packing-slip", packages],
		};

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
	"initial_depth": 0,
};

erpnext.utils.add_additional_sle_filters("Stock Projected Qty");
