// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Customer", {
	setup: function(frm) {
		frm.custom_make_buttons = {
			"Lead": "Lead",
		};

		frm.make_methods = {
			"Quotation": () => frappe.model.open_mapped_doc({
				method: "erpnext.selling.doctype.customer.customer.make_quotation",
				frm: frm,
			}),
			"Opportunity": () => frappe.model.open_mapped_doc({
				method: "erpnext.selling.doctype.customer.customer.make_opportunity",
				frm: frm,
			}),
			"Pricing Rule": () => erpnext.utils.make_pricing_rule(frm.doc.doctype, frm.doc.name),
		};

		frm.events.setup_queries(frm);

		if (frm.doc.__islocal) {
			frm.set_value("represents_company", null);
		}
	},

	refresh: function(frm) {
		if (frappe.defaults.get_default("cust_master_name") != "Naming Series") {
			frm.toggle_display("naming_series", false);
		} else {
			erpnext.toggle_naming_series(frm);
		}

		frappe.dynamic_link = {doc: frm.doc, fieldname: "name", doctype: "Customer"};
		frm.toggle_display(["address_html", "contact_html"], !frm.doc.__islocal);

		if (!frm.doc.__islocal) {
			frappe.contacts.render_address_and_contact(frm);

			// custom buttons
			if (erpnext.utils.has_report_permission("General Ledger")) {
				frm.add_custom_button(__("General Ledger"), function() {
					frappe.set_route("query-report", "General Ledger", {
						party_type: "Customer",
						party: frm.doc.name,
						from_date: frappe.defaults.get_user_default("year_start_date"),
						to_date: frappe.defaults.get_user_default("year_end_date"),
					});
				}, __("Report"));
			}

			if (erpnext.utils.has_report_permission("Accounts Receivable")) {
				frm.add_custom_button(__("Accounts Receivable"), function() {
					frappe.set_route("query-report", "Accounts Receivable", {customer: frm.doc.name});
				}, __("Report"));
			}

			if (erpnext.utils.has_report_permission("Customer Ledger Summary")) {
				frm.add_custom_button(__("Customer Ledger Summary"), function() {
					frappe.set_route("query-report", "Customer Ledger Summary", {
						party: frm.doc.name,
						from_date: frappe.defaults.get_user_default("year_start_date"),
						to_date: frappe.defaults.get_user_default("year_end_date"),
					});
				}, __("Report"));
			}

			if (erpnext.utils.has_report_permission("Sales Details")) {
				frm.add_custom_button(__("Sales Details"), function() {
					frappe.set_route("query-report", "Sales Details", {
						customer: frm.doc.name,
						from_date: frappe.defaults.get_user_default("year_start_date"),
						to_date: frappe.defaults.get_user_default("year_end_date"),
					});
				}, __("Report"));
			}

			for (let report_name of ["Sales Tracker", "Production Tracker"]) {
				if (!erpnext.utils.has_report_permission(report_name)) {
					continue;
				}

				frm.add_custom_button(__(report_name), function() {
					frappe.set_route("query-report", report_name, {customer: frm.doc.name});
				}, __("Report"));
			}

			// indicator
			erpnext.utils.set_party_dashboard_indicators(frm);

		} else {
			frappe.contacts.clear_address_and_contact(frm);
		}

		crm.utils.set_do_not_contact_headline(frm, frm.doc.do_not_contact);
	},

	do_not_contact: function(frm) {
		crm.utils.set_do_not_contact_headline(frm, frm.doc.do_not_contact);
	},

	validate: function(frm) {
		if (frm.doc.lead_name) {
			frappe.model.clear_doc("Lead", frm.doc.lead_name);
		}

		frappe.regional.format_tax_id(frm, "tax_id");
		frappe.regional.format_cnic(frm, "tax_cnic");
		frappe.regional.format_strn(frm, "tax_strn");

		frappe.regional.format_mobile_no(frm, "mobile_no");
		frappe.regional.format_mobile_no(frm, "mobile_no_2");
	},

	setup_queries: function(frm) {
		frm.add_fetch("default_sales_partner", "commission_rate", "default_commission_rate");

		frm.set_query("customer_group", {"disable_selection": 0});

		frm.set_query("default_price_list", {"selling": 1});

		frm.set_query("account", "accounts", function(doc, cdt, cdn) {
			var d  = locals[cdt][cdn];
			var filters = {
				"account_type": "Receivable",
				"company": d.company,
				"is_group": 0,
			};

			if (doc.party_account_currency) {
				$.extend(filters, {"account_currency": doc.party_account_currency});
			}
			return {
				filters: filters,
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

		frm.set_query("account", "goodwill_accounts", function(doc, cdt, cdn) {
			var d  = locals[cdt][cdn];
			var filters = {
				"report_type": "Profit and Loss",
				"company": d.company,
				"is_group": 0,
			};

			return {
				filters: filters,
			};
		});

		frm.set_query("cost_center", "goodwill_accounts", function(doc, cdt, cdn) {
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
	},

	customer_primary_address: function(frm) {
		if (frm.doc.customer_primary_address) {
			frappe.call({
				method: "erpnext.selling.doctype.customer.customer.get_primary_address_details",
				args: {
					"address_name": frm.doc.customer_primary_address,
				},
				callback: function(r) {
					if (r.message) {
						frm.set_value(r.message);
					}
				},
			});
		}
	},

	customer_primary_contact: function(frm) {
		if (frm.doc.customer_primary_contact) {
			frappe.call({
				method: "erpnext.selling.doctype.customer.customer.get_primary_contact_details",
				args: {
					"contact_name": frm.doc.customer_primary_contact,
				},
				callback: function(r) {
					if (r.message) {
						frm.set_value(r.message);
					}
				},
			});
		}
	},

	loyalty_program: function(frm) {
		if (frm.doc.loyalty_program) {
			frm.set_value("loyalty_program_tier", null);
		}
	},

	tax_id: function(frm) {
		frappe.regional.format_tax_id(frm, "tax_id");
		frappe.regional.validate_duplicate_tax_id(frm.doc, "tax_id");
	},
	tax_cnic: function(frm) {
		frappe.regional.format_cnic(frm, "tax_cnic");
		frappe.regional.validate_duplicate_tax_id(frm.doc, "tax_cnic");
	},
	tax_strn: function(frm) {
		frappe.regional.format_strn(frm, "tax_strn");
		frappe.regional.validate_duplicate_tax_id(frm.doc, "tax_strn");
	},

	mobile_no: function(frm) {
		frappe.regional.format_mobile_no(frm, "mobile_no");
		frappe.regional.validate_duplicate_mobile_no(frm.doc, "mobile_no");
	},
	mobile_no_2: function(frm) {
		frappe.regional.format_mobile_no(frm, "mobile_no_2");
	},

	email_id: function(frm) {
		frm.doc.email_id = strip(frm.doc.email_id);
		frm.refresh_field("email_id");
		frappe.regional.validate_duplicate_email(frm.doc, "email_id");
	},

	customer_group: function(frm) {
		erpnext.utils.set_customer_overrides(frm);
	},
});
