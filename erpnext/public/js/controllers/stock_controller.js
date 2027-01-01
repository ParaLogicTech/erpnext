// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.provide("erpnext.stock");

erpnext.stock.StockController = class StockController extends frappe.ui.form.Controller {
	setup() {
		// warehouse query if company
		if (this.frm.fields_dict.company) {
			this.setup_warehouse_query();
		}
	}

	setup_warehouse_query() {
		var me = this;
		erpnext.queries.setup_queries(this.frm, "Warehouse", function(fieldname) {
			return erpnext.queries.warehouse(me.frm.doc,
				me.get_warehouse_filters && me.get_warehouse_filters.bind(me, fieldname));
		});
	}

	show_stock_accounting_reposts() {
		this.show_voucher_stock_accounting_repost();

		let status = this.frm.doc.__onload?.stock_accounting_reposts;
		if (!status) {
			return;
		}

		let get_count_label = (count) => count == 1 ? __("1 voucher") : __("{0} vouchers", [count]);
		let messages = [];
		if (status.waiting) {
			let count_label = get_count_label(status.waiting);
			messages.push(__("Accounting entries of {0} are being updated in the background.", [count_label]));
		}
		if (status.overdue) {
			messages.push(__("Some have been waiting for over an hour."));
		}
		if (status.failed) {
			let count_label = get_count_label(status.failed);
			messages.push(__("Accounting entries of {0} could not be updated.", [count_label]));
		}

		if (frappe.model.can_read("Stock Accounting Repost")) {
			let route = `/app/stock-accounting-repost?source=${encodeURIComponent(this.frm.doc.name)}`;
			messages.push(`<a href="${route}">${__("View")}</a>`);
		}
		this.frm.dashboard.add_comment(messages.join(" "), status.failed || status.overdue ? "red" : "orange", true);
	}

	show_voucher_stock_accounting_repost() {
		let status = this.frm.doc.__onload?.voucher_stock_accounting_repost;
		if (!status) {
			return;
		}

		let messages = [
			status.failed
				? __("The accounting entries of this transaction could not be updated after its stock cost changed.")
				: __("The accounting entries of this transaction are being updated in the background."),
		];
		if (status.overdue) {
			messages.push(__("It has been waiting for over an hour."));
		}
		if (status.error) {
			let error = status.error.replace(/\.$/, "");
			messages.push(__("Error: {0}.", [frappe.utils.escape_html(error)]));
		}
		if (status.source) {
			let source_link = frappe.utils.get_form_link(status.source_type, status.source, true);
			messages.push(__("Changed by {0}.", [source_link]));
		}

		if (frappe.model.can_read("Stock Accounting Repost")) {
			let route = `/app/stock-accounting-repost?voucher_no=${encodeURIComponent(this.frm.doc.name)}`;
			messages.push(`<a href="${route}">${__("View")}</a>`);
		}
		this.frm.dashboard.add_comment(messages.join(" "), status.failed || status.overdue ? "red" : "orange", true);
	}

	show_stock_accounting_adjustments() {
		let journal_entries = this.frm.doc.__onload?.stock_accounting_adjustments;
		if (this.frm.doc.docstatus == 1 && journal_entries?.length) {
			let links = journal_entries.map((name) => frappe.utils.get_form_link("Journal Entry", name, true));
			this.frm.dashboard.add_comment(__("Stock accounting adjusted by {0}", [links.join(", ")]), "blue", true);
		}
	}

	setup_posting_date_time_check() {
		// make posting date default and read only unless explictly checked
		frappe.ui.form.on(this.frm.doctype, "set_posting_date_and_time_read_only", function(frm) {
			if (frm.doc.docstatus == 0 && frm.doc.set_posting_time) {
				frm.set_df_property("posting_date", "read_only", 0);
				frm.set_df_property("posting_time", "read_only", 0);
			} else {
				frm.set_df_property("posting_date", "read_only", 1);
				frm.set_df_property("posting_time", "read_only", 1);
			}
		});

		frappe.ui.form.on(this.frm.doctype, "set_posting_time", function(frm) {
			frm.trigger("set_posting_date_and_time_read_only");
		});

		frappe.ui.form.on(this.frm.doctype, "refresh", function(frm) {
			// set default posting date / time
			if (frm.doc.docstatus == 0) {
				if (!frm.doc.posting_date) {
					frm.set_value("posting_date", frappe.datetime.nowdate());
				}
				if (!frm.doc.posting_time) {
					frm.set_value("posting_time", frappe.datetime.now_time());
				}
				frm.trigger("set_posting_date_and_time_read_only");
			}
		});
	}

	get_warehouse_address(warehouse_field, address_field) {
		let warehouse = this.frm.doc[warehouse_field];
		if (!warehouse) {
			this.frm.set_value(address_field, null);
			return;
		}

		return frappe.call({
			method: "crm.crm.utils.get_primary_address",
			args: {
				doctype: "Warehouse",
				name: warehouse,
			},
			callback: (r) => {
				this.frm.set_value(address_field, r.message);
			},
		});
	}

	add_stock_ledger_report_button() {
		if (!erpnext.utils.has_report_permission("Stock Ledger")) {
			return;
		}

		if (this.frm.doc.docstatus === 1) {
			this.frm.add_custom_button(__("Stock Ledger"), () => {
				frappe.route_options = {
					voucher_no: this.frm.doc.name,
					from_date: this.frm.doc.posting_date,
					to_date: this.frm.doc.posting_date,
					company: this.frm.doc.company,
					group_by: "",
				};
				frappe.set_route("query-report", "Stock Ledger");
			}, __("View"));
		}
	}

	add_general_ledger_report_button() {
		if (!erpnext.utils.has_report_permission("General Ledger")) {
			return;
		}

		if (this.frm.doc.docstatus === 1) {
			this.frm.add_custom_button(__("General Ledger"), () => {
				frappe.route_options = {
					voucher_no: this.frm.doc.name,
					...this.get_general_ledger_dates(),
					company: this.frm.doc.company,
					merge_similar_entries: 0,
				};
				frappe.set_route("query-report", "General Ledger");
			}, __("View"));
		}
	}

	get_general_ledger_dates() {
		return {from_date: this.frm.doc.posting_date, to_date: this.frm.doc.posting_date};
	}

	add_transaction_details_report_button(report_name) {
		if (!erpnext.utils.has_report_permission(report_name)) {
			return;
		}

		if (this.frm.doc.docstatus === 1) {
			this.frm.add_custom_button(__(report_name), () => {
				let transaction_date = this.frm.doc.posting_date || this.frm.doc.transaction_date;
				frappe.route_options = {
					doctype: this.frm.doc.doctype,
					name: this.frm.doc.name,
					from_date: transaction_date,
					to_date: transaction_date,
					company: this.frm.doc.company,
				};
				frappe.set_route("query-report", report_name);
			}, __("View"));
		}
	}

	add_get_applicable_items_button(items_type) {
		var me = this;
		me.frm.add_custom_button(__("Applicable Items"), function() {
			me.get_applicable_items(items_type);
		}, __("Get Items From"));
	}

	add_get_service_template_items_button(items_type) {
		var me = this;
		me.frm.add_custom_button(__("Service Template"), function() {
			me.get_service_template_items(items_type);
		}, __("Get Items From"));
	}

	get_applicable_items(items_type) {
		var me = this;

		var item_groups = [{
			"item_group": null,
		}];

		var dialog = new frappe.ui.Dialog({
			title: __("Get Applicable Items"),
			fields: [
				{
					"fieldtype": "Link",
					"label": __("Applies To Item Code"),
					"fieldname": "applies_to_item",
					"options": "Item",
					"reqd": 1,
					"default": me.frm.doc.applies_to_item,
					onchange: () => {
						let item_code = dialog.get_value("applies_to_item");
						if (item_code) {
							frappe.db.get_value("Item", item_code, "item_name", (r) => {
								if (r) {
									dialog.set_value("applies_to_item_name", r.item_name);
								}
							});
						} else {
							dialog.set_value("applies_to_item_name", "");
						}
					},
					get_query: () => erpnext.queries.item({"has_applicable_items": 1, "include_templates": 1}),
				},
				{
					"fieldtype": "Data",
					"label": __("Applies To Item Name"),
					"fieldname": "applies_to_item_name",
					"read_only": 1,
					"default": me.frm.doc.applies_to_item ? me.frm.doc.applies_to_item_name : "",
				},
				{
					"fieldtype": "Section Break",
				},
				{
					"fieldtype": "Table",
					"label": __("Item Groups"),
					"fieldname": "item_groups",
					"reqd": 1,
					"data": item_groups,
					"get_data": () => item_groups,
					"fields": [
						{
							"fieldtype": "Link",
							"label": __("Item Group"),
							"fieldname": "item_group",
							"options": "Item Group",
							"reqd": 1,
							"in_list_view": 1,
							get_query: () => {
								return {query: "erpnext.controllers.queries.applicable_item_group"};
							},
						},
					],
				},
			],
		});

		dialog.set_primary_action(__("Get Items"), function() {
			var args = dialog.get_values();
			if (!args.applies_to_item) {
				return;
			}

			frappe.call({
				method: "erpnext.stock.doctype.item_applicable_item.item_applicable_item.add_applicable_items",
				args: {
					applies_to_item: args.applies_to_item,
					item_groups: args.item_groups.map(d => d.item_group).filter(d => d),
					target_doc: me.frm.doc,
					items_type: items_type,
				},
				callback: function(r) {
					if (!r.exc) {
						dialog.hide();
						frappe.model.sync(r.message);
						me.frm.dirty();
						me.frm.refresh_fields();
					}
				},
			});
		});

		dialog.show();
	}

	get_service_template_items(items_type) {
		let customer = this.frm.doc.bill_to || this.frm.doc.customer;
		if (!customer && this.frm.doc.doctype == "Quotation" && this.frm.doc.quotation_to == "Customer") {
			customer = this.frm.doc.party_name;
		}

		var me = this;
		var dialog = new frappe.ui.Dialog({
			title: __("Get Service Template Items"),
			fields: [
				{
					"fieldtype": "Link",
					"label": __("Service Template"),
					"fieldname": "service_template",
					"options": "Service Template",
					"reqd": 1,
					onchange: () => {
						let service_template = dialog.get_value("service_template");
						if (service_template) {
							frappe.db.get_value("Service Template", service_template, "service_template_name", (r) => {
								if (r) {
									dialog.set_value("service_template_name", r.service_template_name);
								}
							});
						}
					},
					get_query: () => erpnext.queries.service_template(dialog.get_value("applies_to_item")),
				},
				{
					"fieldtype": "Data",
					"label": __("Service Template Name"),
					"fieldname": "service_template_name",
					"read_only": 1,
				},
				{
					"fieldtype": "Link",
					"label": __("Applies To Item Code"),
					"fieldname": "applies_to_item",
					"options": "Item",
					"default": me.frm.doc.applies_to_item,
					onchange: () => {
						let item_code = dialog.get_value("applies_to_item");
						if (item_code) {
							frappe.db.get_value("Item", item_code, "item_name", (r) => {
								if (r) {
									dialog.set_value("applies_to_item_name", r.item_name);
								}
							});
						} else {
							dialog.set_value("applies_to_item_name", "");
						}
					},
				},
				{
					"fieldtype": "Data",
					"label": __("Applies To Item Name"),
					"fieldname": "applies_to_item_name",
					"read_only": 1,
					"default": me.frm.doc.applies_to_item ? me.frm.doc.applies_to_item_name : "",
				},
				{
					"fieldtype": "Link",
					"label": __("Applies To Customer"),
					"fieldname": "applies_to_customer",
					"options": "Customer",
					"default": customer,
					onchange: () => {
						let customer = dialog.get_value("applies_to_customer");
						if (customer) {
							frappe.db.get_value("Customer", customer, "customer_name", (r) => {
								if (r) {
									dialog.set_value("applies_to_customer_name", r.customer_name);
								}
							});
						} else {
							dialog.set_value("applies_to_customer_name", "");
						}
					},
				},
				{
					"fieldtype": "Data",
					"label": __("Applies To Customer Name"),
					"fieldname": "applies_to_customer_name",
					"read_only": 1,
					"default": customer ? me.frm.doc.customer_name : "",
				},
			],
		});

		dialog.set_primary_action(__("Get Items"), function() {
			var args = dialog.get_values();
			if (!args.service_template) {
				return;
			}

			frappe.call({
				method: "erpnext.projects.doctype.service_template.service_template.add_service_template_items",
				args: {
					service_template: args.service_template,
					applies_to_item: args.applies_to_item,
					applies_to_customer: args.applies_to_customer,
					target_doc: me.frm.doc,
					items_type: items_type,
				},
				callback: function(r) {
					if (!r.exc) {
						dialog.hide();
						frappe.model.sync(r.message);
						me.frm.dirty();
						me.frm.refresh_fields();
					}
				},
			});
		});

		dialog.show();
	}

	get_items_from_packing_slip(target_doctype, packing_slip_id) {
		let method;
		let method_supports_list = false;
		let include_rejected = false;
		if (target_doctype == "Delivery Note") {
			method = "erpnext.stock.doctype.packing_slip.packing_slip.make_delivery_note";
			method_supports_list = true;
		} else if (target_doctype == "Sales Invoice") {
			method = "erpnext.stock.doctype.packing_slip.packing_slip.make_sales_invoice";
			method_supports_list = true;
		} else if (target_doctype == "Packing Slip") {
			method = "erpnext.stock.doctype.packing_slip.packing_slip.make_target_packing_slip";
			method_supports_list = true;
		} else if (target_doctype == "Stock Entry") {
			method = "erpnext.stock.doctype.packing_slip.packing_slip.make_stock_entry";
			method_supports_list = true;
			include_rejected = true;
		} else {
			return;
		}

		if (packing_slip_id) {
			erpnext.utils.remove_empty_first_row(this.frm, "items");

			return frappe.call({
				method: method,
				args: {
					source_name: packing_slip_id,
					target_doc: this.frm.doc,
				},
				freeze: true,
				callback: (r) => {
					if (r.message) {
						frappe.model.sync(r.message);
						this.frm.refresh_fields();
					}
				},
			});
		} else {
			let columns = ["customer_name", "total_stock_qty", "packed_items", "posting_date"];
			if (target_doctype == "Packing Slip") {
				columns.push("package_type");
			}

			erpnext.utils.map_current_doc({
				method: method,
				method_supports_list: method_supports_list,
				source_doctype: "Packing Slip",
				target: this.frm,
				setters: [
					{
						fieldname: "customer",
						label: __("Customer"),
						fieldtype: "Link",
						options: "Customer",
						default: this.frm.doc.customer || undefined,
						depends_on: "eval:!doc.no_customer",
						get_query: () => erpnext.queries.customer(),
					},
					{
						fieldname: "package_type",
						label: __("Package Type"),
						fieldtype: "Link",
						options: "Package Type",
					},
					{
						fieldname: "warehouse",
						label: __("Warehouse"),
						fieldtype: "Link",
						options: "Warehouse",
						default: this.frm.doc.set_warehouse || undefined,
						get_query: () => erpnext.queries.warehouse(this.frm.doc),
					},
					{
						fieldname: "sales_order",
						label: __("Sales Order"),
						fieldtype: "Link",
						options: "Sales Order",
						get_query: (doc) => {
							return {
								filters: {
									customer: doc?.customer || undefined,
									docstatus: 1,
								},
							};
						},
					},
					{
						fieldname: "item_code",
						label: __("Has Item"),
						fieldtype: "Link",
						options: "Item",
						get_query: () => erpnext.queries.item(),
					},
					{
						fieldname: "no_customer",
						label: __("Without Customer"),
						fieldtype: "Check",
					},
				],
				columns: columns,
				get_query: () => {
					let filters = {
						company: this.frm.doc.company,
					};

					if (this.frm.doc.customer) {
						filters["customer"] = this.frm.doc.customer;
					}
					if (include_rejected) {
						filters["include_rejected"] = 1;
					}

					return {
						query: "erpnext.stock.doctype.packing_slip.packing_slip.get_packing_slips_to_be_delivered",
						filters: filters,
					};
				},
			});
		}
	}

	show_dialog_for_bulk_carton_packing(args) {
		args = args || {};

		let dialog_doc = {
			item_code: args.item_code,
			item_name: args.item_name,
			carton_type: args.carton_type,
			qty_per_carton: flt(args.qty_per_carton) || undefined,
			carton_qty: cint(args.carton_qty) || undefined,
			qty_to_pack: 0,
		};

		const set_qty_to_pack = () => {
			dialog_doc.qty_to_pack = flt(dialog_doc.qty_per_carton) * cint(dialog_doc.carton_qty);
			dialog.refresh();
		};

		let dialog = new frappe.ui.Dialog({
			title: __("Bulk Carton Packing"),
			doc: dialog_doc,
			fields: [
				{
					label: __("Item Code"),
					fieldtype: "Link",
					fieldname: "item_code",
					options: "Item",
					read_only: 1,
				},
				{
					label: __("Item Name"),
					fieldtype: "Data",
					fieldname: "item_name",
					read_only: 1,
				},
				{
					label: __("Carton Type"),
					fieldtype: "Link",
					fieldname: "carton_type",
					options: "Package Type",
					reqd: 1,
					read_only: args.carton_type_read_only ? 1 : 0,
					get_query: () => erpnext.queries.carton_type(dialog_doc.item_code),
					onchange: () => {
						if (!dialog_doc.item_code) {
							return;
						}
						return frappe.call({
							method: "erpnext.stock.get_item_details.get_item_packaging_details",
							args: {
								item_code: dialog_doc.item_code,
								carton_type: dialog_doc.carton_type,
								get_default: 0,
							},
							callback: (r) => {
								if (r.message) {
									dialog_doc.qty_per_carton = flt(r.message.qty_per_carton);
									set_qty_to_pack();
								}
							},
						});
					},
				},
				{
					label: __("Qty Per Carton"),
					fieldtype: "Float",
					fieldname: "qty_per_carton",
					reqd: 1,
					read_only: args.carton_type_read_only ? 1 : 0,
				},
				{
					fieldtype: "Section Break",
				},
				{
					label: __("Carton Qty"),
					fieldtype: "Int",
					fieldname: "carton_qty",
					reqd: 1,
					onchange: () => set_qty_to_pack(),
				},
				{
					label: __("Qty to Pack"),
					fieldtype: "Int",
					fieldname: "qty_to_pack",
					read_only: 1,
					onchange: () => set_qty_to_pack(),
				},
			],
			primary_action_label: __("Create Packing Slips"),
			primary_action: () => {
				let values = dialog.get_values();
				if (flt(values.qty_per_carton) <= 0) {
					frappe.msgprint(__("Please enter Qty Per Carton"));
					return;
				}
				if (cint(values.carton_qty) <= 0) {
					frappe.msgprint(__("Please enter Carton Qty"));
					return;
				}
				return frappe.run_serially([
					() => args.callback?.(values),
					() => dialog.hide(),
				]);
			},
		});

		if (args.secondary_action_label && args.secondary_action) {
			dialog.set_secondary_action_label(args.secondary_action_label);
			dialog.set_secondary_action(() => {
				return frappe.run_serially([
					() => args.secondary_action(),
					() => dialog.hide(),
				]);
			});
		}

		set_qty_to_pack();
		dialog.show();
		return dialog;
	}

	show_dialog_for_pallet_packing(args) {
		args = args || {};

		let dialog_doc = {
			item_code: args.item_code,
			item_name: args.item_name,
			carton_type: args.carton_type,
			pallet_type: args.pallet_type,
			carton_per_pallet: cint(args.carton_per_pallet) || undefined,
		};

		let dialog = new frappe.ui.Dialog({
			title: __("Pallet Packing"),
			doc: dialog_doc,
			fields: [
				{
					label: __("Item Code"),
					fieldtype: "Link",
					fieldname: "item_code",
					options: "Item",
					read_only: 1,
				},
				{
					label: __("Item Name"),
					fieldtype: "Data",
					fieldname: "item_name",
					read_only: 1,
				},
				{
					label: __("Carton Type"),
					fieldtype: "Link",
					fieldname: "carton_type",
					options: "Package Type",
					onchange: () => {
						if (!dialog_doc.item_code) {
							return;
						}
						return frappe.call({
							method: "erpnext.stock.get_item_details.get_item_packaging_details",
							args: {
								item_code: dialog_doc.item_code,
								carton_type: dialog_doc.carton_type,
								get_default: 0,
							},
							callback: (r) => {
								if (r.message) {
									dialog_doc.pallet_type = r.message.pallet_type;
									dialog_doc.carton_per_pallet = cint(r.message.carton_per_pallet);
									dialog.refresh();
								}
							},
						});
					},
				},
				{
					label: __("Pallet Type"),
					fieldtype: "Link",
					fieldname: "pallet_type",
					options: "Package Type",
				},
				{
					label: __("Carton Per Pallet"),
					fieldtype: "Int",
					fieldname: "carton_per_pallet",
					reqd: 1,
				},
			],
			primary_action_label: __("Make Packing Slip"),
			primary_action: () => {
				let values = dialog.get_values();
				if (cint(values.carton_per_pallet) <= 0) {
					frappe.msgprint(__("Please select Carton Per Pallet"));
					return;
				}
				return frappe.run_serially([
					() => args.callback?.(values),
					() => dialog.hide(),
				]);
			},
		});

		dialog.show();
		return dialog;
	}

	show_dialog_for_packing_slip_reassignment(selected_items, callback, customer) {
		let msd = new frappe.ui.form.MultiSelectDialog({
			doctype: "Packing Slip",
			date_field: "posting_date",
			primary_action_label: __("Assign"),
			initial_page_length: 50,
			setters: [
				{
					fieldname: "package_type",
					label: __("Package Type"),
					fieldtype: "Link",
					options: "Package Type",
				},
				{
					fieldname: "warehouse",
					label: __("Warehouse"),
					fieldtype: "Link",
					options: "Warehouse",
					get_query: () => erpnext.queries.warehouse(this.frm.doc),
				},
				{
					fieldname: "customer",
					label: __("Customer"),
					fieldtype: "Link",
					options: "Customer",
					depends_on: "eval:!doc.no_customer",
					get_query: () => erpnext.queries.customer(),
				},
				{
					fieldname: "no_customer",
					label: __("Without Customer"),
					fieldtype: "Check",
				},
				{
					fieldname: "show_reassigned",
					label: __("Show Reassigned Packages"),
					fieldtype: "Check",
				},
				{
					fieldname: "show_other_customers",
					label: __("Show Other Customers' Packages"),
					fieldtype: "Check",
					hidden: customer ? 0 : 1,
				},
				{
					fieldname: "hide_invalid_qty",
					label: __("Hide Invalid Qty Packages"),
					fieldtype: "Check",
				},
			],
			columns: ["package_type", "customer_name", "packed_items", "total_stock_qty", "posting_date"],
			get_query: () => {
				return {
					query: "erpnext.stock.doctype.packing_slip.packing_slip.get_packing_slips_for_reassignment",
					filters: {
						selected_items: selected_items,
						for_customer: customer,
					},
				};
			},
			action: (selections, args) => {
				if (selections.length < 1) {
					frappe.msgprint(__("Please select at least one {0}", [__("Packing Slip")]));
					return;
				}

				return frappe.run_serially([
					() => callback(selections),
					() => msd.dialog.hide(),
				]);
			},
		});
	}

	reassign_packing_slips(sales_order, packing_slips) {
		if (!sales_order || !packing_slips?.length) {
			return;
		}

		return frappe.call({
			method: "erpnext.stock.doctype.packing_slip.packing_slip.reassign_sales_order",
			args: {
				packing_slips: packing_slips,
				sales_order: sales_order,
			},
			freeze: 1,
			freeze_message: __("Reassigning..."),
			callback: () => {
				this.frm.reload_doc();
			},
		});
	}
};
