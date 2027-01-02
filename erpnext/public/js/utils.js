// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt
frappe.provide("erpnext");
frappe.provide("erpnext.utils");

$.extend(erpnext, {
	get_currency: function(company) {
		if (company)
			return frappe.get_doc(":Company", company).default_currency || frappe.boot.sysdefaults.currency;
		else
			return frappe.boot.sysdefaults.currency;
	},

	get_presentation_currency_list: () => {
		const docs = frappe.boot.docs;
		let currency_list = docs.filter(d => d.doctype === ":Currency").map(d => d.name);
		currency_list.unshift("");
		return currency_list;
	},

	toggle_naming_series: function(frm) {
		if (!frm) {
			// fallback for apps that don't pass the form yet
			frm = cur_frm; // nosemgrep: frappe-cur-frm-usage
		}

		if (frm.fields_dict.naming_series && !frm.doc.__islocal) {
			frm.toggle_display("naming_series", false);
		}
	},

	hide_company: function(frm) {
		if (!frm) {
			// fallback for apps that don't pass the form yet
			frm = cur_frm; // nosemgrep: frappe-cur-frm-usage
		}

		if (frm.fields_dict.company) {
			let companies = Object.keys(locals[":Company"] || {});
			let company_user_permissions = frappe.defaults.get_user_permissions()["Company"];

			if (companies.length === 1) {
				if (!frm.doc.company && frm.doc.docstatus == 0) {
					frm.set_value("company", companies[0]);
				}
				frm.toggle_display("company", false);
			} else if (company_user_permissions && company_user_permissions.length === 1) {
				if (!frm.doc.company && frm.doc.docstatus == 0) {
					frm.set_value("company", company_user_permissions[0].doc);
				}
				frm.toggle_display("company", false);
			} else if (erpnext.last_selected_company) {
				if (!frm.doc.company && frm.doc.docstatus == 0) {
					frm.set_value("company", erpnext.last_selected_company);
				}
			}
		}

		if (frm.fields_dict.branch) {
			let branch_user_permissions = frappe.defaults.get_user_permissions()["Branch"];
			if (branch_user_permissions && branch_user_permissions.length === 1) {
				if (!frm.doc.branch && frm.doc.docstatus == 0) {
					frm.set_value("branch", branch_user_permissions[0].doc);
				}
				frm.toggle_display("branch", false);
			}
		}
	},

	is_perpetual_inventory_enabled: function(company) {
		if (company) {
			return frappe.get_doc(":Company", company).enable_perpetual_inventory;
		}
	},

	stale_rate_allowed: () => {
		return cint(frappe.boot.sysdefaults.allow_stale);
	},

	setup_serial_no: function(frm, on_click) {
		let grid_row = frm.open_grid_row();
		if (!grid_row
			|| !grid_row.grid_form.fields_dict.serial_no
			|| grid_row.grid_form.fields_dict.serial_no.get_status() !== "Write"
		) {
			return;
		}

		let $btn = $('<button class="btn btn-sm btn-default">' + __("Add Serial No") + "</button>").appendTo(
			$("<div>").css({"margin-bottom": "5px", "margin-top": "5px"})
				.appendTo(grid_row.grid_form.fields_dict.serial_no.$wrapper),
		);

		$btn.on("click", function() {
			if (on_click) {
				on_click();
			} else {
				new erpnext.stock.SerialBatchSelector(grid_row.frm, grid_row.doc);
			}
		});
	},
});


