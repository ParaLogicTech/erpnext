// Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Supplier Group", {
	setup: function(frm) {
		frm.set_query("parent_supplier_group", function(doc) {
			return {
				filters: {
					"is_group": 1,
					"name": ["!=", doc.supplier_group_name],
				},
			};
		});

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
	},

	refresh: function(frm) {
		frm.set_intro(frm.doc.__islocal ? "" : __("There is nothing to edit."));
		frm.events.set_root_readonly(frm);
	},

	set_root_readonly: function(frm) {
		// read-only for root supplier group
		if (!frm.doc.parent_supplier_group && !frm.doc.__islocal) {
			frm.set_read_only();
			frm.set_intro(__("This is a root supplier group and cannot be edited."));
		} else {
			frm.set_intro(null);
		}
	},
});
