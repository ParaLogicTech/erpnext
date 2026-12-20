// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Supplier", {
	setup: function(frm) {
		frm.make_methods = {
			"Pricing Rule": () => erpnext.utils.make_pricing_rule(frm.doc.doctype, frm.doc.name),
			"Bank Account": () => erpnext.utils.make_bank_account(frm.doc.doctype, frm.doc.name),
		};

		frm.set_query("default_price_list", {"buying": 1});
		if (frm.doc.__islocal == 1) {
			frm.set_value("represents_company", "");
		}
		frm.set_query("account", "accounts", function(doc, cdt, cdn) {
			var d = locals[cdt][cdn];
			return {
				filters: {
					"account_type": "Payable",
					"company": d.company,
					"is_group": 0,
				},
			};
		});
		frm.set_query("cost_center", "accounts", function(doc, cdt, cdn) {
			var d  = locals[cdt][cdn];
			var filters = {
				"company": d.company,
				"is_group": 0,
			};
			return {
				filters: filters,
			};
		});
		frm.set_query("default_bank_account", function() {
			return {
				filters: {
					"is_company_account": 1,
				},
			};
		});

		frm.set_query("expense_account", function() {
			return {
				filters: [
					["Account", "is_group", "=", 0],
					["Account", "account_type", "in", ["Expense Account", "Cost of Goods Sold"]],
				],
			};
		});
	},
	refresh: function(frm) {
		frappe.dynamic_link = {doc: frm.doc, fieldname: "name", doctype: "Supplier"};

		if (frappe.defaults.get_default("supp_master_name") != "Naming Series") {
			frm.toggle_display("naming_series", false);
		} else {
			erpnext.toggle_naming_series(frm);
		}

		if (frm.doc.__islocal) {
			hide_field(["address_html", "contact_html"]);
			frappe.contacts.clear_address_and_contact(frm);
		}
		else {
			unhide_field(["address_html", "contact_html"]);
			frappe.contacts.render_address_and_contact(frm);

			// custom buttons
			if (erpnext.utils.has_report_permission("General Ledger")) {
				frm.add_custom_button(__("General Ledger"), function() {
					frappe.set_route("query-report", "General Ledger", {
						party_type: "Supplier",
						party: frm.doc.name,
						from_date: frappe.defaults.get_user_default("year_start_date"),
						to_date: frappe.defaults.get_user_default("year_end_date"),
					});
				}, __("Report"));
			}

			if (erpnext.utils.has_report_permission("Accounts Payable")) {
				frm.add_custom_button(__("Accounts Payable"), function() {
					frappe.set_route("query-report", "Accounts Payable", {supplier: frm.doc.name});
				}, __("Report"));
			}

			if (erpnext.utils.has_report_permission("Supplier Ledger Summary")) {
				frm.add_custom_button(__("Supplier Ledger Summary"), function() {
					frappe.set_route("query-report", "Supplier Ledger Summary", {
						party: frm.doc.name,
						from_date: frappe.defaults.get_user_default("year_start_date"),
						to_date: frappe.defaults.get_user_default("year_end_date"),
					});
				}, __("Report"));
			}

			if (erpnext.utils.has_report_permission("Purchase Details")) {
				frm.add_custom_button(__("Purchase Details"), function() {
					frappe.set_route("query-report", "Purchase Details", {
						supplier: frm.doc.name,
						from_date: frappe.defaults.get_user_default("year_start_date"),
						to_date: frappe.defaults.get_user_default("year_end_date"),
					});
				}, __("Report"));
			}

			if (erpnext.utils.has_report_permission("Purchase Tracker")) {
				frm.add_custom_button(__("Purchase Tracker"), function() {
					frappe.set_route("query-report", "Purchase Tracker", {supplier: frm.doc.name});
				}, __("Report"));
			}

			// indicators
			erpnext.utils.set_party_dashboard_indicators(frm);
		}
	},

	is_internal_supplier: function(frm) {
		if (frm.doc.is_internal_supplier == 1) {
			frm.toggle_reqd("represents_company", true);
		}
		else {
			frm.toggle_reqd("represents_company", false);
		}
	},

	tax_id: function(frm) {
		frappe.regional.format_tax_id(frm, "tax_id");
	},
	tax_cnic: function(frm) {
		frappe.regional.format_cnic(frm, "tax_cnic");
	},
	tax_strn: function(frm) {
		frappe.regional.format_strn(frm, "tax_strn");
	},
});
