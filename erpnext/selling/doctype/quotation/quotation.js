// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

{% include 'erpnext/selling/sales_common.js' %}
{% include 'erpnext/selling/quotation_common.js' %}


erpnext.selling.QuotationController = class QuotationController extends erpnext.selling.SellingController {
	setup() {
		super.setup();

		this.frm.custom_make_buttons = {
			"Sales Order": "Sales Order",
			"Sales Invoice": "Sales Invoice",
			"Auto Repeat": "Subscription",
		};

		this.setup_queries();
	}

	refresh() {
		super.refresh();
		this.set_dynamic_link();
		this.frm.events.set_default_quotation_validity(this.frm);
		this.frm.events.set_dynamic_field_labels(this.frm);
		this.setup_buttons();
		this.setup_dashboard();
	}

	setup_queries() {
		super.setup_queries();

		var me = this;

		me.frm.set_query("quotation_to", function() {
			return {
				filters: {
					"name": ["in", ["Customer", "Lead"]],
				},
			};
		});

		me.frm.set_query("party_name", function() {
			if (me.frm.doc.quotation_to == "Lead") {
				return crm.queries.lead({"status": ["!=", "Converted"]});
			} else {
				return erpnext.queries.customer();
			}
		});

		me.frm.set_query("previous_sales_order", "previous_orders", () => {
			let filters = {
				docstatus: 1,
				status: ["!=", "Closed"],
				currency: this.frm.doc.currency,
			};
			if (this.frm.doc.project) {
				filters.project = this.frm.doc.project;
			}
			return {
				filters: filters,
			};
		});
	}

	setup_buttons() {
		var me = this;

		if (me.frm.doc.docstatus == 0) {
			me.add_get_latest_price_button();
		}
		if (me.frm.doc.docstatus == 1) {
			me.add_update_price_list_button();
		}

		var customer;
		if (me.frm.doc.quotation_to == "Customer") {
			customer = me.frm.doc.party_name;
		} else if (me.frm.doc.quotation_to == "Lead") {
			customer = me.frm.doc.__onload && me.frm.doc.__onload.customer;
		}

		if (me.frm.doc.docstatus == 1 && me.frm.doc.status !== "Lost") {
			if (me.frm.doc.status !== "Ordered" && me.frm.has_perm("write")) {
				if (me.frm.doc.status !== "Approved" && me.frm.has_perm("cancel")) {
					me.frm.add_custom_button(__("Update Items"), () => {
						erpnext.utils.update_child_items({
							frm: me.frm,
							cannot_add_row: false,
						});
					});
				}

				me.frm.add_custom_button(__("Mark As Lost"), () => {
					crm.utils.set_as_lost_dialog(me.frm);
				}, __("Status"));

				if (me.frm.doc.status != "Approved") {
					me.frm.add_custom_button(__("Mark As Approved"), () => {
						me.set_as_approved();
					}, __("Status"));
				}
			}

			if (!customer && frappe.model.can_create("Customer")) {
				me.frm.add_custom_button(__("Customer"), () => {
					erpnext.utils.make_customer_from_lead(me.frm, me.frm.doc.party_name);
				}, __("Create"));
			}

			if (!me.frm.doc.valid_till || frappe.datetime.get_diff(me.frm.doc.valid_till, frappe.datetime.get_today()) >= 0) {
				if (frappe.model.can_create("Sales Order")) {
					me.frm.add_custom_button(__("Sales Order"), () => me.make_sales_order(),
						__("Create"));
				}

				if (frappe.model.can_create("Sales Invoice")) {
					me.frm.add_custom_button(__("Sales Invoice"), () => me.make_sales_invoice(),
						__("Create"));
				}
			}

			if (!me.frm.doc.auto_repeat && frappe.model.can_create("Auto Repeat")) {
				me.frm.add_custom_button(__("Subscription"), function() {
					erpnext.utils.make_subscription(me.frm.doc.doctype, me.frm.doc.name);
				}, __("Create"));
			}

			me.frm.page.set_inner_btn_group_as_primary(__("Create"));
		}

		if (
			me.frm.doc.docstatus == 1
			&& ["Lost", "Approved"].includes(me.frm.doc.status)
			&& me.frm.has_perm("write")
		) {
			me.frm.add_custom_button(__("Re-Open"), () => {
				crm.utils.update_lost_status(me.frm, false);
			}, __("Status"));
		}

		if (me.frm.doc.docstatus === 0 && frappe.model.can_read("Opportunity")) {
			me.frm.add_custom_button(__("Opportunity"),
				function() {
					erpnext.utils.map_current_doc({
						method: "erpnext.overrides.opportunity.opportunity_hooks.make_quotation",
						source_doctype: "Opportunity",
						target: me.frm,
						setters: [
							{
								label: "Customer",
								fieldname: "party_name",
								fieldtype: "Link",
								options: me.frm.doc.quotation_to,
								default: me.frm.doc.party_name || undefined,
							},
							{
								label: "Opportunity Type",
								fieldname: "opportunity_type",
								fieldtype: "Link",
								options: "Opportunity Type",
							},
						],
						columns: ["customer_name", "transaction_date", "opportunity_type"],
						get_query_filters: {
							status: ["not in", ["Lost", "Closed"]],
							company: me.frm.doc.company,
						},
					});
				}, __("Get Items From"), "btn-default");
		}

		if (me.frm.doc.docstatus == 0) {
			me.add_get_applicable_items_button();
			me.add_get_service_template_items_button();
		}

		me.add_sales_tracker_button();
	}

	add_sales_tracker_button() {
		if (this.frm.doc.docstatus != 1) {
			return;
		}

		if (!erpnext.utils.has_report_permission("Sales Tracker")) {
			return;
		}

		this.frm.add_custom_button(__("Sales Tracker"), () => {
			frappe.route_options = {
				company: this.frm.doc.company,
				from_date: "",
				to_date: "",
				quotation: this.frm.doc.name,
				stage: "",
			};
			frappe.set_route("query-report", "Sales Tracker");
		}, __("View"));
	}

	setup_dashboard() {
		if (this.frm.doc.docstatus == 0) {
			return;
		}

		// Notification Status
		let delivery_count = frappe.get_notification_count(this.frm, "Quotation Delivery");
		let delivery_color = delivery_count ? "green"
			: this.can_notify("Quotation Delivery") ? "yellow" : "light-gray";
		let delivery_status = frappe.get_notification_count_str(this.frm, "Quotation Delivery");

		let reminder_count = frappe.get_notification_count(this.frm, "Quotation Reminder");
		let reminder_status = frappe.get_notification_count_str(this.frm, "Quotation Reminder");
		let reminder_color = "light-gray";

		if (reminder_count) {
			reminder_color = "green";
		} else if (this.frm.doc.__onload && this.frm.doc.__onload.scheduled_reminder) {
			let scheduled_reminder_str = frappe.datetime.str_to_user(this.frm.doc.__onload.scheduled_reminder);
			reminder_color = "blue";
			reminder_status = __("Scheduled ({0})", [scheduled_reminder_str]);
		}

		this.frm.dashboard.add_indicator(__("Quotation Delivery: {0}", [delivery_status]), delivery_color);
		this.frm.dashboard.add_indicator(__("Quotation Reminder: {0}", [reminder_status]), reminder_color);
	}

	set_dynamic_link() {
		if (this.frm.doc.bill_to) {
			frappe.dynamic_link = {doc: this.frm.doc, fieldname: "bill_to", doctype: "Customer"};
		} else {
			let doctype = this.frm.doc.quotation_to == "Lead" ? "Lead" : "Customer";
			frappe.dynamic_link = {doc: this.frm.doc, fieldname: "party_name", doctype: doctype};
		}
	}

	quotation_to() {
		this.frm.events.set_dynamic_field_labels(this.frm);
		this.set_dynamic_link();

		this.frm.set_value("party_name", null);
		this.frm.set_value("bill_to", null);
	}

	party_name() {
		if (this.frm.doc.quotation_to == "Customer") {
			return this.frm.set_value("bill_to", this.frm.doc.party_name);
		} else {
			return this.get_party_details();
		}
	}

	bill_to() {
		this.set_dynamic_link();
		return this.get_party_details();
	}

	get_party_details() {
		if (this.frm.updating_party_details) {
			return;
		}

		return erpnext.utils.get_party_details(
			this.frm,
			{
				party_type: this.frm.doc.quotation_to,
				party: this.frm.doc.party_name,
				bill_to: this.frm.doc.bill_to,
				delivery_date: this.frm.doc.delivery_date,
				company_address: this.frm.doc.company_address,
			},
			() => {
				this.apply_pricing_rule();
			},
		);
	}

	transaction_date() {
		if (this.frm.doc.transaction_date && cint(this.frm.doc.lead_time_days) > 0) {
			this.frm.trigger("lead_time_days");
		}
		return super.transaction_date();
	}

	delivery_date() {
		if (this.frm.doc.delivery_date) {
			this.set_lead_time_days();
		}
	}

	lead_time_days() {
		if (cint(this.frm.doc.lead_time_days) > 0) {
			let delivery_date = frappe.datetime.add_days(this.frm.doc.transaction_date, cint(this.frm.doc.lead_time_days));
			this.frm.set_value("delivery_date", delivery_date);
		}
	}

	set_lead_time_days() {
		if (this.frm.doc.transaction_date && this.frm.doc.delivery_date) {
			let days = frappe.datetime.get_diff(this.frm.doc.delivery_date, this.frm.doc.transaction_date);
			if (days > 0) {
				this.frm.doc.lead_time_days = days;
				this.frm.refresh_field("lead_time_days");
			}
		}
	}

	make_sales_order() {
		frappe.model.open_mapped_doc({
			method: "erpnext.selling.doctype.quotation.quotation.make_sales_order",
			frm: this.frm,
		});
	}

	make_sales_invoice() {
		frappe.model.open_mapped_doc({
			method: "erpnext.selling.doctype.quotation.quotation.make_sales_invoice",
			frm: this.frm,
		});
	}

	previous_sales_order(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		if (row.previous_sales_order) {
			frappe.call({
				method: "erpnext.selling.doctype.quotation.quotation.get_previous_order_details_for_form",
				args: {
					sales_order: row.previous_sales_order,
				},
				callback: (r) => {
					if (r.message) {
						frappe.model.set_value(row.doctype, row.name, r.message).then(() => {
							this.calculate_taxes_and_totals();
						});
					}
				},
			});
		}
	}

	remove_previous_orders() {
		this.calculate_taxes_and_totals();
	}

	set_as_approved() {
		return frappe.call({
			method: "erpnext.selling.doctype.quotation.quotation.set_as_approved",
			args: {
				name: this.frm.doc.name,
			},
			freeze: 1,
			callback: (r) => {
				this.frm.reload_doc();
			},
		});
	}

	can_notify(what) {
		if (this.frm.doc.__onload && this.frm.doc.__onload.can_notify) {
			return this.frm.doc.__onload.can_notify[what];
		} else {
			return false;
		}
	}
};

cur_frm.script_manager.make(erpnext.selling.QuotationController);
