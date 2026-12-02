// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Quality Inspection", {
	setup: function(frm) {
		frm.add_fetch("item_code", "item_name", "item_name");
		frm.add_fetch("item_code", "description", "description");

		// item code based on GRN/DN
		frm.set_query("item_code", function(doc) {
			const doctype = (doc.reference_type == "Stock Entry")
				? "Stock Entry Detail" : doc.reference_type + " Item";

			if (doc.reference_type && doc.reference_name) {
				return {
					query: "erpnext.stock.doctype.quality_inspection.quality_inspection.item_query",
					filters: {
						"from": doctype,
						"parent": doc.reference_name,
						"inspection_type": doc.inspection_type,
					},
				};
			}
		});

		frm.set_query("item_serial_no", function(doc) {
			var filters = {};
			if (doc.item_code) {
				filters = {
					"item_code": doc.item_code,
				};
			}
			return {filters: filters};
		});

		frm.set_query("batch_no", function(doc) {
			return {
				filters: {
					"item": doc.item_code,
				},
			};
		});
	},

	item_code: function(frm) {
		if (frm.doc.item_code) {
			return frm.call({
				method: "get_quality_inspection_template",
				doc: frm.doc,
				callback: function() {
					refresh_field(["quality_inspection_template", "readings"]);
				},
			});
		}
	},

	quality_inspection_template: function(frm) {
		if (frm.doc.quality_inspection_template) {
			return frm.call({
				method: "get_item_specification_details",
				doc: frm.doc,
				callback: function() {
					refresh_field("readings");
				},
			});
		}
	},
});