$.extend(erpnext.utils, {
	has_report_permission: function(report_name) {
		// As the server checks before running it: the report's roles, and Report permission on its DocType
		let report = frappe.boot.user.all_reports?.[report_name];
		return Boolean(report) && frappe.model.can_get_report(report.ref_doctype);
	},

	set_party_dashboard_indicators: function(frm) {
		if (frm.doc.__onload && frm.doc.__onload.dashboard_info) {
			var company_wise_info = frm.doc.__onload.dashboard_info;
			if (company_wise_info.length > 1) {
				company_wise_info.forEach(function(info) {
					erpnext.utils.add_indicator_for_multicompany(frm, info);
				});
			} else if (company_wise_info.length === 1) {
				if ("billing_this_year" in company_wise_info[0]) {
					frm.dashboard.add_indicator(__("Annual Billing: {0}",
						[format_currency(company_wise_info[0].billing_this_year, company_wise_info[0].currency)]), "blue");
				}

				if ("total_unpaid" in company_wise_info[0]) {
					frm.dashboard.add_indicator(__("Total Unpaid: {0}",
						[format_currency(company_wise_info[0].total_unpaid, company_wise_info[0].currency)]),
					company_wise_info[0].total_unpaid ? "orange" : "green");
				}

				if (company_wise_info[0].loyalty_points) {
					frm.dashboard.add_indicator(__("Loyalty Points: {0}",
						[company_wise_info[0].loyalty_points]), "blue");
				}
			}
		}
	},

	add_indicator_for_multicompany: function(frm, info) {
		frm.dashboard.stats_area.removeClass("hidden");
		frm.dashboard.stats_area_row.addClass("flex");
		frm.dashboard.stats_area_row.css("flex-wrap", "wrap");

		var color = info.total_unpaid ? "orange" : "green";

		var indicator = $('<div class="flex-column col-xs-6">'
			+ '<div style="margin-top:10px"><h6>' + info.company + "</h6></div>"

			+ '<div class="badge-link small" style="margin-bottom:10px"><span class="indicator blue">'
			+ "Annual Billing: " + format_currency(info.billing_this_year, info.currency) + "</span></div>"

			+ '<div class="badge-link small" style="margin-bottom:10px">'
			+ '<span class="indicator ' + color + '">Total Unpaid: '
			+ format_currency(info.total_unpaid, info.currency) + "</span></div>"


			+ "</div>").appendTo(frm.dashboard.stats_area_row);

		if (info.loyalty_points) {
			$('<div class="badge-link small" style="margin-bottom:10px"><span class="indicator blue">'
			+ "Loyalty Points: " + info.loyalty_points + "</span></div>").appendTo(indicator);
		}

		return indicator;
	},

	copy_value_in_all_rows: function(doc, dt, dn, table_fieldname, fieldname) {
		var d = locals[dt][dn];
		if (d[fieldname]) {
			var cl = doc[table_fieldname] || [];
			for (var i = 0; i < cl.length; i++) {
				if (!cl[i][fieldname]) cl[i][fieldname] = d[fieldname];
			}
		}
		refresh_field(table_fieldname);
	},

	autofill_warehouse(child_table, warehouse_field, warehouse, force) {
		if ((warehouse || force) && child_table && child_table.length) {
			let doctype = child_table[0].doctype;
			$.each(child_table || [], function(i, item) {
				if (force || !item.force_default_warehouse) {
					frappe.model.set_value(doctype, item.name, warehouse_field, warehouse);
				}
			});
		}
	},

	get_terms: function(tc_name, doc, callback) {
		if (tc_name) {
			return frappe.call({
				method: "erpnext.setup.doctype.terms_and_conditions.terms_and_conditions.get_terms_and_conditions",
				args: {
					template_name: tc_name,
					doc: doc,
				},
				callback: function(r) {
					callback(r);
				},
			});
		}
	},

	get_exchange_rate: function(args) {
		if (!args.transaction_date || !args.from_currency || !args.to_currency) {
			return;
		}

		if (args.from_currency == args.to_currency) {
			args.callback?.(1.0);
			return;
		}

		return frappe.call({
			method: "erpnext.setup.utils.get_exchange_rate",
			args: {
				transaction_date: args.transaction_date,
				from_currency: args.from_currency,
				to_currency: args.to_currency,
				args: args.args,
				provider: args.provider,
			},
			callback: (r) => {
				return args.callback?.(flt(r.message));
			},
		});
	},

	make_bank_account: function(doctype, docname) {
		frappe.call({
			method: "erpnext.accounts.doctype.bank_account.bank_account.make_bank_account",
			args: {
				doctype: doctype,
				docname: docname,
			},
			freeze: true,
			callback: function(r) {
				var doclist = frappe.model.sync(r.message);
				frappe.set_route("Form", doclist[0].doctype, doclist[0].name);
			},
		});
	},

	add_dimensions: function(report_name, index) {
		let filters = frappe.query_reports[report_name].filters;

		erpnext.dimension_filters.forEach((dimension) => {
			let found = filters.some(el => el.fieldname === dimension["fieldname"]);

			if (!found) {
				filters.splice(index, 0, {
					"fieldname": dimension["fieldname"],
					"label": __(dimension["label"]),
					"fieldtype": "Link",
					"options": dimension["document_type"],
				});
			}
		});
	},

	add_additional_gl_filters: function(report_name) {
		let filters = frappe.query_reports[report_name].filters;

		(frappe.boot.additional_gl_filters || []).forEach((additional_filter) => {
			let found = filters.some(el => el.fieldname === additional_filter["fieldname"]);

			if (!found) {
				filters.push(additional_filter);
			}
		});
	},

	add_additional_selling_filters: function(report_name) {
		let filters = frappe.query_reports[report_name].filters;

		(frappe.boot.additional_selling_filters || []).forEach((additional_filter) => {
			let found = filters.some(el => el.fieldname === additional_filter["fieldname"]);

			if (!found) {
				filters.push(additional_filter);
			}
		});
	},

	add_additional_sle_filters: function(report_name) {
		let filters = frappe.query_reports[report_name].filters;

		(frappe.boot.additional_sle_filters || []).forEach((additional_filter) => {
			let found = filters.some(el => el.fieldname === additional_filter["fieldname"]);

			if (!found) {
				filters.push(additional_filter);
			}
		});
	},

	add_additional_project_filters: function(report_name) {
		let filters = frappe.query_reports[report_name].filters;

		(frappe.boot.additional_project_filters || []).forEach((additional_filter) => {
			let found = filters.some(el => el.fieldname === additional_filter["fieldname"]);

			if (!found) {
				filters.push(additional_filter);
			}
		});
	},

	make_subscription: function(doctype, docname) {
		frappe.call({
			method: "frappe.automation.doctype.auto_repeat.auto_repeat.make_auto_repeat",
			args: {
				doctype: doctype,
				docname: docname,
			},
			callback: function(r) {
				var doclist = frappe.model.sync(r.message);
				frappe.set_route("Form", doclist[0].doctype, doclist[0].name);
			},
		});
	},

	make_pricing_rule: function(doctype, docname) {
		frappe.call({
			method: "erpnext.accounts.doctype.pricing_rule.pricing_rule.make_pricing_rule",
			args: {
				doctype: doctype,
				docname: docname,
			},
			callback: function(r) {
				var doclist = frappe.model.sync(r.message);
				frappe.set_route("Form", doclist[0].doctype, doclist[0].name);
			},
		});
	},

	/**
	* Checks if the first row of a given child table is empty
	* @param child_table - Child table Doctype
	* @return {Boolean}
	**/
	first_row_is_empty: function(child_table) {
		if ($.isArray(child_table) && child_table.length > 0) {
			return !child_table[0].item_code;
		}
		return false;
	},

	/**
	* Removes the first row of a child table if it is empty
	* @param {_Frm} frm - The current form
	* @param {String} child_table_name - The child table field name
	* @return {Boolean}
	**/
	remove_empty_first_row: function(frm, child_table_name) {
		const rows = frm["doc"][child_table_name];
		if (this.first_row_is_empty(rows)) {
			frm["doc"][child_table_name] = rows.splice(1);
		}
		return rows;
	},
	get_tree_options: function(option) {
		// get valid options for tree based on user permission & locals dict
		let unscrub_option = frappe.model.unscrub(option);
		let user_permission = frappe.defaults.get_user_permissions();
		let options;

		if (user_permission && user_permission[unscrub_option]) {
			options = user_permission[unscrub_option].map(perm => perm.doc);
		} else {
			options = $.map(locals[`:${unscrub_option}`], function(c) { return c.name; }).sort();
		}

		// filter unique values, as there may be multiple user permissions for any value
		return options.filter((value, index, self) => self.indexOf(value) === index);
	},
	get_tree_default: function(option) {
		// set default for a field based on user permission
		let options = this.get_tree_options(option);
		if (options.includes(frappe.defaults.get_default(option))) {
			return frappe.defaults.get_default(option);
		} else {
			return options[0];
		}
	},
	copy_parent_value_in_all_row: function(doc, dt, dn, table_fieldname, fieldname, parent_fieldname) {
		var d = locals[dt][dn];
		if (d[fieldname]) {
			var cl = doc[table_fieldname] || [];
			for (var i = 0; i < cl.length; i++) {
				cl[i][fieldname] = doc[parent_fieldname];
			}
		}
		refresh_field(table_fieldname);
	},

	set_item_naming_series_options: function(frm) {
		frappe.model.with_doctype("Item", function() {
			var item_series = cstr(frappe.meta.get_docfield("Item", "naming_series").options).split("\n");
			if (item_series.length || item_series[0]) {
				item_series.unshift("");
			}
			frm.set_df_property("item_naming_series", "options", item_series.join("\n"));
		});
	},

	add_payment_reconciliation_button: function(party_type, page, get_values) {
		page.add_inner_button(__("Payment Reconciliation"), function() {
			var values = get_values();
			frappe.new_doc("Payment Reconciliation").then(() => {
				// set after the form opens so its triggers fetch the party's account
				let frm = frappe.views.formview["Payment Reconciliation"]?.frm;
				frm?.set_value({
					company: values.company,
					party_type: party_type,
					party: values[frappe.scrub(party_type)],
				});
			});
		});
	},

	set_item_overrides: function(frm) {
		frappe.call({
			method: "erpnext.stock.doctype.item.item.get_item_override_values",
			args: {
				args: {
					brand: frm.doc.brand,
					item_group: frm.doc.item_group,
					item_source: frm.doc.item_source,
					variant_of: frm.doc.variant_of,
				},
			},
			callback: function(r) {
				if (r.message) {
					if (frm.doc.__islocal) {
						$.each(r.message.fieldnames || [], function(i, fieldname) {
							if (frm.fields_dict[fieldname]) {
								let default_read_only = frappe.meta.get_docfield("Item", fieldname);
								default_read_only = default_read_only ? default_read_only.read_only : 0;
								frm.set_df_property(fieldname, "read_only", Object.hasOwn(r.message.values, fieldname) ? 1 : default_read_only);
							}
						});
					}

					frappe.run_serially([
						() => {
							if (frm.set_values) {
								frm.set_values(r.message.values || {});
							} else {
								frm.set_value(r.message.values || {});
							}
						},
						() => frm.layout?.refresh_section_collapse?.(),
					]);
				}
			},
		});
	},

	set_customer_overrides: function(frm) {
		frappe.call({
			method: "erpnext.selling.doctype.customer.customer.get_customer_override_values",
			args: {
				args: {
					customer_group: frm.doc.customer_group,
				},
			},
			callback: function(r) {
				if (r.message) {
					if (frm.doc.__islocal) {
						$.each(r.message.fieldnames || [], function(i, fieldname) {
							if (frm.fields_dict[fieldname]) {
								let default_read_only = frappe.meta.get_docfield("Customer", fieldname);
								default_read_only = default_read_only ? default_read_only.read_only : 0;
								frm.set_df_property(fieldname, "read_only", Object.hasOwn(r.message.values, fieldname) ? 1 : default_read_only);
							}
						});
					}

					frappe.run_serially([
						() => {
							if (frm.set_values) {
								frm.set_values(r.message.values || {});
							} else {
								frm.set_value(r.message.values || {});
							}
						},
						() => frm.layout?.refresh_section_collapse?.(),
					]);
				}
			},
		});
	},

	setup_remove_zero_qty_rows(frm, qty_fields) {
		if (!qty_fields || !qty_fields.length) {
			qty_fields = "qty";
		}
		if (!Array.isArray(qty_fields)) {
			qty_fields = [qty_fields];
		}

		if (frm.doc.docstatus === 0) {
			frm.fields_dict.items.grid.add_custom_button(__("Remove 0 Qty Rows"), function() {
				let actions = [];
				for (let d of frm.doc.items || []) {
					let qtys = qty_fields.map(f => flt(d[f], precision("qty", d)));
					if (!qtys.some(Boolean)) {
						actions.push(() => frm.fields_dict.items.grid.get_row(d.name).remove());
					}
				}

				return frappe.run_serially(actions);
			});
		}
	},

	setup_round_up_qty_button(frm, callback) {
		if (frm.doc.docstatus === 0) {
			frm.fields_dict.items.grid.add_custom_button(__("Round Up Qty"), () => {
				for (let d of frm.doc.items || []) {
					d.qty = Math.ceil(flt(d.qty, precision("qty", d)));
				}

				callback();
				frm.dirty();
			});
		}
	},

	show_progress_for_qty(args) {
		let bars = [];
		let added_min = 0;

		let description = args.description || [];
		if (typeof description == "string") {
			description = [description];
		}

		let total_qty = flt(args.total_qty) || 0;
		if (!total_qty) {
			return "";
		}

		for (let d of args.progress_bars) {
			let title = d.title || "";

			let completed_qty = flt(d.completed_qty) || 0;
			if (completed_qty <= 0 && !d.add_min_width) {
				continue;
			}

			if (!d.description_only) {
				let bar_width = flt(completed_qty / total_qty * 100, 2);
				bar_width -= added_min;
				added_min = 0;

				bar_width = Math.max(bar_width, 0);
				if (bar_width == 0 && d.add_min_width) {
					added_min += flt(d.add_min_width);
					bar_width += flt(d.add_min_width);
				}

				bars.push({
					"title": strip_html(title),
					"bar_width": bar_width,
					"width": bar_width + "%",
					"progress_class": d.progress_class || "progress-bar-success",
				});
			}

			if (title) {
				description.push(title);
			}
		}

		if (args.frm) {
			args.frm.dashboard.add_progress(args.title || "Progress", bars, description.join("<br>"));
		} else if (args.as_html) {
			let html_progress_bars = [];
			for (let d of bars) {
				html_progress_bars.push(`
					<div class="progress-bar ${d.progress_class}" role="progressbar"
						aria-valuenow="${d.bar_width}" aria-valuemin="0" aria-valuemax="100"
						title="${d.title}"
						style="width: ${d.width};">
					</div>
				`);
			}
			return `
				<div class="progress">
					${html_progress_bars.join("")}
				</div>
			`;
		}
	},

	format_vehicle_id: function(frm, fieldname) {
		let value = frm.doc[fieldname];
		if (value) {
			value = erpnext.utils.get_formatted_vehicle_id(value);
			frm.doc[fieldname] = value;
			frm.refresh_field(fieldname);
		}
	},

	get_formatted_vehicle_id(value) {
		return cstr(value).replace(/\s+/g, "").toUpperCase();
	},

	get_vehicle_make_model: function(item_code, callback) {
		return frappe.call({
			method: "erpnext.vehicles.doctype.vehicle.vehicle.get_vehicle_make_model",
			args: {
				item_code: item_code,
			},
			callback: (r) => {
				callback?.(r);
			},
		});
	},

	validate_duplicate_vehicle: function(doc, fieldname) {
		let value = doc[fieldname];
		if (value) {
			return frappe.call({
				method: "erpnext.vehicles.doctype.vehicle.vehicle.validate_duplicate_vehicle",
				args: {
					fieldname: fieldname,
					value: value,
					exclude: doc.__islocal ? null : doc.name,
				},
			});
		}
	},

	get_license_plate_with_prefix(plate_region, license_plate, callback) {
		if (plate_region) {
			return frappe.call({
				method: "erpnext.vehicles.doctype.vehicle_plate_region.vehicle_plate_region.get_license_plate_with_prefix",
				args: {
					vehicle_plate_region: plate_region,
					license_plate: license_plate || "",
				},
				callback: (r) => {
					callback?.(r.message);
				},
			});
		}
	},

	make_vehicle_odometer_log(args) {
		args = args || {};

		if (!args.vehicle) {
			return;
		}

		let dialog = new frappe.ui.Dialog({
			title: __("Vehicle Odometer Log"),
			fields: [
				{"fieldtype": "Int", "label": __("New Odometer Reading"), "fieldname": "new_odometer", "reqd": 1},
				{"fieldtype": "Int", "label": __("Previous Odometer Reading"), "fieldname": "previous_odometer",
					"default": cint(args.previous_odometer), "read_only": 1},
				{"fieldtype": "Date", "label": __("Reading Date"), "fieldname": "date", "default": "Today"},

				{"fieldtype": "Section Break"},
				{"fieldtype": "Link", "label": __("Vehicle"), "fieldname": "vehicle",
					"default": args.vehicle, "read_only": 1, "options": "Vehicle"},
				{"fieldtype": "Data", "label": __("Vehicle Item Name"), "fieldname": "item_name",
					"default": args.item_name, "read_only": 1},
				{"fieldtype": "Data", "label": __("License Plate"), "fieldname": "license_plate",
					"default": args.license_plate, "read_only": 1},
				{"fieldtype": "Data", "label": __("Chassis No"), "fieldname": "chassis_no",
					"default": args.chassis_no, "read_only": 1},
			],
		});

		dialog.set_primary_action(__("Submit"), () => {
			let values = dialog.get_values();
			return frappe.call({
				method: "erpnext.vehicles.doctype.vehicle_log.vehicle_log.make_odometer_log",
				args: {
					"vehicle": args.vehicle,
					"odometer": cint(values.new_odometer),
					"date": values.date,
					"project": args.project,
					"reference_type": args.reference_type,
					"reference_name": args.reference_name,
				},
				callback: function(r) {
					if (!r.exc) {
						dialog.hide();
						args.callback && args.callback(cint(r.message));
					}
				},
			});
		});

		dialog.show();
	},

	make_vehicle_customer_log(args) {
		args = args || {};

		if (!args.vehicle) {
			return;
		}

		let dialog = new frappe.ui.Dialog({
			title: __("Vehicle Customer Log"),
			fields: [
				{
					"label": __("New Customer"),
					"fieldname": "new_customer",
					"reqd": 1,
					"fieldtype": "Link",
					"options": "Customer",
					"onchange": () => {
						let customer = dialog.get_value("new_customer");
						if (customer) {
							frappe.db.get_value("Customer", customer, ["customer_name"], (r) => {
								if (r) {
									dialog.set_value("new_customer_name", r.customer_name);
								}
							});
						} else {
							dialog.set_value("new_customer_name", null);
						}
					},
				},
				{"fieldtype": "Data", "label": __("New Customer Name"), "fieldname": "new_customer_name", "read_only": 1},

				{"fieldtype": "Section Break"},
				{"fieldtype": "Link", "label": __("Vehicle"), "fieldname": "vehicle",
					"default": args.vehicle, "read_only": 1, "options": "Vehicle"},
				{"fieldtype": "Data", "label": __("Vehicle Item Name"), "fieldname": "item_name",
					"default": args.item_name, "read_only": 1},
				{"fieldtype": "Data", "label": __("License Plate"), "fieldname": "license_plate",
					"default": args.license_plate, "read_only": 1},
				{"fieldtype": "Data", "label": __("Chassis No"), "fieldname": "chassis_no",
					"default": args.chassis_no, "read_only": 1},
			],
		});

		dialog.set_primary_action(__("Submit"), () => {
			let values = dialog.get_values();
			return frappe.call({
				method: "erpnext.vehicles.doctype.vehicle_log.vehicle_log.make_customer_log",
				args: {
					"vehicle": args.vehicle,
					"customer": values.new_customer,
					"project": args.project,
					"reference_type": args.reference_type,
					"reference_name": args.reference_name,
				},
				callback: function(r) {
					if (!r.exc) {
						dialog.hide();
						args.callback && args.callback();
					}
				},
			});
		});

		dialog.show();
	},

	setup_rate_amount_formatter(doctype, fieldname, show_free_label = false) {
		let df = frappe.meta.get_docfield(doctype, fieldname);
		if (df) {
			erpnext.utils.set_rate_amount_formatter(df, show_free_label);
		}
	},

	set_rate_amount_formatter(df, show_free_label = false) {
		df.formatter = (value, df, options, doc) => {
			options = options || {};
			options.css = {};

			let item_code = doc?.item_code;
			let qty = flt(doc?.qty);
			let rate_or_amount = flt(doc[df.fieldname]);
			let is_free_item = cint(doc?.is_free_item);

			if (is_free_item) {
				options.css["color"] = "var(--green-800)";
				if (show_free_label && rate_or_amount == 0) {
					return frappe.format(__("Free"), null, options, doc, true);
				}
			} else if (item_code && qty) {
				if (rate_or_amount == 0) {
					options.css["color"] = "var(--red-500)";
				}
			}

			return frappe.format(value, df, options, doc, true);
		};
	},

	setup_projected_qty_formatter(doctype, fieldname, item_code_field = null, qty_field = null) {
		let df = frappe.meta.get_docfield(doctype, fieldname);
		if (df) {
			erpnext.utils.set_projected_qty_link_formatter(df, item_code_field, qty_field);
		}
	},

	set_projected_qty_link_formatter(df, item_code_field = null, qty_field = null) {
		item_code_field = item_code_field || "item_code";
		qty_field = qty_field || "stock_qty";

		df.formatter = (value, df, options, doc) => {
			options = options || {};
			options.css = {};

			let item_code = doc?.[item_code_field];
			let qty = flt(doc?.[qty_field]);

			if (item_code) {
				let filters = {item_code: item_code, ...erpnext.utils.get_availability_report_filters(doc)};

				let query_string = Object.entries(filters)
					.map(([key, value]) => `${key}=${encodeURIComponent(value)}`)
					.join("&");
				options.link_href = `/app/query-report/Stock Projected Qty?${query_string}`;
				options.link_target = "_blank";

				let is_stock_item = frappe.meta.has_field(df.parent, "is_stock_item") ? cint(doc.is_stock_item) : true;
				if (is_stock_item && qty && qty > flt(doc[df.fieldname])) {
					options.css["color"] = "var(--red-500)";
				}
			}
			return frappe.format(value, df, options, doc, true);
		};
	},

	// Offered by Stock Projected Qty's document filter: their controllers define get_stock_availability_context.
	// Other apps add theirs from their own scripts.
	stock_availability_doctypes: ["Quotation", "Sales Order", "Delivery Note", "Sales Invoice", "Work Order"],

	get_availability_report_filters(row) {
		let filters = {};
		let parent_doc = row?.parenttype ? erpnext.utils.get_parent_doc(row) : row;
		if (!parent_doc?.doctype) {
			return filters;
		}

		filters.reference_doctype = parent_doc.doctype;
		if (!parent_doc.__islocal) {
			filters.reference_name = parent_doc.name;
		} else {
			let customer = parent_doc.quotation_to === "Customer" ? parent_doc.party_name : parent_doc.customer;
			if (customer) {
				filters.for_customer = customer;
			}
		}
		return filters;
	},

	setup_last_billed_rate_formatter(doctype, fieldname) {
		let df = frappe.meta.get_docfield(doctype, fieldname);
		if (df) {
			erpnext.utils.set_item_sales_detail_link_formatter(df, 2, true);
		}
	},

	setup_in_transit_qty_formatter(doctype, fieldname) {
		let df = frappe.meta.get_docfield(doctype, fieldname);
		if (df) {
			erpnext.utils.set_in_transit_qty_link_formatter(df);
		}
	},

	setup_avg_monthly_sales_formatter(doctype, fieldname) {
		let df = frappe.meta.get_docfield(doctype, fieldname);
		if (df) {
			erpnext.utils.set_item_sales_detail_link_formatter(df, 1, false);
		}
	},

	get_parent_doc(doc) {
		if (doc?.parenttype && doc?.parent) {
			return frappe.get_doc(doc.parenttype, doc.parent);
		}
	},

	set_item_sales_detail_link_formatter(df, years, filter_customer) {
		years = years || 1;
		df.formatter = (value, df, options, doc) => {
			let formatted_value = frappe.format(value, df, options, doc, true);

			const parent_doc = erpnext.utils.get_parent_doc(doc);
			const company = parent_doc?.company;
			const customer = filter_customer ? parent_doc?.customer : null;
			if (doc?.item_code && company && (customer || !filter_customer)) {
				const today = frappe.datetime.get_today();
				const from_date = moment(today).subtract(years, "years").format("YYYY-MM-DD");

				const params = {
					company: company,
					item_code: doc.item_code,
					from_date: from_date,
					to_date: today,
					doctype: "Sales Invoice",
					qty_field: "Stock Qty",
					group_by_1: "",
					group_by_2: "",
					group_by_3: "",
					group_same_items: 0,
				};

				if (customer) {
					params["customer"] = customer;
				}

				const query_string = Object.entries(params)
					.map(([key, val]) => `${key}=${encodeURIComponent(val)}`)
					.join("&");

				const link = `/app/query-report/Sales Details?${query_string}`;

				return `<a href="${link}" target="_blank">${formatted_value}</a>`;
			}

			return formatted_value;
		};
	},

	set_in_transit_qty_link_formatter(df) {
		df.formatter = (value, df, options, doc) => {
			let formatted_value = frappe.format(value, df, options, doc, true);

			const company = erpnext.utils.get_parent_doc(doc)?.company;
			if (doc?.item_code && company) {
				const item_code = doc.item_code;

				const link = `/app/query-report/Purchase Items To Be Received?item_code=${encodeURIComponent(item_code)}&company=${encodeURIComponent(company)}`;

				return `<a href="${link}" target="_blank">${formatted_value}</a>`;
			}

			return formatted_value;
		};
	},

	banking_amount_formatter(value, df, options, doc, color_if_set = null, color_if_zero = null) {
		options = options || {};
		options.css = {};

		let amount = flt(value, 2);

		if (!amount && color_if_zero) {
			options.css["color"] = color_if_zero;
		}

		if (color_if_set) {
			if (amount) {
				options.css["color"] = color_if_set;
			}
		} else {
			if (amount > 0) {
				options.css["color"] = "var(--green-800)";
			} else if (amount < 0) {
				options.css["color"] = "var(--red-700)";
			}
		}
		return frappe.format(value, df, options, doc, true);
	},

	get_payment_mode_account(frm, mode_of_payment, callback, direction) {
		if (!frm.doc.company) {
			frappe.throw({message: __("Please select a Company first."), title: __("Mandatory")});
		}

		if (!mode_of_payment) {
			return;
		}

		let pos_profile = frm.doc.pos_profile;
		if (frappe.meta.has_field(frm.doctype, "is_pos") && !frm.doc.is_pos) {
			pos_profile = null;
		}

		return frappe.call({
			method: "erpnext.accounts.doctype.mode_of_payment.mode_of_payment.get_mode_of_payment_account",
			args: {
				"mode_of_payment": mode_of_payment,
				"company": frm.doc.company,
				"pos_profile": pos_profile,
				"direction": direction || "incoming",
			},
			callback: function(r) {
				if (!r.exc) {
					callback(r.message);
				}
			},
		});
	},

	add_service_template_row(frm, service_template, check_duplicate) {
		if (!service_template) {
			return;
		}

		if (check_duplicate) {
			let existing_rows = (frm.doc.service_templates || []).filter(d => d.service_template == service_template);
			let existing_row = existing_rows.length ? existing_rows[0] : null;

			if (existing_row) {
				frappe.msgprint(__("Service Template {0}: {1} is already selected",
					[service_template, existing_row.service_template_name]));
				return;
			}
		}

		let new_row = frm.add_child("service_templates");
		frm.refresh_field("service_templates");
		return frappe.model.set_value(new_row.doctype, new_row.name, "service_template", service_template);
	},

	show_item_list_picker(frm) {
		let msd = new frappe.ui.form.MultiSelectDialog({
			doctype: "Item",
			target: frm,
			setters: [
				{
					label: __("Item Group"),
					fieldname: "item_group",
					fieldtype: "Link",
					options: "Item Group",
				},
				{
					label: __("Brand"),
					fieldname: "brand",
					fieldtype: "Link",
					options: "Brand",
				},
				{
					label: __("Default Supplier"),
					fieldname: "default_supplier",
					fieldtype: "Link",
					options: "Supplier",
				},
			],
			columns: ["item_name", "item_group", "brand", "default_supplier"],
			name_label: __("Item Code"),
			get_query: () => {
				return {
					filters: {
						disabled: 0,
						has_variants: 0,
					},
				};
			},
			initial_page_length: 500,
			action: (selections) => {
				if (selections.length === 0) {
					frappe.msgprint(__("Please check mark to select {0}", [__("Item")]));
					return;
				}

				frappe.call({
					method: "erpnext.controllers.transaction_controller.add_multiple_items",
					args: {
						item_codes: selections,
						target_doc: frm.doc,
					},
					freeze: 1,
					freeze_message: __("Adding selected Items"),
					callback: (r) => {
						if (!r.exc) {
							frappe.model.sync(r.message);
							frm.dirty();
							frm.refresh_fields();
							msd.dialog.hide();
						}
					},
				});
			},
		});
	},

	get_multilple_bin_details(frm, item_codes, warehouse, callback, customer = null) {
		if (!item_codes || !item_codes.length) {
			return;
		}

		return frappe.call({
			method: "erpnext.stock.get_item_details.get_multilple_bin_details",
			args: {
				item_codes: item_codes,
				warehouse: warehouse || "",
				doctype: frm.doctype,
				customer: customer,
			},
			callback: (r) => {
				if (r.message) {
					callback?.(r);
				}
			},
		});
	},
});

