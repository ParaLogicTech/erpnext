// Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Bank Account", {
	setup: function(frm) {
		frm.set_query("account", function() {
			return {
				filters: {
					"account_type": "Bank",
					"company": frm.doc.company,
					"is_group": 0,
				},
			};
		});
		frm.set_query("suspense_account", function() {
			return {
				filters: {
					"account_type": "Bank",
					"company": frm.doc.company,
					"is_group": 0,
				},
			};
		});
		frm.set_query("party_type", function() {
			return {
				query: "erpnext.setup.doctype.party_type.party_type.get_party_type",
			};
		});
	},
	refresh: function(frm) {
		frappe.dynamic_link = {doc: frm.doc, fieldname: "name", doctype: "Bank Account"};

		frm.toggle_display(["address_html", "contact_html"], !frm.doc.__islocal);

		if (frm.doc.__islocal) {
			frappe.contacts.clear_address_and_contact(frm);
		}
		else {
			frappe.contacts.render_address_and_contact(frm);
		}

		if (frm.doc.integration_id) {
			frm.add_custom_button(__("Unlink external integrations"), function() {
				frappe.confirm(__("This action will unlink this account from any external service integrating ERPNext with your bank accounts. It cannot be undone. Are you certain ?"), function() {
					frm.set_value("integration_id", "");
				});
			}, __("Manage"));
		}

		frm.events.add_report_buttons(frm);
	},

	add_report_buttons: function(frm) {
		if (frm.is_new()) {
			return;
		}
		if (!frm.doc.is_company_account) {
			return;
		}

		if (erpnext.utils.has_report_permission("Bank Reconciliation Statement")) {
			frm.add_custom_button(__("Bank Reconciliation Statement"), function() {
				frappe.set_route("query-report", "Bank Reconciliation Statement", {bank_account: frm.doc.name});
			}, __("Report"));
		}

		if (erpnext.utils.has_report_permission("General Ledger")) {
			frm.add_custom_button(__("General Ledger"), function() {
				frappe.set_route("query-report", "General Ledger", {
					company: frm.doc.company,
					account: frm.doc.account,
					from_date: frappe.defaults.get_user_default("year_start_date"),
					to_date: frappe.defaults.get_user_default("year_end_date"),
				});
			}, __("Report"));
		}
	},

	is_company_account: function(frm) {
		frm.set_df_property("account", "reqd", frm.doc.is_company_account);
	},
});
