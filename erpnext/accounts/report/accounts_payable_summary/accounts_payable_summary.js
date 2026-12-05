// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.query_reports["Accounts Payable Summary"] = {
	"filters": [
		{
			"fieldname": "company",
			"label": __("Company"),
			"fieldtype": "Link",
			"options": "Company",
			"default": frappe.defaults.get_user_default("Company"),
		},
		{
			"fieldname": "ageing_based_on",
			"label": __("Ageing Based On"),
			"fieldtype": "Select",
			"options": "Posting Date\nDue Date\nSupplier Invoice Date",
			"default": "Posting Date",
		},
		{
			"fieldname": "report_date",
			"label": __("Date"),
			"fieldtype": "Date",
			"default": frappe.datetime.get_today(),
		},
		{
			"fieldname": "ageing_range",
			"label": __("Ageing Range"),
			"fieldtype": "Data",
			"default": "30, 60, 90, 120",
			"reqd": 0,
		},
		{
			"fieldname": "supplier",
			"label": __("Supplier"),
			"fieldtype": "Link",
			"options": "Supplier",
		},
		{
			"fieldname": "supplier_group",
			"label": __("Supplier Group"),
			"fieldtype": "Link",
			"options": "Supplier Group",
		},
		{
			"fieldname": "account",
			"label": __("Payable Account"),
			"fieldtype": "Link",
			"options": "Account",
			"get_query": function() {
				var company = frappe.query_report.get_filter_value("company");
				return {
					"doctype": "Account",
					"filters": {
						"company": company,
						"account_type": "Payable",
						"is_group": 0,
					},
				};
			},
		},
		{
			"fieldname": "payment_terms_template",
			"label": __("Payment Terms Template"),
			"fieldtype": "Link",
			"options": "Payment Terms Template",
		},
		{
			"fieldname": "cost_center",
			"label": __("Cost Center"),
			"fieldtype": "Link",
			"options": "Cost Center",
			// Receivable and payable entries only have a cost center with this setting
			"depends_on": "eval:frappe.boot.sysdefaults.allow_cost_center_in_entry_of_bs_account",
			get_query: () => {
				return {filters: {company: frappe.query_report.get_filter_value("company")}};
			},
		},
		{
			"fieldname": "branch",
			"label": __("Branch"),
			"fieldtype": "Link",
			"options": "Branch",
		},
		{
			fieldname: "project",
			label: __("Project"),
			fieldtype: "Link",
			options: "Project",
		},
		{
			"fieldname": "has_item",
			"label": __("Has Item"),
			"fieldtype": "Link",
			"options": "Item",
			"get_query": function() {
				return {
					query: "erpnext.controllers.queries.item_query",
					filters: {"include_disabled": 1},
				};
			},
		},
		{
			"fieldname": "based_on_payment_terms",
			"label": __("Based On Payment Terms"),
			"fieldtype": "Check",
		},
	],

	onload: function(report) {
		report.page.add_inner_button(__("Accounts Payable"), function() {
			var filters = report.get_values();
			frappe.set_route("query-report", "Accounts Payable", {company: filters.company});
		});
	},

	formatter: function(value, row, column, data, default_formatter) {
		let style = {};

		if (["outstanding_amount"].includes(column.fieldname)) {
			style["font-weight"] = "bold";
		}

		if (flt(value) && column.fieldname == "invoiced_amount") {
			style["color"] = "var(--blue-700)";
		}

		if (flt(value) && column.fieldname == "paid_amount") {
			style["color"] = "var(--green-800)";
		}

		if (flt(value) && column.fieldname == "return_amount") {
			style["color"] = "var(--orange-500)";
		}

		if (flt(value) && column.fieldname == "advance_amount") {
			style["color"] = "var(--purple-600)";
		}

		return default_formatter(value, row, column, data, {css: style});
	},
};

//erpnext.utils.add_dimensions('Accounts Payable Summary', 9);