erpnext.utils.select_alternate_items = function(opts) {
	const frm = opts.frm;
	const warehouse_field = opts.warehouse_field || "warehouse";
	const item_code_field = opts.item_field || opts.item_code_field || "item_code";
	const item_name_field = opts.item_name_field || "item_name";
	let qty_field = opts.qty_field || (frm.doctype === "Work Order" ? "required_qty" : "qty");

	this.data = [];
	const dialog = new frappe.ui.Dialog({
		title: __("Select Alternate Item"),
		size: "extra-large",
		fields: [
			{
				label: __("Items"),
				fieldname: "alternative_items",
				fieldtype: "Table",
				cannot_add_rows: true,
				in_place_edit: true,
				data: this.data,
				get_data: () => {
					return this.data;
				},
				fields: [
					{
						fieldtype: "Link",
						fieldname: "item_code",
						options: "Item",
						in_list_view: 1,
						columns: 2,
						read_only: 1,
						bold: 1,
						label: __("Original Item"),
					},
					{
						fieldtype: "Data",
						fieldname: "item_name",
						in_list_view: 1,
						columns: 2,
						read_only: 1,
						label: __("Original Item Name"),
					},
					{
						fieldtype: "Link",
						fieldname: "alternate_item",
						options: "Item",
						in_list_view: 1,
						label: __("Alternate Item"),
						onchange: function() {
							const alternate_item = this.grid_row.doc.alternate_item;
							const stock_item = alternate_item || this.grid_row.doc.item_code;
							const warehouse = this.grid_row.doc.warehouse;
							if (stock_item && warehouse) {
								frappe.call({
									method: "erpnext.stock.utils.get_latest_stock_qty",
									args: {
										item_code: stock_item,
										warehouse: warehouse,
									},
									callback: (r) => {
										this.grid_row.doc.actual_qty = r.message || 0;
										dialog.refresh();
									},
								});
							}

							if (alternate_item) {
								frappe.db.get_value("Item", alternate_item, "item_name", (r) => {
									if (r) {
										this.grid_row.doc.alternate_item_name = r.item_name || "";
									} else {
										this.grid_row.doc.alternate_item_name = "";
									}
									dialog.refresh();
								});
							} else {
								this.grid_row.doc.alternate_item_name = "";
								dialog.refresh();
							}
						},
						get_query: (e) => {
							return {
								query: "erpnext.stock.doctype.item_alternative.item_alternative.alternative_item_query",
								filters: {
									item_code: e.item_code,
								},
							};
						},
					},
					{
						fieldtype: "Data",
						fieldname: "alternate_item_name",
						in_list_view: 1,
						columns: 2,
						read_only: 1,
						label: __("Alternate Item Name"),
					},
					{
						fieldtype: "Link",
						fieldname: "warehouse",
						options: "Warehouse",
						read_only: 1,
						label: __("Warehouse"),
					},
					{
						fieldtype: "Float",
						fieldname: "actual_qty",
						default: 0,
						read_only: 1,
						in_list_view: 1,
						columns: 2,
						label: __("In Stock"),
					},
					{
						fieldtype: "Data",
						fieldname: "docname",
						hidden: 1,
					},
				],
			},
		],
		primary_action: function() {
			const args = this.get_values()["alternative_items"];
			const alternative_items = args.filter(d => d.alternate_item && d.item_code != d.alternate_item);

			for (const d of alternative_items) {
				let row = frappe.get_doc(opts.child_doctype, d.docname);
				let qty = row[qty_field];
				row[item_code_field] = d.alternate_item;

				frappe.model.set_value(row.doctype, row.name, item_name_field, d.alternate_item_name);
				frm.script_manager.trigger(item_code_field, row.doctype, row.name).then(() => {
					if (qty != null) {
						frappe.model.set_value(row.doctype, row.name, qty_field, flt(qty));
					}

					if (opts.original_item_field) {
						frappe.model.set_value(row.doctype, row.name, opts.original_item_field, d.item_code);
					}
				});
			}

			frm.refresh_field(opts.child_docname);
			dialog.hide();
		},
		primary_action_label: __("Update"),
	});

	for (const d of frm.doc[opts.child_docname] || []) {
		if (!opts.condition || opts.condition(d)) {
			dialog.fields_dict.alternative_items.df.data.push({
				"docname": d.name,
				"item_code": d[item_code_field],
				"item_name": d[item_name_field],
				"warehouse": d[warehouse_field],
				"actual_qty": d.actual_qty,
				"disable_item_formatter": 1,
			});
		}
	}

	this.data = dialog.fields_dict.alternative_items.df.data;
	dialog.fields_dict.alternative_items.grid.refresh();
	dialog.show();
};

