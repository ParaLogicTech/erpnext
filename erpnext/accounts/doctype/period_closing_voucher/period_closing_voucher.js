// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Period Closing Voucher", {
	onload: function(frm) {
		if (!frm.doc.transaction_date) frm.doc.transaction_date = frappe.datetime.obj_to_str(new Date());
	},

	setup: function(frm) {
		frm.set_query("closing_account_head", function() {
			return {
				filters: [
					["Account", "company", "=", frm.doc.company],
					["Account", "is_group", "=", "0"],
					["Account", "freeze_account", "=", "No"],
					["Account", "root_type", "in", "Liability, Equity"],
				],
			};
		});
	},

	refresh: function(frm) {
		if (frm.doc.docstatus == 1) {
			if (erpnext.utils.has_report_permission("General Ledger")) {
				frm.add_custom_button(__("General Ledger"), function() {
					frappe.route_options = {
						"voucher_no": frm.doc.name,
						"from_date": frm.doc.posting_date,
						"to_date": frm.doc.posting_date,
						"company": frm.doc.company,
						"merge_similar_entries": 0,
					};
					frappe.set_route("query-report", "General Ledger");
				}, __("View"));
			}
		}
	},

});
