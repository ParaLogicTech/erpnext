// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Attendance", {
	setup: function(frm) {
		frm.add_fetch("employee", "company", "company");
		frm.add_fetch("employee", "employee_name", "employee_name");

		frm.set_query("employee", function() {
			return {
				query: "erpnext.controllers.queries.employee_query",
			};
		});
	},

	refresh: function() {
		// erpnext.hide_company();
	},
});