erpnext.utils.update_child_items = function(opts) {
	const frm = opts.frm;
	const cannot_add_row = (typeof opts.cannot_add_row === "undefined") ? true : opts.cannot_add_row;

	this.data = [];

	const fields = [
		{
			label: __("Item Code"),
			fieldname: "item_code",
			fieldtype: "Link",
			options: "Item",
			in_list_view: 1,
			reqd: 1,
			read_only_depends_on: "docname",
			columns: 2,
			get_query: () => {
				let filters = {};
				if (["Quotation", "Sales Order"].includes(frm.doc.doctype)) {
					filters["is_sales_item"] = 1;
				} else if (frm.doc.doctype == "Purchase Order") {
					filters["is_purchase_item"] = 1;
				}
				return erpnext.queries.item(filters);
			},
			onchange: function() {
				let row = this.doc;
				if (row.item_code) {
					frm.cscript.get_item_details(row, (r) => {
						if (r.message) {
							row.item_name = r.message.item_name;
							row.uom = r.message.uom;

							row.price_list_rate = flt(r.message.price_list_rate);
							row.rate = row.price_list_rate;

							if (r.message.margin_type && r.message.margin_rate_or_amount) {
								let margin_value = r.message.margin_type == "Amount"
									? flt(r.message.margin_rate_or_amount)
									: row.price_list_rate * flt(r.message.margin_rate_or_amount) / 100;
								row.rate = row.price_list_rate + margin_value;
							}

							row.discount_percentage = flt(r.message.discount_percentage);
							row.rate = flt(row.rate * (1 - row.discount_percentage / 100.0));

							dialog.fields_dict.data.grid.refresh();
						}
					});
				}
			},
		},
		{
			label: __("Item Name"),
			fieldname: "item_name",
			fieldtype: "Data",
			in_list_view: 1,
			read_only_depends_on: "docname",
			columns: 3,
		},
		{
			label: __("Qty"),
			fieldname: "qty",
			fieldtype: "Float",
			default: 0,
			in_list_view: 1,
			columns: 1,
			reqd: 1,
		},
		{
			label: __("UOM"),
			fieldname: "uom",
			fieldtype: "Link",
			options: "UOM",
			read_only: 1,
			in_list_view: 1,
			columns: 1,
		},
		{
			label: __("List Rate"),
			fieldname: "price_list_rate",
			fieldtype: "Currency",
			default: 0,
			read_only: 1,
			in_list_view: 1,
			columns: 1,
		},
		{
			label: __("Discount (%)"),
			fieldname: "discount_percentage",
			fieldtype: "Percent",
			default: 0,
			in_list_view: 1,
			columns: 1,
			onchange: function() {
				let row = this.doc;
				if (row.price_list_rate) {
					let discount_amount = flt(row.price_list_rate) * flt(row.discount_percentage) / 100;
					row.discount_percentage = discount_amount / flt(row.price_list_rate) * 100;
					row.rate = row.price_list_rate - discount_amount;
				} else {
					row.discount_percentage = 0;
				}

				dialog.fields_dict.data.grid.refresh();
			},
		},
		{
			label: __("Rate"),
			fieldname: "rate",
			fieldtype: "Currency",
			default: 0,
			in_list_view: 1,
			columns: 1,
			reqd: 1,
			onchange: function() {
				let row = this.doc;
				if (row.price_list_rate && flt(row.rate) < flt(row.price_list_rate)) {
					let discount_amount = flt(row.price_list_rate) - flt(row.rate);
					row.discount_percentage = discount_amount / flt(row.price_list_rate) * 100;
				} else {
					row.discount_percentage = 0;
				}

				dialog.fields_dict.data.grid.refresh();
			},
		},
		{
			fieldname: "docname",
			fieldtype: "Data",
			read_only: 1,
			hidden: 1,
		},
		{
			fieldname: "disable_item_formatter",
			fieldtype: "Check",
			read_only: 1,
			hidden: 1,
			default: 1,
		},
	];

	const dialog = new frappe.ui.Dialog({
		title: __("Update Items"),
		size: "extra-large",
		fields: [
			{
				fieldname: "data",
				fieldtype: "Table",
				label: "Items",
				cannot_add_rows: cannot_add_row,
				// in_place_edit: true,
				reqd: 1,
				data: this.data,
				get_data: () => {
					return this.data;
				},
				fields: fields,
			},
		],
		primary_action: function() {
			const data = this.get_values()["data"];
			frappe.call({
				method: "erpnext.controllers.transaction_controller.update_child_items",
				freeze: true,
				args: {
					"parent_doctype": frm.doc.doctype,
					"parent_name": frm.doc.name,
					"data": data,
				},
				callback: () => {
					dialog.hide();
					frm.reload_doc();
				},
			});
		},
		primary_action_label: __("Update"),
	});

	$(dialog.wrapper).on("grid-row-render", function(e, grid_row) {
		grid_row.row.toggleClass("highlight", Boolean(grid_row.doc && !grid_row.doc.docname));
	});

	for (let d of frm.doc.items || []) {
		dialog.fields_dict.data.df.data.push({
			"docname": d.name,
			"name": d.name,
			"item_code": d.item_code,
			"item_name": d.item_name,
			"qty": d.qty,
			"uom": d.uom,
			"price_list_rate": flt(d.price_list_rate),
			"discount_percentage": flt(d.discount_percentage),
			"rate": flt(d.rate),
			"disable_item_formatter": 1,
		});
		this.data = dialog.fields_dict.data.df.data;
		dialog.fields_dict.data.grid.refresh();
	}

	dialog.show();
};

