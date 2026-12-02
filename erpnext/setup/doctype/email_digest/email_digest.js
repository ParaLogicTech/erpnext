// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Email Digest", {
	refresh: function(frm) {
		frm.add_custom_button(__("View Now"), function() {
			frappe.call({
				method: "erpnext.setup.doctype.email_digest.email_digest.get_digest_msg",
				args: {
					name: frm.doc.name,
				},
				callback: function(r) {
					var d = new frappe.ui.Dialog({
						title: __("Email Digest: {0}", [frm.doc.name]),
						width: 800,
					});
					$(d.body).html(r.message);
					d.show();
				},
			});
		});

		if (!frm.is_new()) {
			frm.add_custom_button(__("Send Now"), function() {
				return frm.call("send", null, (r) => {
					frappe.show_alert(__("Message Sent"));
				});
			});
		}
	},

	addremove_recipients: function(frm) {
		return frm.call("get_users", null, function(r) {
			// Open a dialog and display checkboxes against email addresses
			var d = new frappe.ui.Dialog({
				title: __("Add/Remove Recipients"),
				width: 400,
			});

			$.each(r.user_list, function(i, v) {
				var fullname = frappe.user.full_name(v.name);
				if (fullname !== v.name) fullname = fullname + " &lt;" + v.name + "&gt;";

				if (v.enabled == 0) {
					fullname = repl("<span style='color: red'> %(name)s (" + __("disabled user") + ")</span>", {name: v.name});
				}

				$('<div class="checkbox"><label>\
					<input type="checkbox" data-id="' + v.name + '"'
						+ (v.checked ? "checked" : "")
				+ "> " + fullname + "</label></div>").appendTo(d.body);
			});

			d.set_primary_action("Update", function() {
				frm.events.add_to_rec_list(frm, d);
			});

			d.show();
		});
	},

	add_to_rec_list: function(frm, dialog) {
		// add checked users to list of recipients
		var rec_list = [];
		$(dialog.body).find("input:checked").each(function(i, input) {
			rec_list.push($(input).attr("data-id"));
		});

		frm.doc.recipient_list = rec_list.join("\n");
		dialog.hide();
		frm.save();
		frm.refresh_fields();
	},
});
