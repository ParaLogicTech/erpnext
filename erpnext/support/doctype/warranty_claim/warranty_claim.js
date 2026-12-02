// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.provide("erpnext.support");

frappe.ui.form.on("Warranty Claim", {
	setup: function(frm) {
		frm.custom_make_buttons = {
			"Maintenance Visit": __("Maintenance Visit"),
		};

		frm.set_query("contact_person", erpnext.queries.contact_query);
		frm.set_query("customer_address", erpnext.queries.address_query);
		frm.set_query("customer", erpnext.queries.customer);

		frm.add_fetch("serial_no", "item_code", "item_code");
		frm.add_fetch("serial_no", "item_name", "item_name");
		frm.add_fetch("serial_no", "description", "description");
		frm.add_fetch("serial_no", "warranty_status", "warranty_amc_status");
		frm.add_fetch("serial_no", "warranty_expiry_date", "warranty_expiry_date");
		frm.add_fetch("serial_no", "customer", "customer");
		frm.add_fetch("serial_no", "customer_name", "customer_name");
		frm.add_fetch("item_code", "item_name", "item_name");
		frm.add_fetch("item_code", "description", "description");
	},
	onload: function(frm) {
		if (!frm.doc.status) {
			frm.set_value("status", "Open");
		}
	},
	customer: function(frm) {
		return erpnext.utils.get_party_details(frm, {
			party_type: "Customer",
			party: frm.doc.customer,
		});
	},
	customer_address: function(frm) {
		erpnext.utils.get_address_display(frm);
	},
	contact_person: function(frm) {
		erpnext.utils.get_contact_details(frm);
	},
});

erpnext.support.WarrantyClaim = class WarrantyClaim extends frappe.ui.form.Controller {
	setup() {
		this.frm.set_query("serial_no", function(doc) {
			var cond = [];
			var filter = [
				["Serial No", "docstatus", "!=", 2],
			];
			if (doc.item_code) {
				cond = ["Serial No", "item_code", "=", doc.item_code];
				filter.push(cond);
			}
			if (doc.customer) {
				cond = ["Serial No", "customer", "=", doc.customer];
				filter.push(cond);
			}
			return {
				filters: filter,
			};
		});

		this.frm.set_query("item_code", function(doc) {
			if (doc.serial_no) {
				return {
					doctype: "Serial No",
					fields: "item_code",
					filters: {
						name: doc.serial_no,
					},
				};
			}
			else {
				return {
					filters: [
						["Item", "docstatus", "!=", 2],
						["Item", "disabled", "=", 0],
					],
				};
			}
		});
	}

	refresh() {
		frappe.dynamic_link = {doc: this.frm.doc, fieldname: "customer", doctype: "Customer"};

		if (!this.frm.doc.__islocal
			&& (this.frm.doc.status == "Open" || this.frm.doc.status == "Work In Progress")) {
			this.frm.add_custom_button(__("Maintenance Visit"),
				() => this.make_maintenance_visit());
		}
	}

	make_maintenance_visit() {
		frappe.model.open_mapped_doc({
			method: "erpnext.support.doctype.warranty_claim.warranty_claim.make_maintenance_visit",
			frm: this.frm,
		});
	}
};

extend_cscript(cur_frm.cscript, new erpnext.support.WarrantyClaim({frm: cur_frm}));
