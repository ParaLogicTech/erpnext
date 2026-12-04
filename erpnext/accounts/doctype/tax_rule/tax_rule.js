// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Tax Rule", "setup", function(frm) {
	frm.add_fetch("customer", "customer_group", "customer_group");
	frm.add_fetch("supplier", "supplier_group_name", "supplier_group");
});

frappe.ui.form.on("Tax Rule", "tax_type", function(frm) {
	frm.toggle_reqd("sales_tax_template", frm.doc.tax_type == "Sales");
	frm.toggle_reqd("purchase_tax_template", frm.doc.tax_type == "Purchase");
});

frappe.ui.form.on("Tax Rule", "refresh", function(frm) {
	frappe.ui.form.trigger("Tax Rule", "tax_type");
});

frappe.ui.form.on("Tax Rule", "customer", function(frm) {
	if (frm.doc.customer) {
		frappe.call({
			method: "erpnext.accounts.doctype.tax_rule.tax_rule.get_party_details_for_form",
			args: {
				"party": frm.doc.customer,
				"party_type": "Customer",
			},
			callback: function(r) {
				if (!r.exc) {
					$.each(r.message, function(k, v) {
						frm.set_value(k, v);
					});
				}
			},
		});
	}
});

frappe.ui.form.on("Tax Rule", "supplier", function(frm) {
	if (frm.doc.supplier) {
		frappe.call({
			method: "erpnext.accounts.doctype.tax_rule.tax_rule.get_party_details_for_form",
			args: {
				"party": frm.doc.supplier,
				"party_type": "Supplier",
			},
			callback: function(r) {
				if (!r.exc) {
					$.each(r.message, function(k, v) {
						frm.set_value(k, v);
					});
				}
			},
		});
	}
});
