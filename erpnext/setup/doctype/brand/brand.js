// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Brand", {
	refresh: function(frm) {
		erpnext.utils.set_item_naming_series_options(frm);
	},
});
