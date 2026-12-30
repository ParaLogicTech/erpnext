
frappe.ui.form.on("Accounts Settings", {
	refresh: function(frm) {
		frm.set_df_property("credit_controller", "label", "Credit Manager");
	},
});
