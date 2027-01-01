frappe.listview_settings["Batch"] = {
	add_fields: ["item", "expiry_date"],
	get_indicator: function(doc) {
		if (doc.expiry_date && frappe.datetime.get_diff(doc.expiry_date, frappe.datetime.nowdate()) < 0) {
			// "<" alone also matches batches without an expiry date
			return [__("Expired"), "red", "expiry_date,is,set|expiry_date,<,Today"];
		} else if (doc.expiry_date) {
			return [__("Not Expired"), "green", "expiry_date,>=,Today"];
		} else {
			return [__("Not Set"), "grey", "expiry_date,is,not set"];
		}
	},
};
