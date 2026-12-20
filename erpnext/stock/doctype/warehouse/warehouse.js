// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt


frappe.ui.form.on("Warehouse", {
	refresh: function(frm) {
		frm.toggle_display("warehouse_name", frm.doc.__islocal);
		frm.toggle_display(["address_html", "contact_html"], !frm.doc.__islocal);


		if (!frm.doc.__islocal) {
			frappe.contacts.render_address_and_contact(frm);

		} else {
			frappe.contacts.clear_address_and_contact(frm);
		}

		frm.events.add_report_buttons(frm);

		if (cint(frm.doc.is_group) == 1) {
			frm.add_custom_button(__("Group to Non-Group"),
				function() { convert_to_group_or_ledger(frm); }, __("Manage"));
		} else {
			frm.add_custom_button(__("Non-Group to Group"),
				function() { convert_to_group_or_ledger(frm); }, __("Manage"));
		}

		frm.toggle_enable(["is_group", "company"], false);

		frappe.dynamic_link = {doc: frm.doc, fieldname: "name", doctype: "Warehouse"};

		frm.fields_dict["parent_warehouse"].get_query = function(doc) {
			return {
				filters: {
					"is_group": 1,
					"company": frm.doc.company,
				},
			};
		};

		frm.fields_dict["account"].get_query = function(doc) {
			return {
				filters: {
					"is_group": 0,
					"account_type": "Stock",
					"company": frm.doc.company,
				},
			};
		};

		if (frm.is_new()) {
			frm.events.set_branch_from_parent(frm);
		} else {
			frm.toggle_enable("branch", !(frm.doc.__onload && frm.doc.__onload.parent_branch));
		}
	},

	add_report_buttons: function(frm) {
		if (frm.is_new()) {
			return;
		}

		if (erpnext.utils.has_report_permission("Stock Balance")) {
			frm.add_custom_button(__("Stock Balance"), function() {
				frappe.set_route("query-report", "Stock Balance", {"warehouse": frm.doc.name});
			}, __("Report"));
		}

		if (erpnext.utils.has_report_permission("Stock Ledger")) {
			frm.add_custom_button(__("Stock Ledger"), function() {
				frappe.set_route("query-report", "Stock Ledger", {"warehouse": frm.doc.name});
			}, __("Report"));
		}

		if (cint(frm.doc.is_group) == 0 && frm.doc.__onload && frm.doc.__onload.account) {
			if (erpnext.utils.has_report_permission("General Ledger")) {
				frm.add_custom_button(__("General Ledger"), function() {
					frappe.route_options = {
						"account": frm.doc.__onload.account,
						"company": frm.doc.company,
					};
					frappe.set_route("query-report", "General Ledger");
				}, __("Report"));
			}
		}

		if (erpnext.utils.has_report_permission("Stock Projected Qty")) {
			frm.add_custom_button(__("Stock Projected Qty"), function() {
				frappe.set_route("query-report", "Stock Projected Qty", {
					company: frm.doc.company,
					warehouse: frm.doc.name,
				});
			}, __("Report"));
		}

		for (let report_name of ["Sales Tracker", "Purchase Tracker", "Production Tracker", "Material Issue Tracker", "Material Transfer Tracker"]) {
			if (!erpnext.utils.has_report_permission(report_name)) {
				continue;
			}

			frm.add_custom_button(__(report_name), function() {
				frappe.set_route("query-report", report_name, {
					company: frm.doc.company,
					warehouse: frm.doc.name,
				});
			}, __("Report"));
		}
	},

	set_branch_from_parent: (frm) => {
		if (!frm.doc.parent_warehouse) {
			frm.toggle_enable("branch", true);
			return;
		}

		frappe.db.get_value("Warehouse", frm.doc.parent_warehouse, "branch").then((r) => {
			let parent_branch = r.message && r.message.branch;
			if (parent_branch) {
				frm.set_value("branch", parent_branch);
			}
			frm.toggle_enable("branch", !parent_branch);
		});
	},

	parent_warehouse: (frm) => {
		frm.events.set_branch_from_parent(frm);
	},
});

function convert_to_group_or_ledger(frm) {
	frappe.call({
		method: "erpnext.stock.doctype.warehouse.warehouse.convert_to_group_or_ledger",
		args: {
			docname: frm.doc.name,
			is_group: frm.doc.is_group,
		},
		callback: function() {
			frm.refresh();
		},

	});
}
