// render
frappe.listview_settings["Landed Cost Voucher"] = {
	add_fields: ["grand_total", "outstanding_amount", "due_date"],
	get_indicator: function(doc) {
		if (doc.docstatus == 1) {
			if (flt(doc.outstanding_amount) != 0) {
				if (frappe.datetime.get_diff(doc.due_date) < 0) {
					return [__("Overdue"), "red", "outstanding_amount,!=,0|due_date,is,set|due_date,<,Today|docstatus,=,1"];
				} else {
					return [__("Unpaid"), "orange", "outstanding_amount,!=,0|docstatus,=,1"];
				}
			}
			else if (doc.grand_total && flt(doc.outstanding_amount) == 0) {
				return [__("Paid"), "green", "outstanding_amount,=,0"];
			}
		}
	},
};
