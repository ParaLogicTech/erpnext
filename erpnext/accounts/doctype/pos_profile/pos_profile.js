// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

{% include "erpnext/public/js/controllers/accounts.js" %}

frappe.ui.form.on("POS Profile", "onload", function(frm) {
	erpnext.accounts.dimensions.setup_dimension_filters(frm);

	frm.set_query("selling_price_list", function() {
		return {filters: {selling: 1}};
	});

	frm.set_query("tc_name", function() {
		return {filters: {selling: 1}};
	});

	erpnext.queries.setup_queries(frm, "Warehouse", function() {
		return erpnext.queries.warehouse(frm.doc);
	});
});

frappe.ui.form.on("POS Profile", {
	setup: function(frm) {
		frm.set_query("income_account", function(doc) {
			return {
				filters: {
					"is_group": 0,
					"company": doc.company,
					"account_type": "Income Account",
				},
			};
		});

		for (let fieldname of ["cost_center", "write_off_cost_center"]) {
			frm.set_query(fieldname, function(doc) {
				return {
					filters: {
						"company": doc.company,
						"is_group": 0,
					},
				};
			});
		}

		for (let fieldname of ["expense_account", "write_off_account"]) {
			frm.set_query(fieldname, function(doc) {
				return {
					filters: {
						"report_type": "Profit and Loss",
						"company": doc.company,
						"is_group": 0,
					},
				};
			});
		}

		frm.set_query("select_print_heading", function() {
			return {
				filters: [
					["Print Heading", "docstatus", "!=", 2],
				],
			};
		});

		frm.set_query("print_format_for_online", function() {
			return {
				filters: [
					["Print Format", "doc_type", "=", "Sales Invoice"],
					["Print Format", "print_format_type", "=", "Jinja"],
				],
			};
		});

		frm.set_query("account_for_change_amount", function() {
			return {
				filters: {
					account_type: ["in", ["Cash", "Bank"]],
					is_group: 0,
					company: frm.doc.company,
				},
			};
		});

		frm.set_query("till_account", function() {
			return {
				filters: {
					account_type: ["in", ["Cash", "Bank"]],
					is_group: 0,
					company: frm.doc.company,
				},
			};
		});

		frm.set_query("head_cashier_account", function() {
			return {
				filters: {
					account_type: ["in", ["Cash", "Bank"]],
					is_group: 0,
					company: frm.doc.company,
				},
			};
		});

		frm.set_query("till_difference_account", function() {
			return {
				filters: {
					is_group: 0,
					company: frm.doc.company,
				},
			};
		});

		frm.set_query("print_format", function() {
			return {filters: {doc_type: "Sales Invoice", print_format_type: "JS"}};
		});

		frappe.db.get_value("POS Settings", "POS Settings", "use_pos_in_offline_mode", (r) => {
			const is_offline = r && cint(r.use_pos_in_offline_mode);
			frm.toggle_display("offline_pos_section", is_offline);
			frm.toggle_display("print_format_for_online", !is_offline);
		});

		frm.set_query("company_address", function(doc) {
			if (!doc.company) {
				frappe.throw(__("Please set Company"));
			}

			return {
				query: "frappe.contacts.doctype.address.address.address_query",
				filters: {
					link_doctype: "Company",
					link_name: doc.company,
				},
			};
		});

		frm.set_query("account", "payments", function(doc, cdt, cdn) {
			return {
				filters: [
					["Account", "account_type", "in", "Bank, Cash"],
					["Account", "is_group", "=", 0],
					["Account", "company", "=", frm.doc.company],
				],
			};
		});
	},

	refresh: function(frm) {
		if (frm.doc.company) {
			frm.trigger("toggle_display_account_head");
		}
	},

	company: function(frm) {
		frm.trigger("toggle_display_account_head");
	},

	toggle_display_account_head: function(frm) {
		frm.toggle_display("expense_account",
			erpnext.is_perpetual_inventory_enabled(frm.doc.company));
	},
});