erpnext.utils.map_current_doc = function(opts) {
	const frm = opts.frm || opts.target;

	if (opts.get_query_filters) {
		opts.get_query = function() {
			return {filters: opts.get_query_filters};
		};
	}
	const _map = function() {
		// remove first item row if empty
		if ($.isArray(frm.doc.items) && frm.doc.items.length > 0 && !frm.doc.items[0].item_code) {
			frm.doc.items = frm.doc.items.splice(1);
		}

		// Mapping a source again adds only what's left: say so when nothing is
		let rows_before = (frm.doc.items || []).length;

		return frappe.call({
			// Sometimes we hit the limit for URL length of a GET request
			// as we send the full target_doc. Hence this is a POST request.
			type: "POST",
			method: "frappe.model.mapper.map_docs",
			args: {
				"method": opts.method,
				"source_names": opts.source_name,
				"target_doc": frm.doc,
				"args": opts.args,
				"method_supports_list": opts.method_supports_list ? 1 : 0,
			},
			freeze: 1,
			callback: function(r) {
				if (!r.exc) {
					frappe.model.sync(r.message);
					frm.dirty();
					frm.refresh_fields();
					if ((frm.doc.items || []).length == rows_before) {
						show_nothing_mapped_alert();
					}
				}
			},
		});
	};
	// Nothing new came in: either the rows are already in this document or nothing is left to get
	const show_nothing_mapped_alert = function() {
		let items_doctype = frappe.meta.get_docfield(frm.doctype, "items")?.options;
		let link_field = items_doctype && frappe.meta.get_docfields(items_doctype).find(
			(df) => df.fieldtype == "Link" && df.options == opts.source_doctype,
		)?.fieldname;
		let already_added = link_field
			&& (frm.doc.items || []).some((d) => opts.source_name.includes(d[link_field]));

		frappe.show_alert({
			message: already_added
				? __("These items are already in this {0}", [__(frm.doctype)])
				: __("No more items to get"),
			indicator: "orange",
		});
	};
	if (opts.source_doctype) {
		const d = new frappe.ui.form.MultiSelectDialog({
			doctype: opts.source_doctype,
			target: opts.target,
			date_field: opts.date_field || undefined,
			setters: opts.setters,
			columns: opts.columns,
			get_query: opts.get_query,
			name_label: opts.name_label,
			initial_page_length: opts.initial_page_length,
			action: function(selections, args) {
				let values = selections;
				if (values.length === 0) {
					frappe.msgprint(__("Please select {0}", [__(opts.source_doctype)]));
					return;
				}
				opts.source_name = values;
				if (opts.setters_as_args) {
					// The dialog's filters also tell the mapper which rows to map
					let setter_names = Array.isArray(opts.setters)
						? opts.setters.map((df) => df.fieldname)
						: Object.keys(opts.setters);
					opts.args = Object.assign({}, opts.args);
					for (let fieldname of setter_names) {
						opts.args[fieldname] = args[fieldname];
					}
				}
				opts.setters = args;
				d.dialog.hide();
				_map();
			},
		});
	} else if (opts.source_name) {
		opts.source_name = [opts.source_name];
		_map();
	}
};

