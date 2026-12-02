// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Authorization Rule", {
	setup: function(frm) {
		frm.set_query("system_user", function() {
			return {query: "frappe.core.doctype.user.user.user_query"};
		});

		frm.set_query("approving_user", function() {
			return {query: "frappe.core.doctype.user.user.user_query"};
		});

		for (let fieldname of ["system_role", "approving_role"]) {
			frm.set_query(fieldname, function() {
				return {
					filters: [
						["Role", "name", "not in", "Administrator, Guest, All"],
					],
				};
			});
		}

		frm.set_query("master_name", function(doc) {
			if (doc.based_on == "Customerwise Discount")
				return {
					doctype: "Customer",
					filters: [
						["Customer", "docstatus", "!=", 2],
					],
				};
			else if (doc.based_on == "Itemwise Discount")
				return {
					doctype: "Item",
					query: "erpnext.controllers.queries.item_query",
				};
			else
				return {
					filters: [
						["Item", "name", "=", "cheating done to avoid null"],
					],
				};
		});

		frm.set_query("to_emp", function() {
			return {query: "erpnext.controllers.queries.employee_query"};
		});
	},

	refresh: function(frm) {
		frm.events.set_master_type(frm);

		if (frm.doc.based_on == "Not Applicable")
			hide_field("value");
		else
			unhide_field("value");

		if (frm.doc.transaction == "Appraisal") {
			hide_field(["system_role", "system_user", "value"]);
			unhide_field(["to_emp", "to_designation"]);
		}
		else {
			unhide_field(["system_role", "system_user", "value"]);
			hide_field(["to_emp", "to_designation"]);
		}
	},

	set_master_type: function(frm) {
		if (frm.doc.based_on === "Customerwise Discount") {
			unhide_field("master_name");
			frm.set_value("customer_or_item", "Customer");
		} else if (frm.doc.based_on === "Itemwise Discount") {
			unhide_field("master_name");
			frm.set_value("customer_or_item", "Item");
		} else {
			frm.set_value("customer_or_item", "");
			frm.set_value("master_name", "");
			hide_field("master_name");
		}
	},

	based_on: function(frm) {
		frm.events.set_master_type(frm);
		if (frm.doc.based_on === "Not Applicable") {
			frm.set_value("value", 0);
			hide_field("value");
		} else {
			unhide_field("value");
		}
	},

	transaction: function(frm) {
		if (frm.doc.transaction == "Appraisal") {
			frm.set_value("based_on", "Not Applicable");
			frm.set_value("master_name", "");
			frm.set_value("system_role", "");
			frm.set_value("system_user", "");
			frm.set_value("value", 0);
			hide_field(["based_on", "system_role", "system_user", "value"]);
			unhide_field(["to_emp", "to_designation"]);
		}
		else {
			unhide_field(["system_role", "system_user", "value", "based_on"]);
			hide_field(["to_emp", "to_designation"]);
		}
	},
});
