frappe.query_reports["Summarized Cash Flow"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{
			fieldname: "report_date",
			label: __("Report Date"),
			fieldtype: "Date",
			default: frappe.datetime.month_end(),
			reqd: 1,
		},
		{
			fieldname: "account_group",
			label: __("Account Group"),
			fieldtype: "Link",
			options: "Account Group",
			get_query: () => ({
				filters: {
					company: frappe.query_report.get_filter_value("company"),
					report_type: "Cash Flow",
				},
			}),
		},
		{
			fieldname: "cost_center",
			label: __("Cost Center"),
			fieldtype: "Link",
			options: "Cost Center",
			get_query: () => {
				return {filters: {company: frappe.query_report.get_filter_value("company")}};
			},
		},
		{
			fieldname: "tree_view",
			label: __("Tree View"),
			fieldtype: "Check",
		},
		{
			fieldname: "include_period_closing_entry",
			label: __("Include Period Closing Entry"),
			fieldtype: "Check",
			default: 1,
		},
	],

	formatter: function(value, row, column, data, default_formatter) {
		return erpnext.financial_statements.summarized_statement_formatter(value, row, column, data, default_formatter);
	},

	initial_depth: 0,
};

erpnext.utils.add_dimensions("Summarized Cash Flow", 4);
