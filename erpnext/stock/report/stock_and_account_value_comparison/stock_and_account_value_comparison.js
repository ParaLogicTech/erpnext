// Copyright (c) 2016, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt
/* eslint-disable */

frappe.query_reports["Stock and Account Value Comparison"] = {
	"filters": [
		{
			"label": __("Company"),
			"fieldname": "company",
			"fieldtype": "Link",
			"options": "Company",
			"reqd": 1,
			"default": frappe.defaults.get_user_default("Company")
		},
		{
			"label": __("Account"),
			"fieldname": "account",
			"fieldtype": "Link",
			"options": "Account",
			get_query: function() {
				var company = frappe.query_report.get_filter_value('company');
				return {
					filters: {
						"account_type": "Stock",
						"company": company
					}
				}
			}
		},
		{
			"label": __("From Date"),
			"fieldname": "from_date",
			"fieldtype": "Date",
			"default": frappe.defaults.get_user_default("year_start_date"),
		},
		{
			"label": __("To Date"),
			"fieldname": "to_date",
			"fieldtype": "Date",
			"default": frappe.datetime.get_today(),
		},
		{
			"label": __("Compared With"),
			"fieldname": "compared_with",
			"fieldtype": "Select",
			"options": [
				"",
				{value: "Stock Account", label: __("Stock Account")},
				{value: "Unbilled Stock Account", label: __("Unbilled Stock Account")},
			],
		},
		{
			"label": __("Show Adjusted Vouchers"),
			"fieldname": "show_adjusted",
			"fieldtype": "Check",
		},
	],

	onload(report) {
		report.page.add_inner_button(__("Repost"), () => this.repost(report));
		report.page.add_inner_button(__("Repost and Adjust"), () => this.repost_and_adjust(report));
	},

	get_datatable_options(options) {
		return Object.assign(options, {checkboxColumn: true});
	},

	after_datatable_render(datatable) {
		// ticks stay on row numbers, which now have other vouchers
		datatable.rowmanager.checkAll(false);
	},

	repost(report) {
		let vouchers = this.get_selected_vouchers(report);
		if (!vouchers) return;

		frappe.confirm(
			this.get_selection_message(vouchers) + "<br><br>" + this.get_corrected_twice_message()
				+ "<br><br>" + __("Repost their accounting entries?"),
			() => this.correct_vouchers(report, "repost_for_report", {vouchers: vouchers}),
		);
	},

	async repost_and_adjust(report) {
		let vouchers = this.get_selected_vouchers(report);
		if (!vouchers) return;

		await frappe.model.with_doctype("Journal Entry");
		let dimension_fields = this.get_mandatory_dimension_fields(report);

		let dialog = new frappe.ui.Dialog({
			title: __("Repost and Adjust"),
			fields: [
				{
					fieldtype: "HTML",
					options: `<p>${this.get_selection_message(vouchers)}</p>
						<p>${__("Those in an open period are reposted. For those in a closed or frozen period, a Journal Entry posts the difference.")}</p>
						<p>${this.get_corrected_twice_message()}</p>`,
				},
				{
					label: __("Journal Entry Posting Date"),
					fieldname: "posting_date",
					fieldtype: "Date",
					default: frappe.datetime.get_today(),
					reqd: 1,
					description: __("The report only counts Journal Entries up to its To Date"),
				},
				{
					label: __("One Journal Entry for All Vouchers"),
					fieldname: "one_journal_entry",
					fieldtype: "Check",
					description: __("To cancel one of the vouchers later, the whole Journal Entry has to be cancelled first"),
				},
				...dimension_fields,
			],
			primary_action_label: __("Repost and Adjust"),
			primary_action: (values) => {
				dialog.hide();
				this.correct_vouchers(report, "post_journal_entry_for_report", {
					vouchers: vouchers,
					posting_date: values.posting_date,
					one_journal_entry: values.one_journal_entry,
					header_dimensions: Object.fromEntries(dimension_fields.map((d) => [d.fieldname, values[d.fieldname]])),
				});
			},
		});
		dialog.show();
	},

	get_mandatory_dimension_fields(report) {
		let company = report.get_filter_value("company");
		let fieldnames = ["branch", "cost_center", "project", ...erpnext.dimension_filters.map((d) => d.fieldname)];
		return [...new Set(fieldnames)]
			.map((fieldname) => frappe.meta.get_docfield("Journal Entry", fieldname))
			.filter((df) => df && df.reqd)
			.map((df) => ({
				label: __(df.label),
				fieldname: df.fieldname,
				fieldtype: "Link",
				options: df.options,
				mandatory_depends_on: "eval:doc.one_journal_entry",
				description: __("Of the Journal Entry itself. Its rows keep their voucher's own"),
				get_query: () => df.fieldname == "cost_center" ? {filters: {company: company, is_group: 0}} : {},
			}));
	},

	get_selected_vouchers(report) {
		let checked_rows = report.datatable ? report.datatable.rowmanager.getCheckedRows() : [];
		let selected = checked_rows
			.map((i) => report.data[i])
			.filter((d) => d && d.voucher_no && d.voucher_type != "Journal Entry" && d.difference_value);
		if (!selected.length) {
			frappe.msgprint(__("Please select vouchers that have a difference. Journal Entries can't be corrected here"));
			return;
		}

		// a voucher has a row for each account
		return Object.values(Object.fromEntries(
			selected.map((d) => [`${d.voucher_type}: ${d.voucher_no}`, [d.voucher_type, d.voucher_no]]),
		));
	},

	get_selection_message(vouchers) {
		return __("{0} selected voucher(s).", [vouchers.length]) + " "
			+ __("Deliveries and invoices linked to them aren't included: select those too if they have a difference.");
	},

	get_corrected_twice_message() {
		return __("Check first that no other Journal Entry already corrected them, or they'll be corrected twice.");
	},

	correct_vouchers(report, method, args) {
		frappe.call({
			method: this.get_method(method),
			args: args,
			freeze: true,
			callback: (r) => {
				if (!r.exc) report.refresh();
			},
		});
	},

	get_method(name) {
		return `erpnext.stock.report.stock_and_account_value_comparison.stock_and_account_value_comparison.${name}`;
	},
};
