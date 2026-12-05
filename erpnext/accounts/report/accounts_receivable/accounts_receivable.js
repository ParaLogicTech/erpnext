// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

const ar_group_by_options = [
	"",
	{label: __("Group by ") + __("Customer"), value: "Group by Customer"},
	{label: __("Group by ") + __("Customer Group"), value: "Group by Customer Group"},
	{label: __("Group by ") + __("Territory"), value: "Group by Territory"},
	{label: __("Group by ") + __("Sales Person"), value: "Group by Sales Person"},
	{label: __("Group by ") + __("Account Manager"), value: "Group by Account Manager"},
	{label: __("Group by ") + __("Cost Center"), value: "Group by Cost Center"},
	{label: __("Group by ") + __("Branch"), value: "Group by Branch"},
	{label: __("Group by ") + __("Project"), value: "Group by Project"},
];

frappe.query_reports["Accounts Receivable"] = {
	"filters": [
		{
			"fieldname": "company",
			"label": __("Company"),
			"fieldtype": "Link",
			"options": "Company",
			"reqd": 1,
			"default": frappe.defaults.get_user_default("Company"),
		},
		{
			"fieldname": "ageing_based_on",
			"label": __("Ageing Based On"),
			"fieldtype": "Select",
			"options": "Posting Date\nDue Date",
			"default": "Posting Date",
		},
		{
			"fieldname": "report_date",
			"label": __("As on Date"),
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
			"fieldname": "customer",
			"label": __("Customer"),
			"fieldtype": "Link",
			"options": "Customer",
			on_change: () => {
				var customer = frappe.query_report.get_filter_value("customer");
				var company = frappe.query_report.get_filter_value("company");
				if (customer) {
					frappe.db.get_value("Customer", customer, ["tax_id", "customer_name", "payment_terms"], function(value) {
						frappe.query_report.set_filter_value("tax_id", value["tax_id"]);
						frappe.query_report.set_filter_value("customer_name", value["customer_name"]);
						frappe.query_report.set_filter_value("payment_terms", value["payment_terms"]);
					});

					frappe.db.get_value("Customer Credit Limit", {"parent": customer, "company": company},
						["credit_limit"], function(value) {
							if (value) {
								frappe.query_report.set_filter_value("credit_limit", value["credit_limit"]);
							}
						}, "Customer");
				} else {
					frappe.query_report.set_filter_value("tax_id", "");
					frappe.query_report.set_filter_value("customer_name", "");
					frappe.query_report.set_filter_value("credit_limit", "");
					frappe.query_report.set_filter_value("payment_terms", "");
				}
			},
			get_query: function() {
				return {
					query: "erpnext.controllers.queries.customer_query",
				};
			},
		},
		{
			"fieldname": "customer_group",
			"label": __("Customer Group"),
			"fieldtype": "Link",
			"options": "Customer Group",
		},
		{
			"fieldname": "account",
			"label": __("Receivable Account"),
			"fieldtype": "Link",
			"options": "Account",
			"get_query": function() {
				var company = frappe.query_report.get_filter_value("company");
				return {
					"doctype": "Account",
					"filters": {
						"company": company,
						"account_type": "Receivable",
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
			"fieldname": "territory",
			"label": __("Territory"),
			"fieldtype": "Link",
			"options": "Territory",
		},
		{
			"fieldname": "sales_person",
			"label": __("Sales Person"),
			"fieldtype": "Link",
			"options": "Sales Person",
		},
		{
			"fieldname": "account_manager",
			"label": __("Account Manager"),
			"fieldtype": "Link",
			"options": "Sales Person",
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
			"fieldname": "project",
			"label": __("Project"),
			"fieldtype": "Link",
			"options": "Project",
		},
		{
			"fieldname": "from_date",
			"label": __("Show Invoices of Date Above"),
			"fieldtype": "Date",
		},
		{
			"fieldname": "to_date",
			"label": __("Show Invoices of Date Below"),
			"fieldtype": "Date",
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
			"fieldname": "group_by",
			"label": __("Group By Level 1"),
			"fieldtype": "Select",
			"options": ar_group_by_options,
			"default": "",
		},
		{
			"fieldname": "group_by_2",
			"label": __("Group By Level 2"),
			"fieldtype": "Select",
			"options": ar_group_by_options,
			"default": "",
		},
		{
			"fieldname": "based_on_payment_terms",
			"label": __("Based On Payment Terms"),
			"fieldtype": "Check",
		},
		{
			"fieldname": "show_future_payments",
			"label": __("Show Future Payments"),
			"fieldtype": "Check",
			on_change: function() { return false; },
		},
		{
			"fieldname": "mark_overdue_in_print",
			"label": __("Mark Overdue in Print"),
			"fieldtype": "Check",
			on_change: function() { return false; },
		},
		{
			"fieldname": "show_sales_person_in_print",
			"label": __("Show Sales Person In Print"),
			"fieldtype": "Check",
			"default": 1,
			on_change: function() { return false; },
		},
		{
			"fieldname": "show_delivery_note_in_print",
			"label": __("Show Delivery Notes In Print"),
			"fieldtype": "Check",
			on_change: function() { return false; },
		},
		{
			"fieldname": "hide_remarks_in_print",
			"label": __("Hide Remarks in Print"),
			"fieldtype": "Check",
			on_change: function() { return false; },
		},
		{
			"fieldname": "tax_id",
			"label": __("Tax Id"),
			"fieldtype": "Data",
			"hidden": 1,
		},
		{
			"fieldname": "customer_name",
			"label": __("Customer Name"),
			"fieldtype": "Data",
			"hidden": 1,
		},
		{
			"fieldname": "payment_terms",
			"label": __("Payment Tems"),
			"fieldtype": "Data",
			"hidden": 1,
		},
		{
			"fieldname": "credit_limit",
			"label": __("Credit Limit"),
			"fieldtype": "Currency",
			"hidden": 1,
		},
	],

	onload: function(report) {
		report.page.add_inner_button(__("Accounts Receivable Summary"), function() {
			var filters = report.get_values();
			frappe.set_route("query-report", "Accounts Receivable Summary", {company: filters.company});
		});
		erpnext.utils.add_payment_reconciliation_button("Customer", report.page, () => report.get_values());
	},

	formatter: function(value, row, column, data, default_formatter) {
		let style = {};

		if (["outstanding_amount", "remaining_balance"].includes(column.fieldname)) {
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

		let report_date = frappe.query_report.get_filter_value("report_date") || frappe.datetime.get_today();
		report_date = frappe.datetime.str_to_obj(report_date);
		if (
			column.fieldname == "due_date"
			&& report_date
			&& data?.due_date
		) {
			let due_date = frappe.datetime.str_to_obj(data.due_date);
			if (report_date > due_date) {
				style["color"] = "var(--red-600)";
			}
		}

		return default_formatter(value, row, column, data, {css: style});
	},

	get_datatable_options(options) {
		return Object.assign(options, {
			hooks: {
				columnTotal: function(values, column, type) {
					if (in_list(["cumulative_outstanding"], column.column.fieldname)) {
						return "";
					} else {
						return frappe.utils.report_column_total(values, column, type);
					}
				},
			},
		});
	},

	initial_depth: 1,
};

//erpnext.utils.add_dimensions('Accounts Receivable', 9);
