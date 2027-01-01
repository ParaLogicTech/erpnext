// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

erpnext.update_item_args_for_pricing_hooks = [];

erpnext.TransactionController = class TransactionController extends erpnext.taxes_and_totals {
	setup() {
		frappe.flags.hide_serial_batch_dialog = true;
		super.setup();

		this.frm.email_field = "contact_email";
		this.frm.email_cc_field = "contact_email_cc";

		erpnext.utils.setup_rate_amount_formatter(this.frm.doc.doctype + " Item", "rate", true);
		erpnext.utils.setup_rate_amount_formatter(this.frm.doc.doctype + " Item", "amount");

		erpnext.setup_applies_to_fields(this.frm);

		frappe.ui.form.on(this.frm.doctype + " Item", "rate", function(frm, cdt, cdn) {
			let item = frappe.get_doc(cdt, cdn);
			frm.cscript.set_item_rate(item);
			frm.cscript.calculate_taxes_and_totals();
		});

		frappe.ui.form.on(this.frm.doctype + " Item", "alt_uom_rate", function(frm, cdt, cdn) {
			let item = frappe.get_doc(cdt, cdn);
			frappe.model.set_value(cdt, cdn, "rate", flt(item.alt_uom_rate) * flt(item.alt_uom_size || 1));
		});

		frappe.ui.form.on(this.frm.doctype + " Item", "amount", function(frm, cdt, cdn) {
			var item = frappe.get_doc(cdt, cdn);

			item.amount = flt(item.amount, precision("amount", item));
			if (flt(item.qty)) {
				frappe.model.set_value(cdt, cdn, "rate", item.amount / flt(item.qty));
			} else {
				frappe.model.set_value(cdt, cdn, "rate", item.amount);
			}
		});

		frappe.ui.form.on(this.frm.doctype + " Item", "amount_before_discount", function(frm, cdt, cdn) {
			var item = frappe.get_doc(cdt, cdn);
			var margin_df = frappe.meta.get_docfield(cdt, "margin_type");

			if (margin_df) {
				item.margin_rate_or_amount = 0;
			}

			item.amount_before_discount = flt(item.amount_before_discount, precision("amount_before_discount", item));
			if (flt(item.qty)) {
				item.price_list_rate = item.amount_before_discount / flt(item.qty);
			} else {
				item.price_list_rate = item.amount_before_discount;
			}

			frappe.model.trigger("price_list_rate", item.price_list_rate, item);
		});

		frappe.ui.form.on(this.frm.doctype + " Item", "total_discount", function(frm, cdt, cdn) {
			var item = frappe.get_doc(cdt, cdn);

			item.total_discount = flt(item.total_discount, precision("total_discount", item));
			if (flt(item.qty)) {
				frappe.model.set_value(cdt, cdn, "discount_amount", item.total_discount / flt(item.qty));
			} else {
				frappe.model.set_value(cdt, cdn, "discount_amount", item.total_discount);
			}
		});

		frappe.ui.form.on(this.frm.doctype + " Item", "tax_inclusive_amount_before_discount", function(frm, cdt, cdn) {
			var item = frappe.get_doc(cdt, cdn);

			item.tax_inclusive_amount = flt(item.tax_inclusive_amount);
			if (flt(item.qty)) {
				frappe.model.set_value(cdt, cdn, "tax_inclusive_rate_before_discount",
					item.tax_inclusive_amount_before_discount / flt(item.qty));
			} else {
				frappe.model.set_value(cdt, cdn, "tax_inclusive_rate_before_discount",
					item.tax_inclusive_amount_before_discount);
			}
		});

		frappe.ui.form.on(this.frm.doctype + " Item", "tax_inclusive_rate_before_discount", function(frm, cdt, cdn) {
			let tax_rows = (frm.doc.taxes || []).filter(
				tax => tax.charge_type != "Actual" && !tax.exclude_from_item_tax_amount,
			);

			let invalid_charge_types = tax_rows.filter(tax => tax.charge_type != "On Net Total");
			if (invalid_charge_types.length) {
				frappe.msgprint(__("Cannot calculate Rate from Tax Inclusive Rate"));
				frm.cscript.calculate_taxes_and_totals();
				return;
			}

			let item = frappe.get_doc(cdt, cdn);
			let item_tax_map = frm.cscript._load_item_tax_rate(item.item_tax_rate);

			let tax_inclusive_rate = flt(item.tax_inclusive_rate_before_discount);

			let tax_fraction = 0;
			let inclusive_tax_fraction = 0;
			$.each(tax_rows, function(i, tax) {
				let tax_rate = frm.cscript._get_tax_rate(tax, item_tax_map);

				tax_fraction += tax_rate / 100;
				if (tax.included_in_print_rate) {
					inclusive_tax_fraction += tax_rate / 100;
				}
			});

			let rate;
			if (cint(item.apply_taxes_on_retail)) {
				rate = (tax_inclusive_rate - flt(item.taxable_rate) * tax_fraction) * (1 + inclusive_tax_fraction);
			} else {
				rate = tax_inclusive_rate / (1 + tax_fraction) * (1 + inclusive_tax_fraction);
			}

			frappe.model.set_value(cdt, cdn, "rate", rate);
		});

		frappe.ui.form.on(this.frm.cscript.tax_table, "rate", function(frm, cdt, cdn) {
			frm.cscript.calculate_taxes_and_totals();
		});

		frappe.ui.form.on(this.frm.cscript.tax_table, "tax_amount", function(frm, cdt, cdn) {
			frm.cscript.calculate_taxes_and_totals();
		});

		frappe.ui.form.on(this.frm.cscript.tax_table, "base_tax_amount", function(frm, cdt, cdn) {
			if (flt(frm.doc.conversion_rate) > 0.0) {
				var tax = locals[cdt][cdn];
				tax.tax_amount = flt(tax.base_tax_amount) / flt(frm.doc.conversion_rate);
				frm.cscript.calculate_taxes_and_totals();
			}
		});

		frappe.ui.form.on(this.frm.cscript.tax_table, "row_id", function(frm, cdt, cdn) {
			frm.cscript.calculate_taxes_and_totals();
		});

		frappe.ui.form.on(this.frm.cscript.tax_table, "included_in_print_rate", function(frm, cdt, cdn) {
			frm.cscript.set_dynamic_labels();
			frm.cscript.calculate_taxes_and_totals();
		});

		frappe.ui.form.on(this.frm.cscript.tax_table, "apply_on_net_amount", function(frm, cdt, cdn) {
			frm.cscript.calculate_taxes_and_totals();
		});

		frappe.ui.form.on(this.frm.cscript.tax_table, {
			taxes_remove: function(frm, cdt, cdn) {
				frm.cscript.set_dynamic_labels();
				frm.cscript.calculate_taxes_and_totals();
			},
		});

		frappe.ui.form.on(this.frm.doctype, "calculate_tax_on_company_currency", function(frm, cdt, cdn) {
			frm.cscript.calculate_taxes_and_totals();
		});

		frappe.ui.form.on(this.frm.doctype, "apply_discount_on", function(frm) {
			if (frm.doc.additional_discount_percentage) {
				frm.trigger("additional_discount_percentage");
			} else {
				frm.cscript.calculate_taxes_and_totals();
			}
		});

		frappe.ui.form.on(this.frm.doctype, "additional_discount_percentage", function(frm) {
			if (!frm.doc.apply_discount_on) {
				frappe.msgprint(__("Please set 'Apply Additional Discount On'"));
				return;
			}

			frm.via_discount_percentage = true;

			if (frm.doc.additional_discount_percentage && frm.doc.discount_amount) {
				// Reset discount amount and net / grand total
				frm.doc.discount_amount = 0;
				frm.cscript.calculate_taxes_and_totals();
			}

			var total = flt(frm.doc[frappe.model.scrub(frm.doc.apply_discount_on)]);
			var discount_amount = flt(total * flt(frm.doc.additional_discount_percentage) / 100,
				precision("discount_amount"));

			frm.set_value("discount_amount", discount_amount)
				.then(() => delete frm.via_discount_percentage);
		});

		frappe.ui.form.on(this.frm.doctype, "discount_amount", function(frm) {
			frm.cscript.set_dynamic_labels();

			if (!frm.via_discount_percentage) {
				frm.doc.additional_discount_percentage = 0;
			}

			frm.cscript.calculate_taxes_and_totals();
		});

		frappe.ui.form.on(this.frm.doctype + " Item", {
			items_add: function(frm, cdt, cdn) {
				var item = frappe.get_doc(cdt, cdn);
				if (!item.warehouse && frm.doc.set_warehouse) {
					item.warehouse = frm.doc.set_warehouse;
				}
			},

			before_items_remove: function(frm, cdt, cdn) {
				let item = frappe.get_doc(cdt, cdn);
				if (!item) {
					return;
				}

				if (item.apply_rule_on_other_items) {
					setTimeout(() => frm.cscript.apply_rule_on_other_items(
						item.apply_rule_on_other_items, item.apply_rule_on,
					), 0);
				}
				if (item.free_item_data) {
					item.qty = 0;
					frm.cscript.apply_pricing_rule(item, true);
				}
			},

			items_remove: function(frm) {
				frm.cscript.debounced_calculate_taxes_and_totals();
			},

			project: function(frm, cdt, cdn) {
				let row = frappe.get_doc(cdt, cdn);
				return frm.cscript.update_item_defaults(false, row);
			},
		});

		frappe.ui.form.on(this.frm.doctype, "project", function(frm) {
			if (frm.doc.bill_multiple_projects && frm.doc.project) {
				frm.doc.project = null;
				frm.refresh_field("project");
			}

			if (frm.doc.doctype == "Sales Invoice" && !frm.doc.bill_multiple_projects) {
				frm.cscript.copy_project_in_items();
			}

			if (frm.doc.project) {
				return frappe.run_serially([
					() => frm.cscript.get_project_details(),
					() => frm.cscript.update_item_defaults(false),
				]);
			} else {
				if (frm.fields_dict.project_reference_no) {
					frm.set_value("project_reference_no", null);
				}

				frm.cscript.update_item_defaults(false);
				frm.events.get_applies_to_details(frm);
			}
		});

		var me = this;
		if (this.frm.fields_dict["items"].grid.get_field("batch_no")) {
			this.frm.set_query("batch_no", "items", function(doc, cdt, cdn) {
				return me.set_query_for_batch(doc, cdt, cdn);
			});
		}

		if (
			this.frm.docstatus < 2
			&& this.frm.fields_dict["payment_terms_template"]
			&& this.frm.fields_dict["payment_schedule"]
			&& this.frm.doc.payment_terms_template
			&& !this.frm.doc.payment_schedule.length
		) {
			this.frm.trigger("payment_terms_template");
		}

		if (this.frm.fields_dict["recurring_print_format"]) {
			this.frm.set_query("recurring_print_format", function(doc) {
				return {
					filters: [
						["Print Format", "doc_type", "=", doc.doctype],
					],
				};
			});
		}

		this.frm.set_query("uom", "items", function(doc, cdt, cdn) {
			let item = frappe.get_doc(cdt, cdn);
			return erpnext.queries.item_uom(item.item_code);
		});

		if (this.frm.fields_dict["items"]?.grid?.get_field("carton_type")) {
			this.frm.set_query("carton_type", "items", (doc, cdt, cdn) => {
				let row = frappe.get_doc(cdt, cdn);
				return erpnext.queries.carton_type(row.item_code);
			});
		}

		if (this.frm.fields_dict["return_against"]) {
			this.frm.set_query("return_against", function(doc) {
				var filters = {
					"docstatus": 1,
					"is_return": 0,
					"company": doc.company,
				};
				if (me.frm.fields_dict["customer"] && doc.customer) filters["customer"] = doc.customer;
				if (me.frm.fields_dict["supplier"] && doc.supplier) filters["supplier"] = doc.supplier;

				return {
					filters: filters,
				};
			});
		}
		if (this.frm.fields_dict["items"].grid.get_field("cost_center")) {
			this.frm.set_query("cost_center", "items", function(doc) {
				return {
					filters: {
						"company": doc.company,
						"is_group": 0,
					},
				};
			});
		}

		if (this.frm.fields_dict["cost_center"]) {
			this.frm.set_query("cost_center", function(doc) {
				return {
					filters: {
						"company": doc.company,
						"is_group": 0,
					},
				};
			});
		}

		if (this.frm.fields_dict["items"].grid.get_field("expense_account")) {
			this.frm.set_query("expense_account", "items", function(doc) {
				return {
					filters: {
						"company": doc.company,
						"is_group": 0,
					},
				};
			});
		}

		if (this.frm.fields_dict["items"].grid.get_field("blanket_order")) {
			this.frm.set_query("blanket_order", "items", function(doc, cdt, cdn) {
				var item = locals[cdt][cdn];
				return {
					query: "erpnext.controllers.queries.get_blanket_orders",
					filters: {
						"company": doc.company,
						"blanket_order_type": doc.doctype === "Sales Order" ? "Selling" : "Purchasing",
						"item": item.item_code,
					},
				};
			});
		}

		if (this.frm.fields_dict.taxes_and_charges) {
			this.frm.set_query("taxes_and_charges", function() {
				return {
					filters: {
						"company": me.frm.doc.company,
					},
				};
			});
		}

		if (this.frm.fields_dict.order_picker) {
			this.frm.set_query("order_picker", function() {
				return {
					filters: {
						status: "Enabled",
					},
				};
			});
		}

		if (this.frm.fields_dict.transporter) {
			this.frm.set_query("transporter", function() {
				return {
					filters: {
						status: "Enabled",
					},
				};
			});
		}

		if (this.frm.doc.__onload && this.frm.doc.__onload.enable_dynamic_bundling) {
			erpnext.bundling.setup_bundling(this.frm.doc.doctype);
		}
	}

	onload() {
		erpnext.utils.setup_scan_barcode_field(this.frm.fields_dict.scan_barcode);
		erpnext.accounts.dimensions.setup_dimension_filters(this.frm);

		let other_charges_calculation_df = this.frm.get_field("other_charges_calculation");
		if (other_charges_calculation_df) {
			other_charges_calculation_df.$wrapper.html(this.frm.doc.__onload?.other_charges_calculation || "");
		}
	}

	is_return() {
		if (!this.frm.doc.is_return && this.frm.doc.return_against) {
			this.frm.set_value("return_against", "");
		}
	}

	setup_quality_inspection() {
		if (!in_list(["Delivery Note", "Sales Invoice", "Purchase Receipt", "Purchase Invoice"], this.frm.doc.doctype)) {
			return;
		}
		var me = this;
		var inspection_type = in_list(["Purchase Receipt", "Purchase Invoice"], this.frm.doc.doctype)
			? "Incoming" : "Outgoing";

		var quality_inspection_field = this.frm.get_docfield("items", "quality_inspection");
		quality_inspection_field.get_route_options_for_new_doc = function(row) {
			if (me.frm.is_new()) return;
			return {
				"inspection_type": inspection_type,
				"reference_type": me.frm.doc.doctype,
				"reference_name": me.frm.doc.name,
				"item_code": row.doc.item_code,
				"description": row.doc.description,
				"item_serial_no": row.doc.serial_no ? row.doc.serial_no.split("\n")[0] : null,
				"batch_no": row.doc.batch_no,
				"project": inspection_type == "Incoming" ? row.doc.project : me.frm.doc.project,
			};
		};

		this.frm.set_query("quality_inspection", "items", function(doc, cdt, cdn) {
			var d = locals[cdt][cdn];
			return {
				filters: {
					docstatus: 1,
					inspection_type: inspection_type,
					reference_name: doc.name,
					item_code: d.item_code,
				},
			};
		});
	}

	make_payment_request() {
		return frappe.call({
			method: "erpnext.accounts.doctype.payment_request.payment_request.make_payment_request",
			args: {
				reference_doctype: this.frm.doc.doctype,
				reference_name: this.frm.doc.name,
			},
			callback: (r) => {
				if (r.message) {
					frappe.model.sync(r.message);
					frappe.set_route("Form", r.message.doctype, r.message.name);
				}
			},
		});
	}

	onload_post_render() {
		if (frappe.meta.get_docfield(this.frm.doc.doctype + " Item", "item_code")) {
			this.frm.get_field("items").grid.set_multiple_add("item_code", "qty");
		}
	}

	refresh() {
		erpnext.toggle_naming_series(this.frm);
		erpnext.hide_company(this.frm);
		this.set_dynamic_labels();
		this.setup_quality_inspection();
		this.set_values_from_item_onload();
		this.show_stock_accounting_adjustments();
		this.show_stock_accounting_reposts();

		if (frappe.meta.get_docfield(this.frm.doc.doctype, "pricing_rules")) {
			this.frm.set_indicator_formatter("pricing_rule", function(doc) {
				return (doc.rule_applied) ? "green" : "red";
			});
		}

		let batch_no_field = this.frm.get_docfield("items", "batch_no");
		if (batch_no_field) {
			batch_no_field.get_route_options_for_new_doc = function(row) {
				return {
					"item": row.doc.item_code,
				};
			};
		}
	}

	update_item_prices() {
		var me = this;
		var frm = this.frm;

		var rows;
		var checked_rows = frm.fields_dict.items.grid.grid_rows.filter(row => row.doc.__checked);
		if (checked_rows.length) {
			rows = checked_rows;
		} else {
			rows = frm.fields_dict.items.grid.grid_rows;
		}

		rows = rows
			.filter(row => row.doc.item_code && (row.doc.price_list_rate || row.doc.rate))
			.map(function(row) { return {
				item_code: row.doc.item_code,
				item_name: row.doc.item_name,
				price_list_rate: row.doc.price_list_rate || row.doc.rate,
				uom: row.doc.uom,
				conversion_factor: row.doc.conversion_factor,
			};});

		var price_list = frm.doc.selling_price_list || frm.doc.buying_price_list;
		var date = frm.doc.transaction_date || frm.doc.posting_date;
		this.data = [];

		if (price_list && rows.length) {
			var dialog = new frappe.ui.Dialog({
				title: __("Update Price List {0}", [price_list]), fields: [
					{label: __("Effective Date"), fieldname: "effective_date", fieldtype: "Date", default: date, reqd: 1},
					{label: __("Item Prices"), fieldname: "items", fieldtype: "Table", data: this.data,
						get_data: () => this.data,
						cannot_add_rows: true, in_place_edit: true,
						fields: [
							{
								label: __("Item Code"),
								fieldname: "item_code",
								fieldtype: "Link",
								options: "Item",
								read_only: 1,
								in_list_view: 1,
								columns: 6,
							},
							{
								label: __("Item Name"),
								fieldname: "item_name",
								fieldtype: "Data",
								read_only: 1,
								in_list_view: 0,
								columns: 4,
							},
							{
								label: __("UOM"),
								fieldtype: "Link",
								fieldname: "uom",
								read_only: 1,
								in_list_view: 1,
								columns: 2,
							},
							{
								label: __("New Rate"),
								fieldtype: "Currency",
								fieldname: "price_list_rate",
								default: 0,
								read_only: 1,
								in_list_view: 1,
								columns: 2,
							},
							{
								label: __("Conversion Factor"),
								fieldtype: "Float",
								precision: 9,
								fieldname: "conversion_factor",
								read_only: 1,
							},
						],
					},
				],
			});

			dialog.fields_dict.items.df.data = rows;
			this.data = dialog.fields_dict.items.df.data;
			dialog.fields_dict.items.grid.refresh();

			dialog.show();
			dialog.set_primary_action(__("Update Price List"), function() {
				var updated_items = this.get_values()["items"];
				return frappe.call({
					method: "erpnext.stock.report.item_prices.item_prices.set_multiple_item_pl_rate",
					args: {
						effective_date: dialog.get_value("effective_date"),
						items: updated_items,
						price_list: price_list,
					},
					callback: function() {
						dialog.hide();
					},
				});
			});
		}
	}

	scan_barcode() {
		const barcode_scanner = new erpnext.utils.BarcodeScanner({frm: this.frm});
		barcode_scanner.process_scan();
	}

	send_sms() {
		var doc = this.frm.doc;
		var args = {};

		args.contact = doc.contact_person || doc.customer_primary_contact;
		args.mobile_no = doc.contact_mobile || doc.mobile_no || doc.contact_no;

		if (in_list(["Sales Order", "Delivery Note", "Sales Invoice"], doc.doctype)) {
			args.party_doctype = "Customer";
			args.party = doc.bill_to || doc.customer;

		} else if (doc.doctype == "Quotation") {
			args.party_doctype = doc.quotation_to;
			args.party = doc.party_name;

		} else if (in_list(["Purchase Order", "Purchase Receipt"], doc.doctype)) {
			args.party_doctype = "Supplier";
			args.party = doc.supplier;

		} else if (in_list(["Lead", "Customer", "Supplier"], doc.doctype)) {
			args.party_doctype = doc.doctype;
			args.party = doc.name;
		}

		new frappe.SMSManager(doc, args);
	}

	barcode(doc, cdt, cdn) {
		var d = locals[cdt][cdn];
		if (d.barcode == "" || d.barcode == null) {
			// barcode cleared, remove item
			d.item_code = "";
		}

		this.frm.from_barcode = true;
		this.item_code(doc, cdt, cdn);
	}

	item_code(doc, cdt, cdn) {
		let item = frappe.get_doc(cdt, cdn);

		// clear barcode if setting item (else barcode will take priority)
		if (!this.frm.from_barcode) {
			item.barcode = null;
		}
		this.frm.from_barcode = false;

		let free_item_data_before = item.free_item_data;

		if (item.item_code || item.barcode || item.serial_no || item.vehicle) {
			if (!this.validate_company_is_set()) {
				this.frm.fields_dict["items"].grid.grid_rows[item.idx - 1].remove();
			} else {
				return this.get_item_details(item, (r) => {
					if (!r.exc) {
						let details = r.message;
						frappe.run_serially([
							() => this.add_taxes_from_item_tax_template(item.item_tax_rate),
							() => this.frm.script_manager.trigger("price_list_rate", cdt, cdn),
							() => this.conversion_factor(doc, cdt, cdn, true),
							() => this.show_hide_select_batch_button && this.show_hide_select_batch_button(),
							() => this.set_skip_delivery_note && this.set_skip_delivery_note(),
							() => this.remove_free_item_pricing_rule(details.remove_free_item, details.free_item_pricing_rule),
							() => this.remove_free_item_on_item_change(free_item_data_before, details.free_item_data),
							() => this.apply_free_item_pricing_rule(details.free_item_data, item),
							() => this.apply_rule_on_other_items(item.apply_rule_on_other_items, item.apply_rule_on),
						]);
					}
				});
			}
		}
	}

	get_item_details(item, callback) {
		return this.frm.call({
			method: "erpnext.stock.get_item_details.get_item_details_for_form",
			child: item,
			args: {
				doc: this.frm.doc,
				args: {
					item_code: item.item_code,
					hide_item_code: item.hide_item_code,
					barcode: item.barcode,
					serial_no: item.serial_no,
					vehicle: item.vehicle,
					batch_no: item.batch_no,
					set_warehouse: this.frm.doc.set_warehouse,
					default_rejected_warehouse: this.frm.doc.default_rejected_warehouse,
					default_depreciation_percentage: this.frm.doc.default_depreciation_percentage,
					default_underinsurance_percentage: this.frm.doc.default_underinsurance_percentage,
					warehouse: item.warehouse,
					customer: this.frm.doc.customer,
					bill_to: this.frm.doc.bill_to,
					quotation_to: this.frm.doc.quotation_to,
					party_name: this.frm.doc.party_name,
					supplier: this.frm.doc.supplier,
					currency: this.frm.doc.currency,
					update_stock: cint(this.frm.doc.update_stock),
					conversion_rate: this.frm.doc.conversion_rate,
					retail_price_list: this.frm.doc.retail_price_list,
					price_list: this.frm.doc.selling_price_list || this.frm.doc.buying_price_list,
					price_list_currency: this.frm.doc.price_list_currency,
					plc_conversion_rate: this.frm.doc.plc_conversion_rate,
					company: this.frm.doc.company,
					order_type: this.frm.doc.order_type,
					transaction_type_name: this.frm.doc.transaction_type,
					is_pos: cint(this.frm.doc.is_pos),
					is_subcontracted: this.frm.doc.is_subcontracted,
					transaction_date: this.frm.doc.transaction_date || this.frm.doc.posting_date,
					ignore_pricing_rule: this.frm.doc.ignore_pricing_rule,
					doctype: this.frm.doc.doctype,
					name: this.frm.doc.name,
					project: item.project || this.frm.doc.project,
					campaign: this.frm.doc.campaign,
					coupon_code: this.frm.doc.coupon_code,
					qty: item.qty || 1,
					stock_qty: item.stock_qty || 1,
					manufacturer: item.manufacturer,
					stock_uom: item.stock_uom,
					pos_profile: this.frm.doc.doctype == "Sales Invoice" ? this.frm.doc.pos_profile : "",
					cost_center: item.cost_center,
					apply_taxes_on_retail: item.apply_taxes_on_retail,
					allow_zero_valuation_rate: item.allow_zero_valuation_rate,
					tax_category: this.frm.doc.tax_category,
					applies_to_item: this.frm.doc.applies_to_item,
					child_docname: item.name,
				},
			},
			callback: (r) => {
				callback && callback(r);
			},
		});
	}

	get_project_details() {
		if (this.frm.doc.project) {
			return frappe.call({
				method: "erpnext.projects.doctype.project.project.get_project_details_for_form",
				args: {
					project: this.frm.doc.project,
					doctype: this.frm.doc.doctype,
					include_sales_team: 1,
				},
				callback: (r) => {
					if (r.message) {
						return this.get_project_details_callback(r);
					}
				},
			});
		}
	}

	get_project_details_callback(r) {
		let customer = null;
		let bill_to = null;

		// Set Customer and Bill To first
		if (r.message.customer) {
			customer = r.message.customer;
			delete r.message["customer"];
		}
		if (r.message.bill_to) {
			bill_to = r.message.bill_to;
			delete r.message["bill_to"];
		}

		let applies_to_serial_no = null;
		if (r.message.applies_to_serial_no) {
			// Set Applies to Serial No Later
			applies_to_serial_no = r.message["applies_to_serial_no"];
			delete r.message["applies_to_serial_no"];
			delete r.message["applies_to_item"];
		} else if (r.message.applies_to_item && this.frm.fields_dict.applies_to_serial_no) {
			// Remove Applies to Serial No if Applies to Item is given
			this.frm.doc.applies_to_serial_no = null;
			this.frm.refresh_field("applies_to_serial_no");
		}

		return frappe.run_serially([
			() => {
				if (bill_to && this.frm.fields_dict.bill_to) {
					this.frm.doc.customer = customer;
					return this.frm.set_value("bill_to", bill_to);
				} else if (customer && this.frm.fields_dict.customer) {
					return this.frm.set_value("customer", customer);
				}
			},
			() => this.frm.set_value(r.message),
			() => {
				if (applies_to_serial_no && this.frm.fields_dict.applies_to_serial_no) {
					return this.frm.set_value("applies_to_serial_no", applies_to_serial_no);
				}
			},
		]);
	}

	add_taxes_from_item_tax_template(item_tax_map) {
		let me = this;

		if (item_tax_map && cint(frappe.defaults.get_default("add_taxes_from_item_tax_template"))) {
			if (typeof (item_tax_map) == "string") {
				item_tax_map = JSON.parse(item_tax_map);
			}

			$.each(item_tax_map, function(tax, rate) {
				let found = (me.frm.doc.taxes || []).find(d => d.account_head === tax);
				if (!found) {
					let child = frappe.model.add_child(me.frm.doc, "taxes");
					child.charge_type = "On Net Total";
					child.account_head = tax;
					child.rate = 0;
				}
			});
		}
	}

	serial_no(doc, cdt, cdn) {
		var me = this;
		var item = frappe.get_doc(cdt, cdn);

		if (item && item.serial_no) {
			if (!item.item_code) {
				this.frm.trigger("item_code", cdt, cdn);
			}
			else {
				var valid_serial_nos = [];

				// Replacing all occurences of comma with carriage return
				var serial_nos = item.serial_no.trim().replace(/,/g, "\n");

				serial_nos = serial_nos.trim().split("\n");

				// Trim each string and push unique string to new list
				for (var x = 0; x <= serial_nos.length - 1; x++) {
					if (serial_nos[x].trim() != "" && valid_serial_nos.indexOf(serial_nos[x].trim()) == -1) {
						valid_serial_nos.push(serial_nos[x].trim());
					}
				}

				// Add the new list to the serial no. field in grid with each in new line
				item.serial_no = valid_serial_nos.join("\n");
				item.conversion_factor = item.conversion_factor || 1;

				refresh_field("serial_no", item.name, item.parentfield);
				if (!doc.is_return && cint(frappe.defaults.get_default("set_qty_in_transactions_based_on_serial_no_input"))) {
					frappe.model.set_value(item.doctype, item.name,
						"qty", valid_serial_nos.length / item.conversion_factor);
					frappe.model.set_value(item.doctype, item.name, "stock_qty", valid_serial_nos.length);
				}
			}
		}
	}

	vehicle(doc, cdt, cdn) {
		var item = frappe.get_doc(cdt, cdn);

		if (item && item.vehicle && !item.item_code) {
			this.frm.trigger("item_code", cdt, cdn);
		}
	}

	apply_taxes_on_retail() {
		this.set_dynamic_labels();
		this.calculate_taxes_and_totals();
	}

	validate() {
		this.calculate_taxes_and_totals(false);
	}

	company() {
		this.set_company_defaults(true);
	}

	set_company_defaults(reset_account) {
		if (!this.frm.doc.company) {
			return;
		}

		let company_doc = frappe.get_doc(":Company", this.frm.doc.company);
		let company_currency = this.get_company_currency();
		let selling_doctypes_for_tc = ["Quotation", "Sales Order", "Delivery Note", "Proforma Invoice", "Sales Invoice"];
		let buying_doctypes_for_tc = ["Request for Quotation", "Supplier Quotation", "Purchase Order", "Purchase Receipt", "Material Request"];

		let tasks = [];

		if (this.frm.fields_dict.currency) {
			if (!this.frm.doc.currency) {
				tasks.push(() => this.frm.set_value("currency", company_currency));
			}
			tasks.push(() => {
				if (this.frm.doc.currency == company_currency) {
					this.frm.set_value("conversion_rate", 1.0);
				}
			});
		}

		if (reset_account) {
			tasks.push(() => erpnext.utils.get_party_account_details(this.frm));
		}

		if (company_doc.default_letter_head && this.frm.fields_dict.letter_head) {
			tasks.push(() => this.frm.set_value("letter_head", company_doc.default_letter_head));
		}

		if (frappe.meta.has_field(this.frm.doc.doctype, "tc_name")) {
			if (company_doc.default_selling_terms && selling_doctypes_for_tc.includes(this.frm.doc.doctype)) {
				tasks.push(() => this.frm.set_value("tc_name", company_doc.default_selling_terms));
			}
			if (company_doc.default_buying_terms && buying_doctypes_for_tc.includes(this.frm.doc.doctype)) {
				tasks.push(() => this.frm.set_value("tc_name", company_doc.default_buying_terms));
			}
		}

		if (this.frm.fields_dict.currency) {
			tasks = tasks.concat([
				() => this.set_exchange_rate(true),
				() => this.set_plc_exchange_rate(true),
				() => erpnext.utils.set_taxes(this.frm, "company"),
				() => this.get_multiple_item_tax_maps(false),
				() => this.update_item_defaults(true),
				() => this.apply_pricing_rule(),
			]);
		}

		erpnext.accounts.dimensions.set_default_dimensions(this.frm);
		this.set_dynamic_labels();
		this.set_company_address();

		return frappe.run_serially(tasks);
	}

	branch() {
		this.set_company_address();
	}

	set_company_address(is_shipping_address) {
		if (frappe.meta.get_docfield(this.frm.doctype, "company_address")) {
			erpnext.utils.get_company_address({
				company: this.frm.doc.company,
				branch: this.frm.doc.branch,
				warehouse: this.frm.doc.set_warehouse,
				is_shipping_address: cint(is_shipping_address),
			}, (r) => {
				if (r.message) {
					this.frm.set_value("company_address", r.message);
				}
			});
		}

		this.set_company_shipping_address();
	}

	set_company_shipping_address() {
		if (
			frappe.meta.get_docfield(this.frm.doctype, "shipping_address")
			&& ["Purchase Order", "Purchase Receipt", "Purchase Invoice"].includes(this.frm.doctype)
		) {
			erpnext.utils.get_company_address({
				company: this.frm.doc.company,
				branch: this.frm.doc.branch,
				warehouse: this.frm.doc.set_warehouse,
				is_shipping_address: 1,
			}, (r) => {
				if (r.message) {
					this.frm.set_value("shipping_address", r.message);
				}
			});
		}
	}

	company_address() {
		if (this.frm.doc.company_address) {
			frappe.call({
				method: "erpnext.accounts.party.get_address_display",
				args: {"address": this.frm.doc.company_address},
				callback: (r) => {
					if (r.message) {
						this.frm.set_value("company_address_display", r.message);
					}
				},
			});
		} else {
			this.frm.set_value("company_address_display", "");
		}
	}

	transaction_date() {
		if (this.frm.doc.transaction_date) {
			this.frm.transaction_date = this.frm.doc.transaction_date;

			return frappe.run_serially([
				() => this.set_exchange_rate(),
				() => erpnext.utils.set_taxes(this.frm, "posting_date"),
				() => this.get_multiple_item_tax_maps(false),
			]);
		}
	}

	posting_date() {
		if (this.frm.doc.posting_date) {
			this.frm.posting_date = this.frm.doc.posting_date;

			return frappe.run_serially([
				() => this.get_due_date(),
				() => this.set_exchange_rate(),
				() => erpnext.utils.set_taxes(this.frm, "posting_date"),
				() => this.get_multiple_item_tax_maps(false),
			]);
		}
	}

	get_due_date() {
		let me = this;

		if (
			(this.frm.doc.doctype == "Sales Invoice" && this.frm.doc.customer)
			|| (this.frm.doc.doctype == "Purchase Invoice" && this.frm.doc.supplier)
		) {
			return frappe.call({
				method: "erpnext.accounts.party.get_due_date",
				args: {
					"posting_date": me.frm.doc.posting_date,
					"bill_date": me.frm.doc.bill_date,
					"delivery_date": me.frm.doc.delivery_date || me.frm.doc.schedule_date,
					"party_type": me.frm.doc.doctype == "Sales Invoice" ? "Customer" : "Supplier",
					"party": me.frm.doc.doctype == "Sales Invoice" ? (me.frm.doc.bill_to || me.frm.doc.customer) : me.frm.doc.supplier,
					"payment_terms_template": me.frm.doc.payment_terms_template,
					"company": me.frm.doc.company,
				},
				callback: function(r, rt) {
					if (r.message) {
						me.frm.doc.due_date = r.message;
						refresh_field("due_date");

						return me.recalculate_terms();
					}
				},
			});
		}
	}

	due_date() {
		// due_date is to be changed, payment terms template and/or payment schedule must
		// be removed as due_date is automatically changed based on payment terms
		if (this.frm.doc.due_date && !this.frm.updating_party_details && !this.frm.doc.is_pos) {
			if (this.frm.doc.payment_terms_template
				|| (this.frm.doc.payment_schedule && this.frm.doc.payment_schedule.length)) {
				var message1 = "";
				var message2 = "";
				var final_message = "Please clear the ";

				if (this.frm.doc.payment_terms_template) {
					message1 = "selected Payment Terms Template";
					final_message = final_message + message1;
				}

				if ((this.frm.doc.payment_schedule || []).length) {
					message2 = "Payment Schedule Table";
					if (message1.length !== 0) message2 = " and " + message2;
					final_message = final_message + message2;
				}
				frappe.msgprint(final_message);
			}
		}
	}

	bill_date() {
		return this.posting_date();
	}

	recalculate_terms() {
		const doc = this.frm.doc;
		if (doc.payment_terms_template) {
			this.payment_terms_template();
		} else if (doc.payment_schedule) {
			const me = this;
			doc.payment_schedule.forEach(
				function(term) {
					if (term.payment_term) {
						me.payment_term(doc, term.doctype, term.name);
					} else {
						frappe.model.set_value(
							term.doctype, term.name, "due_date",
							doc.posting_date || doc.transaction_date,
						);
					}
				},
			);
		}
	}

	get_company_currency() {
		return erpnext.get_currency(this.frm.doc.company);
	}

	contact_person() {
		erpnext.utils.get_contact_details(this.frm);
	}

	currency() {
		this.set_dynamic_labels();
		frappe.run_serially([
			() => this.set_exchange_rate(true),
			() => erpnext.utils.get_party_account_details(this.frm, true),
		]);
	}

	conversion_rate() {
		if (this.frm.doc.currency === this.get_company_currency()) {
			this.frm.set_value("conversion_rate", 1.0);
		}

		if (this.frm.doc.currency === this.frm.doc.price_list_currency) {
			this.frm.set_value("plc_conversion_rate", this.frm.doc.conversion_rate);
		}

		if (flt(this.frm.doc.conversion_rate) > 0.0) {
			if (cint(this.frm.doc.calculate_tax_on_company_currency)) {
				this.set_actual_charges_based_on_company_currency();
			}

			this.calculate_taxes_and_totals();
		}
	}

	set_actual_charges_based_on_company_currency() {
		var me = this;
		$.each(this.frm.doc.taxes || [], function(i, d) {
			if (d.charge_type == "Actual" || d.charge_type == "Weighted Distribution") {
				d.tax_amount = flt(d.base_tax_amount) / flt(me.frm.doc.conversion_rate);
			}
		});
	}

	set_exchange_rate(force = false) {
		let transaction_date = this.frm.doc.transaction_date || this.frm.doc.posting_date;
		let company_currency = this.get_company_currency();

		// Added `ignore_pricing_rule` to determine if document is loading after mapping from another doc
		if (
			this.frm.doc.currency
			&& this.frm.doc.currency !== company_currency
			&& (!this.frm.doc.ignore_pricing_rule || force)
		) {
			return this.get_exchange_rate(
				transaction_date,
				this.frm.doc.currency,
				company_currency,
				(exchange_rate) => {
					if (exchange_rate != this.frm.doc.conversion_rate) {
						this.frm.set_value("conversion_rate", exchange_rate);
					}
				});
		} else {
			return this.conversion_rate();
		}
	}

	get_exchange_rate(transaction_date, from_currency, to_currency, callback) {
		let args;
		if (["Quotation", "Sales Order", "Delivery Note", "Proforma Invoice", "Sales Invoice"].includes(this.frm.doctype)) {
			args = "for_selling";
		}
		else if (["Purchase Order", "Purchase Receipt", "Purchase Invoice"].includes(this.frm.doctype)) {
			args = "for_buying";
		}

		return erpnext.utils.get_exchange_rate({
			transaction_date: transaction_date,
			from_currency: from_currency,
			to_currency: to_currency,
			args: args,
			callback: callback,
		});
	}

	price_list_currency() {
		this.set_dynamic_labels();
		this.set_plc_exchange_rate();
	}

	set_plc_exchange_rate(force = false) {
		let transaction_date = this.frm.doc.transaction_date || this.frm.doc.posting_date;
		let company_currency = this.get_company_currency();

		if (
			this.frm.doc.price_list_currency !== company_currency
			&& this.frm.doc.price_list_currency !== this.frm.doc.currency
			&& (!this.frm.doc.ignore_pricing_rule || force)
		) {
			this.get_exchange_rate(
				transaction_date,
				this.frm.doc.price_list_currency,
				company_currency,
				(exchange_rate) => {
					this.frm.set_value("plc_conversion_rate", exchange_rate);
				},
			);
		} else {
			this.plc_conversion_rate();
		}
	}

	plc_conversion_rate() {
		if (this.frm.doc.price_list_currency === this.get_company_currency()) {
			this.frm.set_value("plc_conversion_rate", 1.0);
		} else if (this.frm.doc.price_list_currency == this.frm.doc.currency) {
			this.frm.set_value("plc_conversion_rate", this.frm.doc.conversion_rate);
		}
	}

	qty(doc, cdt, cdn) {
		let item = frappe.get_doc(cdt, cdn);
		if (item.doctype == "Bundled Item") {
			item.stock_qty = flt(item.qty, 6);
			refresh_field("item_code", item.name, "bundled_items");
		} else {
			this.conversion_factor(doc, cdt, cdn, true);
			this.apply_pricing_rule(item);
		}
	}

	uom(doc, cdt, cdn) {
		let me = this;
		let item = frappe.get_doc(cdt, cdn);
		if (item.item_code && item.uom) {
			return this.frm.call({
				method: "erpnext.stock.get_item_details.get_conversion_factor",
				child: item,
				args: {
					item_code: item.item_code,
					uom: item.uom,
				},
				callback: function(r) {
					if (!r.exc) {
						me.conversion_factor(me.frm.doc, cdt, cdn);
					}
				},
			});
		}
	}

	conversion_factor(doc, cdt, cdn, dont_fetch_price_list_rate) {
		if (!frappe.meta.get_docfield(cdt, "stock_qty", cdn)) {
			return;
		}

		let item = frappe.get_doc(cdt, cdn);

		frappe.model.round_floats_in(item, ["qty", "conversion_factor"]);
		item.stock_qty = flt(item.qty * item.conversion_factor, 6);

		if (doc.doctype == "Material Request") {
			this.calculate_total_qty();
		} else {
			this.calculate_taxes_and_totals();
			this.shipping_rule();
		}

		if (!dont_fetch_price_list_rate && frappe.meta.has_field(doc.doctype, "price_list_currency")) {
			this.apply_price_list(item);
		}
	}

	weight_uom(doc, cdt, cdn) {
		let item = frappe.get_doc(cdt, cdn);
		if (!item.item_code || !item.weight_uom) {
			return;
		}

		let weight_fields = ["net_weight_per_unit", "gross_weight_per_unit"].filter(f => {
			return frappe.meta.has_field(item.doctype, f);
		});
		if (!weight_fields.length) {
			return;
		}

		return this.frm.call({
			method: "erpnext.stock.get_item_details.get_multiple_weights_per_unit",
			args: {
				item_code: item.item_code,
				weight_uom: item.weight_uom,
				weight_fields: weight_fields,
			},
			callback: function(r) {
				if (r.message) {
					frappe.model.set_value(cdt, cdn, r.message);
				}
			},
		});
	}

	net_weight_per_unit() {
		this.calculate_taxes_and_totals();
		this.shipping_rule();
	}

	gross_weight_per_unit() {
		this.calculate_taxes_and_totals();
	}

	shipping_rule() {
		let me = this;
		if (this.frm.doc.shipping_rule) {
			return this.frm.call({
				doc: this.frm.doc,
				method: "apply_shipping_rule",
				callback: function(r) {
					if (!r.exc) {
						me.calculate_taxes_and_totals();
					}
				},
			}).fail(() => this.frm.set_value("shipping_rule", ""));
		}
	}

	tax_exclusive_rate(doc, cdt, cdn) {
		var item = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, "rate", item.tax_exclusive_rate * (1 + item.cumulated_tax_fraction));
	}

	service_stop_date(frm, cdt, cdn) {
		var child = locals[cdt][cdn];

		if (child.service_stop_date) {
			let start_date = Date.parse(child.service_start_date);
			let end_date = Date.parse(child.service_end_date);
			let stop_date = Date.parse(child.service_stop_date);

			if (stop_date < start_date) {
				frappe.model.set_value(cdt, cdn, "service_stop_date", "");
				frappe.throw(__("Service Stop Date cannot be before Service Start Date"));
			} else if (stop_date > end_date) {
				frappe.model.set_value(cdt, cdn, "service_stop_date", "");
				frappe.throw(__("Service Stop Date cannot be after Service End Date"));
			}
		}
	}

	service_start_date(frm, cdt, cdn) {
		var child = locals[cdt][cdn];

		if (child.service_start_date) {
			frappe.call({
				"method": "erpnext.stock.get_item_details.calculate_service_end_date",
				args: {"args": child},
				callback: function(r) {
					frappe.model.set_value(cdt, cdn, "service_end_date", r.message.service_end_date);
				},
			});
		}
	}

	set_dynamic_labels() {
		let company_currency = this.get_company_currency();
		this.change_form_labels(company_currency);
		this.change_grid_labels(company_currency);
		this.frm.refresh_fields();
	}

	change_form_labels(company_currency) {
		let me = this;

		this.frm.set_currency_labels([
			"base_total", "base_net_total", "base_taxable_total", "base_retail_total",
			"base_total_taxes_and_charges", "base_total_discount_after_taxes", "base_total_after_taxes",
			"base_discount_amount", "base_grand_total", "base_rounded_total", "base_in_words",
			"base_taxes_and_charges_added", "base_taxes_and_charges_deducted", "total_amount_to_pay",
			"base_paid_amount", "base_write_off_amount", "base_change_amount",
			"base_rounding_adjustment", "base_tax_exclusive_total",
			"base_total_before_discount", "base_tax_exclusive_total_before_discount",
			"base_total_discount", "base_tax_exclusive_total_discount",
			"base_total_before_depreciation", "base_tax_exclusive_total_before_depreciation",
			"base_total_depreciation", "base_tax_exclusive_total_depreciation",
			"base_total_underinsurance", "base_tax_exclusive_total_underinsurance",
			"base_raw_material_cost", "base_unit_raw_material_cost",
			"base_packaging_material_cost", "base_unit_packaging_material_cost", "base_child_operating_cost",
			"base_scrap_material_cost", "base_unit_scrap_material_cost",
			"base_total_material_cost", "base_unit_material_cost",
			"base_total_operating_cost", "base_unit_operating_cost",
			"base_operating_cost", "base_additional_operating_cost",
			"base_total_cost", "base_unit_cost",
		], company_currency);

		this.frm.set_currency_labels([
			"total", "net_total", "taxable_total", "retail_total", "total_taxes_and_charges",
			"discount_amount", "grand_total", "total_discount_after_taxes", "total_after_taxes",
			"taxes_and_charges_added", "taxes_and_charges_deducted",
			"rounded_total", "in_words", "paid_amount", "write_off_amount", "change_amount",
			"rounding_adjustment", "tax_exclusive_total",
			"total_before_discount", "tax_exclusive_total_before_discount",
			"total_discount", "tax_exclusive_total_discount",
			"total_before_depreciation", "tax_exclusive_total_before_depreciation",
			"total_depreciation", "tax_exclusive_total_depreciation",
			"total_underinsurance", "tax_exclusive_total_underinsurance",
			"raw_material_cost", "unit_raw_material_cost",
			"packaging_material_cost", "unit_packaging_material_cost", "child_operating_cost",
			"scrap_material_cost", "unit_scrap_material_cost",
			"total_material_cost", "unit_material_cost",
			"total_operating_cost", "unit_operating_cost", "operating_cost", "additional_operating_cost",
			"total_cost", "unit_cost",
		], this.frm.doc.currency);

		if (this.frm.doc.doctype === "Sales Invoice") {
			this.frm.set_currency_labels(["customer_outstanding_amount", "previous_outstanding_amount"],
				this.frm.doc.party_account_currency);
		} else {
			this.frm.set_currency_labels(["customer_outstanding_amount", "customer_credit_limit",
				"customer_credit_balance"], company_currency);
		}

		this.frm.set_currency_labels([
			"outstanding_amount", "total_advance", "advance_paid", "prepaid_deferred_revenue",
		], this.frm.doc.party_account_currency);

		if (this.frm.doc.currency) {
			this.frm.set_df_property(
				"conversion_rate",
				"description",
				"1 " + this.frm.doc.currency + " = [?] " + company_currency,
			);
		}

		if (this.frm.doc.price_list_currency) {
			this.frm.set_df_property(
				"plc_conversion_rate",
				"description",
				"1 " + this.frm.doc.price_list_currency + " = [?] " + company_currency,
			);
		}

		this.frm.toggle_display(["plc_conversion_rate", "price_list_currency"], (
			this.frm.doc.price_list_currency
			&& this.frm.doc.price_list_currency != company_currency
			&& this.frm.doc.price_list_currency != this.frm.doc.currency
		));

		// toggle fields
		this.frm.toggle_display([
			"conversion_rate", "base_total", "base_net_total", "base_taxable_total", "base_retail_total",
			"base_total_discount_after_taxes", "base_total_after_taxes",
			"base_total_taxes_and_charges", "base_taxes_and_charges_added", "base_taxes_and_charges_deducted",
			"base_grand_total", "base_rounded_total", "base_in_words",
			"base_paid_amount", "base_change_amount", "base_write_off_amount", "base_rounding_adjustment",
			"base_total_before_discount", "base_total_discount",
			"base_total_before_depreciation", "base_total_depreciation", "base_total_underinsurance",
			"calculate_tax_on_company_currency",
			"base_raw_material_cost", "base_unit_raw_material_cost",
			"base_packaging_material_cost", "base_unit_packaging_material_cost", "base_child_operating_cost",
			"base_scrap_material_cost", "base_unit_scrap_material_cost",
			"base_total_material_cost", "base_unit_material_cost",
			"base_total_operating_cost", "base_unit_operating_cost",
			"base_operating_cost", "base_additional_operating_cost",
			"base_total_cost", "base_unit_cost",
		], this.frm.doc.currency != company_currency, true);

		var show_exclusive = (this.frm.doc.taxes || []).filter(function(d) {return d.included_in_print_rate === 1;}).length;

		$.each([
			"tax_exclusive_total", "tax_exclusive_total_before_discount", "tax_exclusive_total_discount",
			"tax_exclusive_total_before_depreciation", "tax_exclusive_total_depreciation", "tax_exclusive_total_underinsurance",
		], function(i, fname) {
			if (frappe.meta.get_docfield(me.frm.doctype, fname))
				me.frm.toggle_display(fname, show_exclusive, true);
		});

		$.each([
			"base_tax_exclusive_total",
			"base_tax_exclusive_total_before_discount", "base_tax_exclusive_total_discount",
			"base_tax_exclusive_total_before_depreciation",
			"base_tax_exclusive_total_depreciation", "base_tax_exclusive_total_underinsurance",
		], function(i, fname) {
			if (frappe.meta.get_docfield(me.frm.doctype, fname))
				me.frm.toggle_display(fname, show_exclusive && (me.frm.doc.currency != company_currency), true);
		});

		var apply_taxes_on_retail = (me.frm.doc.items || []).filter(d => cint(d.apply_taxes_on_retail)).length
			&& (me.frm.doc.taxes || []).filter(d => d.tax_amount).length;
		var show_net = cint(me.frm.doc.discount_amount) || apply_taxes_on_retail || show_exclusive;

		if (frappe.meta.get_docfield(me.frm.doctype, "net_total"))
			me.frm.toggle_display("net_total", show_net, true);

		if (frappe.meta.get_docfield(me.frm.doctype, "base_net_total"))
			me.frm.toggle_display("base_net_total", (show_net && (me.frm.doc.currency != company_currency)), true);

		$.each(["base_discount_amount"], function(i, fname) {
			if (frappe.meta.get_docfield(me.frm.doctype, fname))
				me.frm.toggle_display(fname, me.frm.doc.currency != company_currency, true);
		});
	}

	change_grid_labels(company_currency) {
		var me = this;

		this.frm.set_currency_labels([
			"base_price_list_rate", "base_rate", "base_net_rate", "base_taxable_rate", "base_alt_uom_rate",
			"base_amount", "base_net_amount", "base_taxable_amount",
			"base_rate_with_margin", "base_tax_exclusive_price_list_rate",
			"base_tax_exclusive_rate", "base_tax_exclusive_amount", "base_tax_exclusive_rate_with_margin",
			"base_amount_before_discount", "base_tax_exclusive_amount_before_discount",
			"base_item_taxes_before_discount", "base_tax_inclusive_amount_before_discount", "base_tax_inclusive_rate_before_discount",
			"base_total_discount", "base_tax_exclusive_total_discount",
			"base_amount_before_depreciation", "base_depreciation_amount", "base_underinsurance_amount",
			"base_tax_exclusive_amount_before_depreciation", "base_tax_exclusive_depreciation_amount", "base_tax_exclusive_underinsurance_amount",
			"base_returned_amount",
			"base_retail_rate", "base_retail_amount",
			"base_child_operating_cost", "base_child_unit_operating_cost",
		], company_currency, "items");

		this.frm.set_currency_labels([
			"price_list_rate", "rate", "net_rate", "taxable_rate", "alt_uom_rate",
			"amount", "net_amount", "taxable_amount", "rate_with_margin",
			"discount_amount", "tax_exclusive_price_list_rate", "tax_exclusive_rate", "tax_exclusive_amount",
			"tax_exclusive_discount_amount", "tax_exclusive_rate_with_margin",
			"amount_before_discount", "tax_exclusive_amount_before_discount",
			"item_taxes_before_discount", "tax_inclusive_amount_before_discount", "tax_inclusive_rate_before_discount",
			"total_discount", "tax_exclusive_total_discount",
			"amount_before_depreciation", "depreciation_amount", "underinsurance_amount",
			"tax_exclusive_amount_before_depreciation", "tax_exclusive_depreciation_amount", "tax_exclusive_underinsurance_amount",
			"retail_rate", "retail_amount",
			"child_operating_cost", "child_unit_operating_cost",
		], this.frm.doc.currency, "items");

		if (this.frm.fields_dict["operations"]) {
			this.frm.set_currency_labels(["operating_cost", "hour_rate"], this.frm.doc.currency, "operations");
			this.frm.set_currency_labels(["base_operating_cost", "base_hour_rate"], company_currency, "operations");

			let item_grid = this.frm.fields_dict["operations"].grid;
			$.each(["base_operating_cost", "base_hour_rate"], function(i, fname) {
				if (frappe.meta.get_docfield(item_grid.doctype, fname))
					item_grid.set_column_disp(fname, me.frm.doc.currency != company_currency, true);
			});
		}

		if (this.frm.fields_dict["scrap_items"]) {
			this.frm.set_currency_labels(["rate", "amount"], this.frm.doc.currency, "scrap_items");
			this.frm.set_currency_labels(["base_rate", "base_amount"], company_currency, "scrap_items");

			let item_grid = this.frm.fields_dict["scrap_items"].grid;
			$.each(["base_rate", "base_amount"], function(i, fname) {
				if (frappe.meta.get_docfield(item_grid.doctype, fname))
					item_grid.set_column_disp(fname, me.frm.doc.currency != company_currency, true);
			});
		}

		if (this.frm.fields_dict["additional_costs"]) {
			this.frm.set_currency_labels(["rate", "amount"], this.frm.doc.currency, "additional_costs");
			this.frm.set_currency_labels(["base_rate", "base_amount"], company_currency, "additional_costs");

			var additional_costs_grid = this.frm.fields_dict["additional_costs"].grid;
			$.each(["base_rate", "base_amount"], function(i, fname) {
				if (frappe.meta.get_docfield(additional_costs_grid.doctype, fname))
					additional_costs_grid.set_column_disp(fname, me.frm.doc.currency != company_currency, true);
			});
		}

		if (this.frm.fields_dict["taxes"]) {
			this.frm.set_currency_labels([
				"tax_amount", "advance_tax", "total", "tax_amount_after_discount_amount", "displayed_total",
			], this.frm.doc.currency, "taxes");

			this.frm.set_currency_labels([
				"base_tax_amount", "base_advance_tax", "base_total", "base_tax_amount_after_discount_amount", "base_displayed_total",
			], company_currency, "taxes");
		}

		if (this.frm.fields_dict["advances"]) {
			this.frm.set_currency_labels([
				"advance_amount", "paid_amount", "advance_tax", "advance_total", "allocated_tax", "allocated_amount",
			], this.frm.doc.party_account_currency, "advances");
		}

		// toggle columns
		if (this.frm.fields_dict["taxes"]) {
			var tax_grid = this.frm.fields_dict["taxes"].grid;
			$.each(["base_tax_amount", "base_advance_tax", "base_total", "base_tax_amount_after_discount_amount",
				"base_displayed_total"], function(i, fname) {
				if (frappe.meta.get_docfield(tax_grid.doctype, fname))
					tax_grid.set_column_disp(fname, me.frm.doc.currency != company_currency, true);
			});
		}

		let item_grid = this.frm.fields_dict["items"].grid;
		$.each([
			"base_rate", "base_price_list_rate", "base_amount", "base_rate_with_margin", "base_alt_uom_rate",
			"base_amount_before_discount", "base_total_discount",
			"base_amount_before_depreciation", "base_depreciation_amount", "base_underinsurance_amount",
			"base_item_taxes_before_discount", "base_tax_inclusive_amount_before_discount", "base_tax_inclusive_rate_before_discount",
			"base_retail_rate", "base_retail_amount",
			"base_child_operating_cost", "base_child_unit_operating_cost",
		], function(i, fname) {
			if (frappe.meta.get_docfield(item_grid.doctype, fname))
				item_grid.set_column_disp(fname, me.frm.doc.currency != company_currency, true);
		});

		var show_exclusive = (me.frm.doc.taxes || []).filter(function(d) {return d.included_in_print_rate === 1;}).length;

		$.each([
			"tax_exclusive_price_list_rate", "tax_exclusive_rate", "tax_exclusive_amount",
			"tax_exclusive_discount_amount", "tax_exclusive_rate_with_margin",
			"tax_exclusive_amount_before_discount", "tax_exclusive_total_discount",
			"tax_exclusive_amount_before_depreciation", "tax_exclusive_depreciation_amount", "tax_exclusive_underinsurance_amount",
		], function(i, fname) {
			if (frappe.meta.get_docfield(item_grid.doctype, fname))
				item_grid.set_column_disp(fname, show_exclusive, true);
		});

		$.each([
			"base_tax_exclusive_price_list_rate", "base_tax_exclusive_rate", "base_tax_exclusive_amount",
			"base_tax_exclusive_rate_with_margin",
			"base_tax_exclusive_amount_before_discount", "base_tax_exclusive_total_discount",
			"base_tax_exclusive_amount_before_depreciation", "base_tax_exclusive_depreciation_amount", "base_tax_exclusive_underinsurance_amount",
		], function(i, fname) {
			if (frappe.meta.get_docfield(item_grid.doctype, fname))
				item_grid.set_column_disp(fname, (show_exclusive && (me.frm.doc.currency != company_currency)), true);
		});

		var apply_taxes_on_retail = (me.frm.doc.items || []).filter(d => cint(d.apply_taxes_on_retail)).length;
		var show_net = cint(me.frm.doc.discount_amount) || apply_taxes_on_retail || show_exclusive;

		$.each(["taxable_rate", "taxable_amount", "net_rate", "net_amount"], function(i, fname) {
			if (frappe.meta.get_docfield(item_grid.doctype, fname))
				item_grid.set_column_disp(fname, show_net, true);
		});

		$.each(["base_taxable_rate", "base_taxable_amount", "base_net_rate", "base_net_amount"], function(i, fname) {
			if (frappe.meta.get_docfield(item_grid.doctype, fname))
				item_grid.set_column_disp(fname, (show_net && (me.frm.doc.currency != company_currency)), true);
		});

		// set labels
		var $wrapper = $(this.frm.wrapper);
	}

	recalculate() {
		this.calculate_taxes_and_totals();
	}

	recalculate_values() {
		this.calculate_taxes_and_totals();
	}

	calculate_charges() {
		this.calculate_taxes_and_totals();
	}

	disable_rounded_total() {
		this.calculate_taxes_and_totals();
	}

	ignore_pricing_rule() {
		this.apply_pricing_rule();
	}

	apply_pricing_rule(item, from_other_item) {
		if (this.in_apply_pricing_rule_from_other_item) {
			return;
		}

		let args = this._get_args(item);
		if (!args.items || !args.items.length) {
			return;
		}

		if (from_other_item) {
			this.in_apply_pricing_rule_from_other_item = true;
		}

		return this.frm.call({
			method: "erpnext.accounts.doctype.pricing_rule.pricing_rule.apply_pricing_rule",
			args: {
				args: args,
				doc: this.frm.doc,
			},
			callback: (r) => {
				if (r.message) {
					this._set_values_for_item_list(r.message);
				}
			},
			always: () => {
				if (from_other_item) {
					this.in_apply_pricing_rule_from_other_item = false;
				}
			},
		});
	}

	_get_merged_args(item) {
		if (!item) {
			return {};
		}
		let args = this._get_args(item, true);
		let items = args["items"];
		delete args["items"];
		Object.assign(args, items[0]);
		args.doctype = this.frm.doc.doctype;
		args.name = this.frm.doc.name;
		return args;
	}

	_get_args(item, include_missing_item_codes) {
		let me = this;
		return {
			"items": this._get_item_list(item, include_missing_item_codes),
			"customer": me.frm.doc.customer,
			"bill_to": me.frm.doc.bill_to,
			"quotation_to": me.frm.doc.quotation_to,
			"party_name": me.frm.doc.party_name,
			"customer_group": me.frm.doc.customer_group,
			"territory": me.frm.doc.territory,
			"supplier": me.frm.doc.supplier,
			"supplier_group": me.frm.doc.supplier_group,
			"currency": me.frm.doc.currency,
			"conversion_rate": me.frm.doc.conversion_rate,
			"retail_price_list": me.frm.doc.retail_price_list,
			"price_list": me.frm.doc.selling_price_list || me.frm.doc.buying_price_list,
			"price_list_currency": me.frm.doc.price_list_currency,
			"plc_conversion_rate": me.frm.doc.plc_conversion_rate,
			"company": me.frm.doc.company,
			"transaction_date": me.frm.doc.transaction_date || me.frm.doc.posting_date,
			"bill_date": me.frm.doc.bill_date,
			"transaction_type_name": me.frm.doc.transaction_type,
			"campaign": me.frm.doc.campaign,
			"sales_partner": me.frm.doc.sales_partner,
			"ignore_pricing_rule": me.frm.doc.ignore_pricing_rule,
			"doctype": me.frm.doc.doctype,
			"name": me.frm.doc.name,
			"is_return": cint(me.frm.doc.is_return),
			"update_stock": in_list(["Sales Invoice", "Purchase Invoice"], me.frm.doc.doctype) ? cint(me.frm.doc.update_stock) : 0,
			"conversion_factor": me.frm.doc.conversion_factor,
			"pos_profile": me.frm.doc.doctype == "Sales Invoice" ? me.frm.doc.pos_profile : "",
			"coupon_code": me.frm.doc.coupon_code,
			"applies_to_item": me.frm.doc.applies_to_item,
		};
	}

	_get_item_list(item, include_missing_item_codes) {
		let item_list = [];
		let append_item = function(d) {
			if (d.item_code || include_missing_item_codes) {
				let item_args = {
					"doctype": d.doctype,
					"name": d.name,
					"child_docname": d.name,
					"item_code": d.item_code,
					"item_group": d.item_group,
					"brand": d.brand,
					"qty": d.qty,
					"stock_qty": d.stock_qty,
					"uom": d.uom,
					"stock_uom": d.stock_uom,
					"net_weight_per_unit": d.net_weight_per_unit,
					"net_weight": d.net_weight,
					"gross_weight_per_unit": d.gross_weight_per_unit,
					"gross_weight": d.gross_weight,
					"weight_uom": d.weight_uom,
					"parenttype": d.parenttype,
					"parent": d.parent,
					"pricing_rules": d.pricing_rules,
					"is_free_item": d.is_free_item,
					"batch_no": d.batch_no,
					"warehouse": d.warehouse,
					"serial_no": d.serial_no,
					"discount_percentage": d.discount_percentage || 0.0,
					"price_list_rate": d.price_list_rate,
					"conversion_factor": d.conversion_factor || 1.0,
					"apply_taxes_on_retail": d.apply_taxes_on_retail,
					"allow_zero_valuation_rate": d.allow_zero_valuation_rate,
					"customs_tariff_number": d.customs_tariff_number,
					"item_tax_template": d.item_tax_template,
					"service_template": d.service_template,
					"service_template_detail": d.service_template_detail,

					"quotation": d.quotation,
					"quotation_item": d.quotation_item,
					"sales_order": d.sales_order,
					"sales_order_item": d.sales_order_item,
					"delivery_note": d.delivery_note,
					"delivery_note_item": d.delivery_note_item,
					"proforma_invoice": d.proforma_invoice,
					"proforma_invoice_item": d.proforma_invoice_item,
					"sales_invoice": d.sales_invoice,
					"sales_invoice_item": d.sales_invoice_item,

					"material_request": d.material_request,
					"material_request_item": d.material_request_item,
					"supplier_quotation": d.supplier_quotation,
					"supplier_quotation_item": d.supplier_quotation_item,
					"purchase_order": d.purchase_order,
					"purchase_order_item": d.purchase_order_item,
					"purchase_receipt": d.purchase_receipt,
					"purchase_receipt_item": d.purchase_receipt_item,
					"purchase_invoice": d.purchase_invoice,
					"purchase_invoice_item": d.purchase_invoice_item,
				};

				// if doctype is Quotation Item / Sales Order Iten then add Margin Type and rate in item_list
				if (frappe.meta.has_field(d.doctype, "margin_type")) {
					item_args["margin_type"] = d.margin_type;
					item_args["margin_rate_or_amount"] = d.margin_rate_or_amount;
				}

				for (let func of erpnext.update_item_args_for_pricing_hooks || []) {
					func.apply(this, [d, item_args]);
				}

				item_list.push(item_args);
			}
		};

		if (item) {
			if (Array.isArray(item)) {
				for (let d of item) {
					append_item(d);
				}
			} else {
				append_item(item);
			}
		} else {
			$.each(this.frm.doc["items"] || [], function(i, d) {
				append_item(d);
			});
		}
		return item_list;
	}

	_set_values_for_item_list(children) {
		let other_item_rows = [];
		let apply_price_list_rows = [];

		for (let d of children) {
			let item_row = frappe.get_doc(d.doctype, d.name);
			if (!item_row) {
				continue;
			}

			for (let [k, v] of Object.entries(d)) {
				if (
					!["doctype", "name", "parent", "parenttype", "discount_amount", "discount_percentage"].includes(k)
					&& frappe.meta.has_field(d.doctype, k)
				) {
					frappe.model.set_value(d.doctype, d.name, k, v);
				}
			}

			if (d.pricing_rule_for == "Discount Amount") {
				frappe.model.set_value(d.doctype, d.name, "discount_amount", flt(d.discount_amount));
			} else if (d.pricing_rule_for == "Discount Percentage" || Object.hasOwn(d, "discount_percentage")) {
				frappe.model.set_value(d.doctype, d.name, "discount_percentage", flt(d.discount_percentage));
			}

			// if pricing rule set as blank from an existing value, apply price_list
			if (!this.frm.doc.ignore_pricing_rule && item_row.pricing_rules && !d.pricing_rules) {
				apply_price_list_rows.push(item_row);
			}

			if (d.remove_free_item) {
				this.remove_free_item_pricing_rule(d.remove_free_item, d.free_item_pricing_rule);
			}

			item_row.free_item_data = d.free_item_data;
			if (d.free_item_data) {
				this.apply_free_item_pricing_rule(d.free_item_data, item_row);
			}

			item_row.apply_rule_on_other_items = d.apply_rule_on_other_items;
			item_row.apply_rule_on = d.apply_rule_on;
			if (d.apply_rule_on_other_items) {
				let other_items = this.get_other_item_rows(d.apply_rule_on_other_items, d.apply_rule_on);
				other_item_rows = other_item_rows.concat(other_items);
			}
		}

		if (apply_price_list_rows.length) {
			this.apply_price_list(apply_price_list_rows);
		}

		other_item_rows = [...new Set(other_item_rows).difference(new Set(apply_price_list_rows))];
		if (other_item_rows.length) {
			this.apply_pricing_rule(other_item_rows, true);
		}
	}

	apply_rule_on_other_items(other_items_data, apply_rule_on) {
		let other_item_rows = this.get_other_item_rows(other_items_data, apply_rule_on);
		if (other_item_rows?.length) {
			return this.apply_pricing_rule(other_item_rows, true);
		}
	}

	get_other_item_rows(other_items_data, apply_rule_on) {
		let rows = [];
		if (!other_items_data || !apply_rule_on) {
			return rows;
		}

		let apply_rule_on_other_items = JSON.parse(other_items_data) || [];
		for (let d of this.frm.doc.items || []) {
			if (apply_rule_on_other_items.includes(d[apply_rule_on])) {
				rows.push(d);
			}
		}

		return rows;
	}

	is_free_item(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		if (cint(row.is_free_item)) {
			frappe.model.set_value(cdt, cdn, "rate", 0);
		} else {
			frappe.model.set_value(cdt, cdn, "discount_percentage", 0);
		}
	}

	apply_free_item_pricing_rule(free_item_data, row) {
		if (!free_item_data || !free_item_data.item_code) {
			return;
		}

		const update_fields = [
			"qty",
			"uom",
			"conversion_factor",
			"rate",
			"discount_percentage",
		];

		const free_rows = (this.frm.doc.items || []).filter(d => (
			d.item_code == free_item_data.item_code
			&& d.pricing_rules == free_item_data.pricing_rules
			&& d.is_free_item
		));

		let free_row;
		if (free_rows.length) {
			free_row = free_rows[0];

			for (let f of update_fields) {
				if (Object.hasOwn(free_item_data, f)) {
					free_row[f] = free_item_data[f];
				}
			}

			if (free_item_data.price_list_rate) {
				free_row.price_list_rate = flt(free_item_data.price_list_rate);
			}
		} else {
			free_row = frappe.model.add_child(
				this.frm.doc,
				frappe.meta.get_docfield(this.frm.doc.doctype, "items").options,
				"items",
				row ? row.idx + 1 : null,
			);
			const std_field_list = ["doctype"]
				.concat(frappe.model.std_fields_list)
				.concat(frappe.model.child_table_field_list);
			for (let f in free_item_data) {
				if (std_field_list.indexOf(f) === -1) {
					free_row[f] = free_item_data[f];
				}
			}
		}

		this.calculate_taxes_and_totals();
	}

	remove_free_item_on_item_change(free_item_data_before, free_item_data_after) {
		if (!free_item_data_before?.item_code) {
			return;
		}
		if (free_item_data_before.apply_rule_on_other_items) {
			let other_item_rows = this.get_other_item_rows(free_item_data_before.apply_rule_on_other_items, free_item_data_before.apply_rule_on);
			if (other_item_rows.length) {
				return this.apply_pricing_rule(other_item_rows, true);
			}
		}
		if (free_item_data_before.item_code != free_item_data_after?.item_code) {
			this.remove_free_item_pricing_rule(free_item_data_before.item_code, free_item_data_before.pricing_rules);
		}
	}

	remove_free_item_pricing_rule(remove_free_item, free_item_pricing_rule) {
		if (!remove_free_item || !free_item_pricing_rule) {
			return;
		}

		let to_remove = [];
		if (remove_free_item) {
			for (let d of this.frm.doc.items || []) {
				if (
					d.item_code == remove_free_item
					&& d.is_free_item
					&& d.pricing_rules == free_item_pricing_rule
				) {
					to_remove.push(d);
				}
			}
		}

		for (let d of to_remove) {
			this.frm.fields_dict.items.grid.grid_rows_by_docname[d.name]?.remove();
		}
	}

	set_values_from_item_onload() {
		for (let d of this.frm.doc.items || []) {
			if (d.__onload) {
				Object.assign(d, d.__onload);
			}
		}
	}

	apply_price_list(item, reset_plc_conversion) {
		if (this.in_apply_price_list) {
			return;
		}

		let args = this._get_args(item);
		if (!args.price_list) {
			return;
		}

		if (!args.items?.length && !reset_plc_conversion) {
			return;
		}

		if (reset_plc_conversion) {
			args.plc_conversion_rate = null;
		}

		this.in_apply_price_list = true;
		return this.frm.call({
			method: "erpnext.stock.get_item_details.apply_price_list",
			args: {
				args: args,
				doc: this.frm.doc,
			},
			callback: (r) => {
				if (!r.exc) {
					frappe.run_serially([
						() => this.frm.set_value("price_list_currency", r.message.parent.price_list_currency),
						() => this.frm.set_value("plc_conversion_rate", r.message.parent.plc_conversion_rate),
						() => {
							if (args.items?.length) {
								this._set_values_for_item_list(r.message.children);
								this.calculate_taxes_and_totals();
							}
						},
						() => {
							this.in_apply_price_list = false;
						},
					]);

				} else {
					this.in_apply_price_list = false;
				}
			},
		}).always(() => {
			this.in_apply_price_list = false;
		});
	}

	get_latest_price() {
		this.apply_price_list();
	}

	validate_company_is_set() {
		let valid = true;

		for (let fieldname of ["company"]) {
			if (frappe.meta.has_field(this.frm.doc.doctype, fieldname)) {
				if (!this.frm.doc[fieldname]) {
					frappe.msgprint(__("Please specify") + ": "
						+ frappe.meta.get_label(this.frm.doc.doctype, fieldname, this.frm.doc.name)
						+ ". " + __("It is needed to fetch Item Details."));
					valid = false;
				}
			}
		}

		return valid;
	}

	tc_name() {
		this.get_terms();
	}

	get_terms() {
		erpnext.utils.get_terms(this.frm.doc.tc_name, this.frm.doc, (r) => {
			if (!r.exc) {
				this.frm.set_value("terms", r.message);
			}
		});
	}

	taxes_and_charges() {
		var me = this;
		if (this.frm.doc.taxes_and_charges) {
			return this.frm.call({
				method: "erpnext.controllers.transaction_controller.get_taxes_and_charges",
				args: {
					"master_doctype": frappe.meta.get_docfield(this.frm.doc.doctype, "taxes_and_charges",
						this.frm.doc.name).options,
					"master_name": this.frm.doc.taxes_and_charges,
				},
				callback: function(r) {
					if (!r.exc) {
						if (me.frm.doc.shipping_rule && me.frm.doc.taxes) {
							for (let tax of r.message) {
								me.frm.add_child("taxes", tax);
							}

							refresh_field("taxes");
						} else {
							me.frm.set_value("taxes", r.message);
							me.calculate_taxes_and_totals();
						}
					}
				},
			});
		}
	}

	tax_category() {
		if (this.frm.updating_party_details) {
			return;
		}

		return frappe.run_serially([
			() => this.get_multiple_item_tax_maps(true),
			() => erpnext.utils.set_taxes(this.frm, "tax_category"),
		]);
	}

	customs_tariff_number(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		this.get_multiple_item_tax_maps(true, row);
	}

	item_tax_template(doc, cdt, cdn) {
		let item = frappe.get_doc(cdt, cdn);
		return this.get_item_tax_template_details(item);
	}

	get_item_tax_template_details(item) {
		let args = this._get_merged_args(item);

		return this.frm.call({
			method: "erpnext.stock.get_item_details.get_item_tax_template_details",
			args: {
				item_tax_template: item.item_tax_template || "",
				args: args,
				as_json: 1,
			},
			callback: (r) => {
				if (r.message) {
					frappe.model.set_value(item.doctype, item.name, r.message);
					this.add_taxes_from_item_tax_template(item.item_tax_rate);
					this.calculate_taxes_and_totals();
				}
			},
		});
	}

	get_multiple_item_tax_maps(with_item_tax_template, item = null) {
		let args = this._get_args(item);

		if (this.frm.doc.company && args.items.length) {
			return this.frm.call({
				method: "erpnext.stock.get_item_details.get_multiple_item_tax_maps",
				args: {
					args: args,
					with_item_tax_template: cint(with_item_tax_template),
					as_json: 1,
				},
				callback: (r) => {
					if (!r.exc) {
						$.each(this.frm.doc.items || [], (i, row) => {
							if (Object.hasOwn(r.message, row.name)) {
								let details = Object.assign({}, r.message[row.name]);

								if (with_item_tax_template) {
									row.item_tax_template = details.item_tax_template;
								}
								row.item_tax_rate = details.item_tax_rate;

								delete details["item_tax_template"];
								delete details["item_tax_rate"];

								frappe.model.set_value(row.doctype, row.name, details);
								this.add_taxes_from_item_tax_template(row.item_tax_rate);
							} else if (!item) {
								if (with_item_tax_template) {
									row.item_tax_template = null;
								}
								row.item_tax_rate = "{}";
							}
						});
						this.calculate_taxes_and_totals();
					}
				},
			});
		}
	}

	get_item_defaults_args(row) {
		let me = this;
		let items = [];

		let add_row = (item) => {
			if (item.item_code) {
				items.push({
					name: item.name,
					item_code: item.item_code,
					cost_center: item.cost_center,
					income_account: item.income_account,
					expense_account: item.expense_account,
					apply_taxes_on_retail: item.apply_taxes_on_retail,
					allow_zero_valuation_rate: me.allow_zero_valuation_rate,
					project: item.project || me.frm.doc.project,
					warehouse: item.warehouse,
					asset: item.asset,
				});
			}
		};

		if (row) {
			add_row(row);
		} else {
			for (let row of this.frm.doc.items || []) {
				add_row(row);
			}
		}

		return {
			args: {
				doctype: me.frm.doc.doctype,
				company: me.frm.doc.company,
				transaction_type_name: me.frm.doc.transaction_type,
				customer: me.frm.doc.customer,
				bill_to: me.frm.doc.bill_to,
				supplier: me.frm.doc.supplier,
				letter_of_credit: me.frm.doc.letter_of_credit,
				project: me.frm.doc.project,
				set_warehouse: me.frm.doc.set_warehouse,
				currency: me.frm.doc.currency,
			},
			items: items,
		};
	}

	update_item_defaults(set_warehouse, row) {
		let me = this;
		let args = me.get_item_defaults_args(row);
		args["set_warehouse"] = cint(set_warehouse);

		if (args.items.length) {
			return frappe.call({
				method: "erpnext.stock.get_item_details.get_item_defaults_info",
				args: args,
				callback: function(r) {
					if (r.message) {
						me.set_item_defaults(r.message);
					}
				},
			});
		}
	}

	set_item_defaults(items_dict) {
		var me = this;
		$.each(me.frm.doc.items || [], function(i, item) {
			if (item.item_code && Object.hasOwn(items_dict, item.name)) {
				if (items_dict[item.name].warehouse && item.packing_slip) {
					delete items_dict[item.name]["warehouse"];
				}

				frappe.model.set_value(item.doctype, item.name, items_dict[item.name]);
			}
		});
	}

	transaction_type() {
		let me = this;

		let args = me.get_item_defaults_args();

		return frappe.call({
			method: "erpnext.accounts.doctype.transaction_type.transaction_type.get_transaction_type_details",
			args: args,
			callback: function(r) {
				if (!r.exc) {
					me.set_item_defaults(r.message.items);

					$.each(r.message.doc || {}, function(k, v) {
						if (me.frm.fields_dict[k]) {
							if (k === "cost_center") {
								me.frm.doc[k] = v;
								me.frm.refresh_field("cost_center");
							} else {
								me.frm.set_value(k, v);
							}
						}
					});

					erpnext.utils.set_taxes(me.frm, "transaction_type");
				}
			},
		});
	}

	cost_center(doc, cdt, cdn) {
		if (cdt !== this.frm.doc.doctype) {
			return;
		}
		erpnext.utils.set_taxes(this.frm, "cost_center");
	}

	has_stin() {
		erpnext.utils.set_taxes(this.frm, "has_stin");
	}

	is_recurring() {
		// set default values for recurring documents
		if (this.frm.doc.is_recurring && this.frm.doc.__islocal) {
			frappe.msgprint(__("Please set recurring after saving"));
			this.frm.set_value("is_recurring", 0);
			return;
		}

		if (this.frm.doc.is_recurring) {
			if (!this.frm.doc.recurring_id) {
				this.frm.set_value("recurring_id", this.frm.doc.name);
			}

			var owner_email = this.frm.doc.owner == "Administrator"
				? frappe.user_info("Administrator").email
				: this.frm.doc.owner;

			this.frm.doc.notification_email_address = $.map([cstr(owner_email),
				cstr(this.frm.doc.contact_email)], function(v) { return v || null; }).join(", ");
			this.frm.doc.repeat_on_day_of_month = frappe.datetime.str_to_obj(this.frm.doc.posting_date).getDate();
		}

		refresh_many(["notification_email_address", "repeat_on_day_of_month"]);
	}

	from_date() {
		// set to_date
		if (this.frm.doc.from_date) {
			var recurring_type_map = {"Monthly": 1, "Quarterly": 3, "Half-yearly": 6,
				"Yearly": 12};

			var months = recurring_type_map[this.frm.doc.recurring_type];
			if (months) {
				var to_date = frappe.datetime.add_months(this.frm.doc.from_date,
					months);
				this.frm.doc.to_date = frappe.datetime.add_days(to_date, -1);
				refresh_field("to_date");
			}
		}
	}

	set_item_rate(item) {
		let margin_df = frappe.meta.get_docfield(item.doctype, "margin_type");

		if (item.price_list_rate) {
			if (item.rate > item.price_list_rate && margin_df) {
				// if rate is greater than price_list_rate, set margin
				// or set discount
				item.discount_amount = 0;
				item.discount_percentage = 0;

				if (!["Amount", "Percentage"].includes(item.margin_type)) {
					item.margin_type = margin_df["default"] || "Amount";
				}
				if (item.margin_type === "Amount") {
					item.margin_rate_or_amount = flt(item.rate - item.price_list_rate);
				} else {
					item.margin_rate_or_amount = (item.rate / item.price_list_rate - 1) * 100;
				}
				item.rate_with_margin = item.rate;
			} else {
				item.discount_amount = flt(item.price_list_rate - item.rate);
				item.discount_percentage = flt((1 - item.rate / item.price_list_rate) * 100.0);
				item.discount_amount = flt(item.price_list_rate) - flt(item.rate);
				item.margin_type = "";
				item.margin_rate_or_amount = 0;
				item.rate_with_margin = 0;
			}
		} else {
			item.discount_amount = 0;
			item.discount_percentage = 0.0;
			item.margin_type = "";
			item.margin_rate_or_amount = 0;
			item.rate_with_margin = 0;
		}
		item.base_rate_with_margin = item.rate_with_margin * flt(this.frm.doc.conversion_rate);

		this.set_gross_profit(item);
	}

	set_gross_profit(item) {
		if (this.frm.doc.doctype == "Sales Order" && item.valuation_rate) {
			let rate = flt(item.rate) * flt(this.frm.doc.conversion_rate || 1);
			item.gross_profit = flt(((rate - item.valuation_rate) * item.stock_qty), precision("amount", item));
		}
	}

	get_advances() {
		if (!this.frm.is_return) {
			return this.frm.call({
				method: "set_advances_for_form",
				doc: this.frm.doc,
				args: {
					include_unallocated: 1,
				},
				callback: (r) => {
					this.frm.dirty();
					this.calculate_taxes_and_totals();
				},
			});
		}
	}

	make_payment_entry(is_advance) {
		if (this.frm.doc.__onload?.make_payment_via_journal_entry) {
			return this.make_payment_journal_entry();
		}

		return frappe.call({
			method: "erpnext.accounts.doctype.payment_entry.payment_entry.get_payment_entry_for_form",
			args: {
				dt: this.frm.doc.doctype,
				dn: this.frm.doc.name,
				is_advance: cint(is_advance),
			},
			callback: (r) => {
				let doclist = frappe.model.sync(r.message);
				frappe.set_route("Form", doclist[0].doctype, doclist[0].name);
			},
		});
	}

	make_payment_journal_entry() {
		let method;
		if (["Sales Invoice", "Purchase Invoice"].includes(this.frm.doc.doctype)) {
			method = "erpnext.accounts.doctype.journal_entry.journal_entry.get_payment_entry_against_invoice";
		} else {
			method = "erpnext.accounts.doctype.journal_entry.journal_entry.get_payment_entry_against_order";
		}

		return frappe.call({
			method: method,
			args: {
				dt: this.frm.doc.doctype,
				dn: this.frm.doc.name,
			},
			callback: (r) => {
				let doclist = frappe.model.sync(r.message);
				frappe.set_route("Form", doclist[0].doctype, doclist[0].name);
			},
		});
	}

	set_query_for_batch(doc, cdt, cdn) {
		// Show item's batches in the dropdown of batch no

		var me = this;
		var item = frappe.get_doc(cdt, cdn);

		if (!item.item_code) {
			frappe.throw(__("Please enter Item Code to get Batch Nos"));
		} else if (doc.doctype == "Purchase Receipt" || doc.doctype == "Purchase Invoice") {
			return {
				filters: {"item": item.item_code},
			};
		} else {
			let filters = {
				"item_code": item.item_code,
				"posting_date": me.frm.doc.posting_date || frappe.datetime.nowdate(),
				"transaction_type": doc.transaction_type,
			};

			if (doc.is_return) {
				filters["is_return"] = 1;
			}

			if (item.warehouse) filters["warehouse"] = item.warehouse;

			return {
				query: "erpnext.controllers.queries.get_batch_no",
				filters: filters,
			};
		}
	}

	payment_terms_template() {
		let me = this;
		const doc = this.frm.doc;
		if (doc.payment_terms_template && doc.doctype !== "Delivery Note") {
			var posting_date = doc.posting_date || doc.transaction_date;
			return frappe.call({
				method: "erpnext.accounts.doctype.payment_terms_template.payment_terms_template.get_payment_terms",
				args: {
					terms_template: doc.payment_terms_template,
					posting_date: posting_date,
					bill_date: doc.bill_date,
					delivery_date: doc.delivery_date || doc.schedule_date,
					grand_total: this.get_payable_amount(),
				},
				callback: function(r) {
					if (r.message && !r.exc) {
						me.frm.set_value("payment_schedule", r.message);
					}
				},
			});
		}
	}

	payment_term(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		if (row.payment_term) {
			frappe.call({
				method: "erpnext.accounts.doctype.payment_terms_template.payment_terms_template.get_payment_term_details",
				args: {
					term: row.payment_term,
					posting_date: this.frm.doc.posting_date || this.frm.doc.transaction_date,
					bill_date: this.frm.doc.bill_date,
					delivery_date: this.frm.doc.delivery_date || this.frm.doc.schedule_date,
					grand_total: this.get_payable_amount(),
				},
				callback: function(r) {
					if (r.message && !r.exc) {
						for (let d in r.message) {
							frappe.model.set_value(cdt, cdn, d, r.message[d]);
						}
					}
				},
			});
		}
	}

	get_payable_amount() {
		let grand_total = flt(this.frm.doc.rounded_total || this.frm.doc.grand_total);

		if (this.frm.doc.write_off_amount) {
			grand_total -= flt(this.frm.doc.write_off_amount);
		}
		if (this.frm.doc.total_advance) {
			grand_total -= flt(this.frm.doc.total_advance);
		}

		return grand_total;
	}

	blanket_order(doc, cdt, cdn) {
		var me = this;
		var item = locals[cdt][cdn];
		if (item.blanket_order && (item.parenttype == "Sales Order" || item.parenttype == "Purchase Order")) {
			frappe.call({
				method: "erpnext.stock.get_item_details.get_blanket_order_details",
				args: {
					item_code: item.item_code,
					company: doc.company,
					doctype: doc.doctype,
					customer: doc.customer,
					supplier: doc.supplier,
					blanket_order: item.blanket_order,
					transaction_date: doc.transaction_date,
				},
				callback: function(r) {
					if (!r.message) {
						frappe.throw(__("Invalid Blanket Order for the selected Customer and Item"));
					} else {
						frappe.run_serially([
							() => frappe.model.set_value(cdt, cdn, "blanket_order_rate", r.message.blanket_order_rate),
							() => me.frm.script_manager.trigger("price_list_rate", cdt, cdn),
						]);
					}
				},
			});
		}
	}

	set_warehouse() {
		erpnext.utils.autofill_warehouse(this.frm.doc.items, "warehouse", this.frm.doc.set_warehouse);
	}

	carton_type(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		this.get_item_packaging_details(row);
	}

	carton_qty(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		if (row.carton_qty && row.qty_per_carton) {
			let qty = flt(row.qty_per_carton) * cint(row.carton_qty);
			frappe.model.set_value(row.doctype, row.name, "qty", qty);
		} else {
			this.calculate_taxes_and_totals();
		}
	}

	get_item_packaging_details(row) {
		return frappe.call({
			method: "erpnext.stock.get_item_details.get_item_packaging_details",
			args: {
				item_code: row.item_code,
				carton_type: row.carton_type,
				weight_uom: row.weight_uom,
				get_default: 0,
			},
			callback: (r) => {
				if (r.message) {
					frappe.run_serially([
						() => frappe.model.set_value(row.doctype, row.name, r.message),
						() => this.calculate_taxes_and_totals(),
					]);
				}
			},
		});
	}

	coupon_code() {
		this.apply_pricing_rule();
	}

	campaign() {
		this.apply_pricing_rule();
	}

	add_get_latest_price_button() {
		let me = this;
		me.frm.add_custom_button(__("Get Latest Prices"), function() {
			me.get_latest_price();
		}, __("Prices"));
	}

	add_update_price_list_button() {
		let me = this;
		if (frappe.model.can_create("Item Price")) {
			me.frm.add_custom_button(__("Update Price List"), function() {
				me.update_item_prices();
			}, __("Prices"));
		}
	}
};

erpnext._TransactionController = erpnext.TransactionController;
