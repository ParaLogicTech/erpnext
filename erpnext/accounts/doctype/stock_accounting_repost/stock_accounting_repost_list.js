frappe.listview_settings["Stock Accounting Repost"] = {
	add_fields: ["status", "creation"],

	get_indicator: function(doc) {
		if (doc.status == "Failed") {
			return [__("Failed"), "red", "status,=,Failed"];
		}

		let is_overdue = moment(frappe.datetime.system_datetime()).diff(moment(doc.creation), "hours") >= 1;
		return [is_overdue ? __("Overdue") : __("Waiting"), is_overdue ? "red" : "orange", "status,=,Waiting"];
	},

	onload: function(listview) {
		listview.page.add_action_item(__("Retry"), () => {
			frappe.call({
				method: "erpnext.accounts.doctype.stock_accounting_repost.stock_accounting_repost.retry_for_form",
				args: {names: listview.get_checked_items(true)},
				freeze: true,
				callback: function() {
					listview.clear_checked_items();
					listview.refresh();
				},
			});
		});
	},
};