erpnext.utils.has_valuation_read_permission = function() {
	let allowed_role = frappe.defaults.get_default("restrict_stock_valuation_to_role");
	return !allowed_role || frappe.user.has_role(allowed_role);
};

erpnext.utils.query_report_local_refresh = function() {
	const datatable = frappe.query_report?.datatable;
	if (datatable) {
		const datamanager = datatable.datamanager;
		datamanager.rowCount = 0;
		datamanager.columns = [];
		datamanager.rows = [];

		datamanager.prepareColumns();
		[datamanager.rows, datamanager.flatData] = datamanager.prepareRows(datamanager.data);
		datamanager.prepareTreeRows();
		datamanager.prepareRowView();
		datamanager.prepareNumericColumns();

		datatable.bodyRenderer.render();
	}
};

frappe.form.link_formatters["Item"] = function(value, doc) {
	if (
		doc
		&& doc.item_name
		&& doc.item_name !== value
		&& !doc.disable_item_formatter
	) {
		return value ? value + ": " + doc.item_name : doc.item_name;
	} else {
		return value;
	}
};

frappe.form.link_formatters["Employee"] = function(value, doc) {
	var employee_name = doc.employee_name || (doc.party_type === "Employee" && doc.party_name);
	if (doc && employee_name && employee_name !== value && !doc.disable_party_name_formatter) {
		return value ? value + ": " + employee_name : employee_name;
	} else {
		return value;
	}
};

