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
		report.page.add_inner_button(__("Post Journal Entry"), () => this.post_journal_entry(report));
	},

	get_datatable_options(options) {
		return Object.assign(options, {checkboxColumn: true});
	},

	after_datatable_render(datatable) {
		// ticks stay on row numbers, which now have other vouchers
		datatable.rowmanager.checkAll(false);
	},

	async repost(report) {
		let vouchers = await this.get_vouchers_to_correct(report);
		if (!vouchers) return;

		frappe.confirm(
			this.get_selection_message(vouchers) + "<br><br>" + this.get_corrected_twice_message()
				+ "<br><br>" + __("Repost their accounting entries?"),
			() => this.correct_vouchers(report, "repost_for_report", {vouchers: vouchers.all}),
		);
	},

	async post_journal_entry(report) {
		let vouchers = await this.get_vouchers_to_correct(report);
		if (!vouchers) return;

		await frappe.model.with_doctype("Journal Entry");
		let dimension_fields = this.get_mandatory_dimension_fields(report);

		let dialog = new frappe.ui.Dialog({
			title: __("Post Journal Entry"),
			fields: [
				{
					fieldtype: "HTML",
					options: `<p>${this.get_selection_message(vouchers)}</p>
						<p>${__("Vouchers in an open period are reposted instead.")}</p>
						<p>${this.get_corrected_twice_message()}</p>`,
				},
				{
					label: __("Posting Date"),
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
			primary_action_label: __("Post"),
			primary_action: (values) => {
				dialog.hide();
				this.correct_vouchers(report, "post_journal_entry_for_report", {
					vouchers: vouchers.all,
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

	async get_vouchers_to_correct(report) {
		let checked_rows = report.datatable ? report.datatable.rowmanager.getCheckedRows() : [];
		let selected = checked_rows
			.map((i) => report.data[i])
			.filter((d) => d && d.voucher_no && d.voucher_type != "Journal Entry" && d.difference_value);
		if (!selected.length) {
			frappe.msgprint(__("Please select vouchers that have a difference. Journal Entries can't be corrected here"));
			return;
		}

		// a voucher has a row for each account
		selected = Object.values(Object.fromEntries(
			selected.map((d) => [`${d.voucher_type}: ${d.voucher_no}`, [d.voucher_type, d.voucher_no]]),
		));
		let r = await frappe.call({
			method: this.get_method("get_linked_vouchers_for_report"),
			args: {vouchers: selected},
		});

		let with_difference = new Set(
			report.data.filter((d) => d.difference_value).map((d) => `${d.voucher_type}: ${d.voucher_no}`),
		);
		let linked = (r.message || []).filter((d) => with_difference.has(`${d[0]}: ${d[1]}`));
		return {selected: selected, linked: linked, all: [...selected, ...linked]};
	},

	get_corrected_twice_message() {
		return __("Check first that no other Journal Entry already corrected them, or they'll be corrected twice.");
	},

	get_selection_message(vouchers) {
		let message = __("{0} selected voucher(s).", [vouchers.selected.length]);
		if (vouchers.linked.length) {
			message += " " + __("{0} linked deliveries or invoices with a difference are included, to correct them together.", [
				vouchers.linked.length,
			]);
		}
		return message;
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
