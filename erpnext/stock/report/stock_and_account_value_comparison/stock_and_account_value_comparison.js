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

	formatter(value, row, column, data, default_formatter) {
		if (column.fieldname == "journal_entries" && value) {
			return value.split(", ").map((name) => frappe.utils.get_form_link("Journal Entry", name, true)).join(", ");
		}
		return default_formatter(value, row, column, data);
	},

	get_datatable_options(options) {
		return Object.assign(options, {checkboxColumn: true});
	},

	async repost(report) {
		let vouchers = await this.get_vouchers_to_correct(report);
		if (!vouchers) return;

		frappe.confirm(
			this.get_selection_message(vouchers) + "<br><br>" + __("Repost their accounting entries?"),
			() => this.correct_vouchers(report, "repost_for_report", {vouchers: vouchers.all}),
		);
	},

	async post_journal_entry(report) {
		let vouchers = await this.get_vouchers_to_correct(report);
		if (!vouchers) return;

		let dialog = new frappe.ui.Dialog({
			title: __("Post Journal Entry"),
			fields: [
				{
					fieldtype: "HTML",
					options: `<p>${this.get_selection_message(vouchers)}</p>
						<p>${__("Vouchers in an open period are reposted instead.")}</p>`,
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
			],
			primary_action_label: __("Post"),
			primary_action: (values) => {
				dialog.hide();
				this.correct_vouchers(report, "post_journal_entry_for_report", {vouchers: vouchers.all, ...values});
			},
		});
		dialog.show();
	},

	async get_vouchers_to_correct(report) {
		let selected = report.datatable.rowmanager.getCheckedRows()
			.map((i) => report.data[i])
			.filter((d) => d && d.voucher_no && flt(d.difference_value, 2));
		if (!selected.length) {
			frappe.msgprint(__("Please select vouchers that have a difference"));
			return;
		}

		selected = selected.map((d) => [d.voucher_type, d.voucher_no]);
		let r = await frappe.call({
			method: this.get_method("get_linked_vouchers_for_report"),
			args: {vouchers: selected},
		});

		let with_difference = new Set(
			report.data.filter((d) => flt(d.difference_value, 2)).map((d) => `${d.voucher_type}: ${d.voucher_no}`),
		);
		let linked = (r.message || []).filter((d) => with_difference.has(`${d[0]}: ${d[1]}`));
		return {selected: selected, linked: linked, all: [...selected, ...linked]};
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