frappe.form.link_formatters["Customer"] = function(value, doc) {
	if (doc && doc.party_type === "Customer" && doc.party_name && doc.party_name !== value && !doc.disable_party_name_formatter) {
		return value ? value + ": " + doc.party_name : doc.party_name;
	} else {
		return value;
	}
};

frappe.form.link_formatters["Supplier"] = function(value, doc) {
	if (doc && doc.party_type === "Supplier" && doc.party_name && doc.party_name !== value && !doc.disable_party_name_formatter) {
		return value ? value + ": " + doc.party_name : doc.party_name;
	} else {
		return value;
	}
};

frappe.form.global_formatters.push(function(value, df, options, doc) {
	if (df && doc) {
		if (["alt_uom_qty", "alt_uom_size", "alt_uom_size_std"].includes(df.fieldname) && doc.alt_uom) {
			return cstr(value) + " " + cstr(doc.alt_uom);
		}

		if (["alt_uom_rate", "base_alt_uom_rate"].includes(df.fieldname) && doc.alt_uom) {
			return cstr(value) + "/" + cstr(doc.alt_uom);
		}
	}
});

// add description on posting time
$(document).on("app_ready", function() {
	if (!frappe.datetime.is_timezone_same()) {
		$.each(["Stock Reconciliation", "Stock Entry", "Stock Ledger Entry",
			"Delivery Note", "Purchase Receipt", "Sales Invoice"], function(i, d) {
			frappe.ui.form.on(d, "onload", function(frm) {
				frm.set_df_property("posting_time", "description",
					frappe.sys_defaults.time_zone);
			});
		});
	}
});
