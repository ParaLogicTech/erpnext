// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.provide("erpnext.stock");

erpnext.stock.ReorderProposalController = class ReorderProposalController extends frappe.ui.form.Controller {
	setup() {
		this.setup_formatters();
	}

	refresh() {
		erpnext.hide_company(this.frm);
		this.setup_buttons();
	}

	setup_formatters() {
		let fieldnames = ["reorder_status", "movement_class", "projected_qty", "suggested_qty", "qty", "available_in_other_areas", "rate", "amount"];
		for (let fieldname of fieldnames) {
			let df = frappe.meta.get_docfield("Reorder Proposal Item", fieldname);
			df.formatter = (value, df, options, row) => {
				options = Object.assign({}, options);
				options.css = this.get_row_style(df.fieldname, row || {});
				// Statuses are fixed keys: show them translated
				if (df.fieldname == "reorder_status" && value) {
					value = __(value);
				}

				// The plan explains the suggested qty. Rows added by hand may have none.
				if (df.fieldname == "suggested_qty" && row && row.item_reorder_plan) {
					options.link_href = `/app/item-reorder-plan/${encodeURIComponent(row.item_reorder_plan)}`;
					options.link_target = "_blank";
				}
				return frappe.format(value, df, options, row, true);
			};
		}
	}

	setup_buttons() {
		if (this.frm.doc.docstatus == 0) {
			this.frm.add_custom_button(__("Get Items"), () => this.get_items());
		}

		if (this.frm.doc.reorder_area) {
			this.frm.add_custom_button(__("Item Reorder Status"), () => {
				frappe.route_options = {
					company: this.frm.doc.company,
					reorder_area: this.frm.doc.reorder_area,
				};
				frappe.set_route("query-report", "Item Reorder Status");
			}, __("View"));
		}
	}

	// Row colours as in Item Reorder Status: the grid is rows to scan, so zeros fade out
	get_row_style(fieldname, row) {
		let theme_color = erpnext.stock.reorder.theme_color;
		let gray_if_zero = (value) => (flt(value) ? {} : {color: "var(--gray-500)"});

		switch (fieldname) {
			case "reorder_status": {
				let color = erpnext.stock.reorder.status_colors[row.reorder_status];
				return color ? {color: theme_color(color)} : {};
			}
			case "movement_class": {
				let color = (this.frm.doc.__onload?.class_colors || {})[row.movement_class];
				return color ? {color: theme_color(color)} : {};
			}
			case "projected_qty":
				return flt(row.projected_qty) < 0 ? {color: "var(--red-600)"} : gray_if_zero(row.projected_qty);
			case "suggested_qty":
				return flt(row.suggested_qty) ? {"font-weight": "bold"} : {color: "var(--gray-500)"};
			case "qty": {
				// Compared with the suggested qty in stock qty (the order qty may be in another UOM), at the precision
				// both are shown in
				let qty_precision = precision("stock_qty", row);
				let stock_qty = flt(row.stock_qty, qty_precision);
				let suggested_qty = flt(row.suggested_qty, qty_precision);
				if (flt(row.qty) && stock_qty < suggested_qty) {
					return {color: "var(--orange-600)"};
				}
				if (flt(row.qty) && this.is_ordering_more(row, stock_qty, suggested_qty)) {
					return {color: theme_color("purple")};
				}
				return gray_if_zero(row.qty);
			}
			case "available_in_other_areas":
				// A transfer may be possible
				return flt(row.available_in_other_areas) > 0 ? {color: "var(--green-800)"} : {color: "var(--gray-500)"};
			case "rate":
				// No known cost
				return flt(row.rate) <= 0 ? {color: "var(--red-600)"} : {};
			case "amount":
				return gray_if_zero(row.amount);
		}
		return {};
	}

	// Ordering more than needed, heading towards excess: anything when nothing is suggested, else a whole order unit or
	// more above the suggested qty (in stock qty). Rounding up to packs adds less than an order unit, and the qty Get
	// Items filled in (which may be raised to the minimum order qty) is never more.
	is_ordering_more(row, stock_qty, suggested_qty) {
		if (suggested_qty <= 0) {
			return true;
		}
		let order_unit = flt(row.conversion_factor) || 1;
		return stock_qty - suggested_qty >= order_unit && flt(row.qty) != flt(row.proposed_qty);
	}

	get_items() {
		if (!this.frm.doc.reorder_area) {
			frappe.msgprint(__("Please select a Reorder Area first"));
			return;
		}

		// Refreshes the rows: the buyer's changes and rows added by hand are kept
		this.frm.call({
			method: "get_items",
			doc: this.frm.doc,
			freeze: true,
			freeze_message: __("Getting items to order..."),
		}).then(() => this.frm.dirty());
	}

	item_code(doc, cdt, cdn) {
		let row = locals[cdt][cdn];
		if (row.item_code) {
			// The item's own request type, not the row's default
			this.get_row_details(row);
		}
	}

	uom(doc, cdt, cdn) {
		let row = locals[cdt][cdn];
		if (row.item_code && row.uom && row.uom != row.__details_uom) {
			// As on transactions, the order qty stays as entered: the stock qty and rate follow the new UOM
			this.get_row_details(row, row.material_request_type, row.uom, true);
		}
	}

	qty(doc, cdt, cdn) {
		this.calculate_row_amount(locals[cdt][cdn]);
	}

	dismiss() {
		this.calculate_totals();
	}

	items_remove() {
		this.calculate_totals();
	}

	get_row_details(row, material_request_type = null, uom = null, keep_qty = false) {
		return frappe.call({
			method: "erpnext.stock.doctype.reorder_proposal.reorder_proposal.get_item_details_for_form",
			args: {
				proposal: this.frm.doc,
				item_code: row.item_code,
				material_request_type: material_request_type,
				uom: uom,
			},
		}).then((r) => {
			let details = r.message || {};
			if (keep_qty) {
				delete details.qty;
			}
			// The UOM set here comes with its details: its trigger needn't fetch them again
			row.__details_uom = details.uom;
			return frappe.model.set_value(row.doctype, row.name, details);
		}).then(() => this.calculate_row_amount(row));
	}

	calculate_row_amount(row) {
		row.stock_qty = flt(flt(row.qty) * flt(row.conversion_factor), precision("stock_qty", row));
		row.amount = flt(flt(row.qty) * flt(row.rate), precision("amount", row));
		this.frm.refresh_field("items");
		this.calculate_totals();
	}

	calculate_totals() {
		let total_value = 0;
		for (let d of this.frm.doc.items || []) {
			if (!d.dismiss) {
				total_value += flt(d.amount);
			}
		}
		this.frm.set_value("total_value", flt(total_value, precision("total_value")));
	}
};

extend_cscript(cur_frm.cscript, new erpnext.stock.ReorderProposalController({frm: cur_frm}));
