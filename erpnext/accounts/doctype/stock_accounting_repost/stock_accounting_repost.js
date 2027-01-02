// Copyright (c) 2026, ParaLogic and contributors
// For license information, please see license.txt

frappe.ui.form.on("Stock Accounting Repost", {
	refresh: function(frm) {
		let is_failed = frm.doc.status == "Failed";
		let is_overdue = moment(frappe.datetime.system_datetime()).diff(moment(frm.doc.creation), "hours") >= 1;

		if (is_failed || is_overdue) {
			frm.add_custom_button(__("Retry"), () => frm.events.retry(frm));
		}
		if (is_failed) {
			frm.add_custom_button(__("Dismiss"), () => frm.events.dismiss(frm));
		}
	},

	retry: function(frm) {
		frappe.call({
			method: "erpnext.accounts.doctype.stock_accounting_repost.stock_accounting_repost.retry_for_form",
			args: {names: [frm.doc.name]},
			freeze: true,
			// the record is deleted once it's updated
			callback: () => frappe.set_route("List", "Stock Accounting Repost"),
		});
	},

	dismiss: function(frm) {
		let fields = [
			{
				fieldtype: "Small Text",
				fieldname: "reason",
				label: __("Reason"),
				description: __("The voucher's accounting entries will keep the old cost. If you posted the difference yourself, a later change to this voucher's cost can post it again."),
				reqd: 1,
			},
		];

		let on_submit = function(values) {
			frm.events.submit_dismissal(frm, values.reason);
		};

		frappe.prompt(fields, on_submit, __("Dismiss Failed Update"), __("Dismiss"));
	},

	submit_dismissal: function(frm, reason) {
		frappe.call({
			method: "erpnext.accounts.doctype.stock_accounting_repost.stock_accounting_repost.dismiss_for_form",
			args: {
				name: frm.doc.name,
				reason: reason,
			},
			freeze: true,
			callback: function() {
				frappe.set_route("List", "Stock Accounting Repost");
			},
		});
	},
});
