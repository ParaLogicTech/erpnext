// Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Letter of Credit", {
	refresh: function(frm) {
		// custom buttons
		if (erpnext.utils.has_report_permission("General Ledger")) {
			frm.add_custom_button(__("General Ledger"), function() {
				frappe.set_route("query-report", "General Ledger", {
					party_type: "Letter of Credit",
					party: frm.doc.name,
					from_date: frappe.defaults.get_user_default("year_start_date"),
					to_date: frappe.defaults.get_user_default("year_end_date"),
				});
			}, __("Report"));
		}
	},
});
