// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.provide("erpnext.stock.reorder_proposal");

// The same colours as Item Reorder Status
erpnext.stock.reorder_proposal.status_colors = {
	"Backorder": "orange",
	"Out of Stock": "red",
	"Low Stock": "orange",
	"On Order": "blue",
	"OK": "green",
	"Excess": "purple",
};

// Green and blue need darker shades to read as text, as in Item Reorder Status
erpnext.stock.reorder_proposal.theme_color = (color) => `var(--${color}-${{green: 800, blue: 700}[color] || 600})`;

// Row colours as in Item Reorder Status: the grid is rows to scan, so zeros fade out
erpnext.stock.reorder_proposal.get_row_style = function(fieldname, row) {
	let gray_if_zero = (value) => (flt(value) ? {} : {color: "var(--gray-500)"});

	switch (fieldname) {
		case "reorder_status": {
			let color = erpnext.stock.reorder_proposal.status_colors[row.reorder_status];
			return color ? {color: erpnext.stock.reorder_proposal.theme_color(color)} : {};
		}
		case "movement_class": {
			let color = (erpnext.stock.reorder_proposal.class_colors || {})[row.movement_class];
			return color ? {color: erpnext.stock.reorder_proposal.theme_color(color)} : {};
		}
		case "projected_qty":
			return flt(row.projected_qty) < 0 ? {color: "var(--red-600)"} : gray_if_zero(row.projected_qty);
		case "suggested_qty":
			return flt(row.suggested_qty) ? {"font-weight": "bold"} : {color: "var(--gray-500)"};
		case "qty": {
			// Compared with the suggested qty in stock qty (the order qty may be in another UOM), at the precision both
			// are shown in
			let qty_precision = precision("stock_qty", row);
			let stock_qty = flt(row.stock_qty, qty_precision);
			let suggested_qty = flt(row.suggested_qty, qty_precision);
			if (flt(row.qty) && stock_qty < suggested_qty) {
				return {color: "var(--orange-600)"};
			}
			if (flt(row.qty) && erpnext.stock.reorder_proposal.is_ordering_more(row, stock_qty, suggested_qty)) {
				return {color: erpnext.stock.reorder_proposal.theme_color("purple")};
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
};

// Ordering more than needed, heading towards excess: anything when nothing is suggested, else a whole order unit or
// more above the suggested qty (in stock qty). Rounding up to packs adds less than an order unit, and the qty Get
// Items filled in (which may be raised to the minimum order qty) is never more.
erpnext.stock.reorder_proposal.is_ordering_more = function(row, stock_qty, suggested_qty) {
	if (suggested_qty <= 0) {
		return true;
	}
	let order_unit = flt(row.conversion_factor) || 1;
	return stock_qty - suggested_qty >= order_unit && flt(row.qty) != flt(row.proposed_qty);
};

frappe.ui.form.on("Reorder Proposal", {
	setup(frm) {
		frm.events.setup_formatters(frm);
	},

	refresh(frm) {
		erpnext.hide_company(frm);
		frm.events.setup_buttons(frm);
		frm.events.set_class_colors(frm);
	},

	setup_formatters(frm) {
		let fieldnames = ["reorder_status", "movement_class", "projected_qty", "suggested_qty", "qty", "available_in_other_areas", "rate", "amount"];
		for (let fieldname of fieldnames) {
			let df = frappe.meta.get_docfield("Reorder Proposal Item", fieldname);
			df.formatter = (value, df, options, row) => {
				options = Object.assign({}, options);
				options.css = erpnext.stock.reorder_proposal.get_row_style(df.fieldname, row || {});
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
	},

	set_class_colors(frm) {
		// Loaded once: there are only a few classes
		if (erpnext.stock.reorder_proposal.class_colors) {
			return;
		}

		frappe.db.get_list("Item Movement Class", {fields: ["name", "indicator_color"], limit: 0}).then((classes) => {
			erpnext.stock.reorder_proposal.class_colors = {};
			for (let d of classes) {
				erpnext.stock.reorder_proposal.class_colors[d.name] = d.indicator_color;
			}
			frm.refresh_field("items");
		});
	},

	setup_buttons(frm) {
		if (frm.doc.docstatus == 0) {
			frm.add_custom_button(__("Get Items"), () => frm.events.get_items(frm));
		}

		if (frm.doc.reorder_area) {
			frm.add_custom_button(__("Item Reorder Status"), () => {
				frappe.route_options = {
					company: frm.doc.company,
					reorder_area: frm.doc.reorder_area,
				};
				frappe.set_route("query-report", "Item Reorder Status");
			}, __("View"));
		}
	},

	get_items(frm) {
		if (!frm.doc.reorder_area) {
			frappe.msgprint(__("Please select a Reorder Area first"));
			return;
		}

		// Refreshes the rows: the buyer's changes and rows added by hand are kept
		frm.call({
			method: "get_items",
			doc: frm.doc,
			freeze: true,
			freeze_message: __("Getting items to order..."),
		}).then(() => frm.dirty());
	},

	get_row_details(frm, row, material_request_type = null, uom = null, keep_qty = false) {
		return frappe.call({
			method: "erpnext.stock.doctype.reorder_proposal.reorder_proposal.get_item_details_for_form",
			args: {
				proposal: frm.doc,
				item_code: row.item_code,
				material_request_type: material_request_type,
				uom: uom,
			},
		}).then((r) => {
			let details = r.message || {};
			if (keep_qty && details.uom == row.uom) {
				delete details.qty;
			} else if (keep_qty) {
				// The same stock qty in the new order UOM
				details.qty = details.conversion_factor
					? flt(flt(row.stock_qty) / flt(details.conversion_factor), precision("qty", row))
					: row.qty;
			}
			// The UOM set here comes with its details: its trigger needn't fetch them again
			row.__details_uom = details.uom;
			return frappe.model.set_value(row.doctype, row.name, details);
		}).then(() => frm.events.calculate_row_amount(frm, row));
	},

	calculate_row_amount(frm, row) {
		row.stock_qty = flt(flt(row.qty) * flt(row.conversion_factor), precision("stock_qty", row));
		row.amount = flt(flt(row.qty) * flt(row.rate), precision("amount", row));
		frm.refresh_field("items");
		frm.events.calculate_totals(frm);
	},

	calculate_totals(frm) {
		let total_value = 0;
		for (let d of frm.doc.items || []) {
			if (!d.dismiss) {
				total_value += flt(d.amount);
			}
		}
		frm.set_value("total_value", flt(total_value, precision("total_value")));
	},
});

frappe.ui.form.on("Reorder Proposal Item", {
	item_code(frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		if (row.item_code) {
			// The item's own request type, not the row's default
			frm.events.get_row_details(frm, row);
		}
	},

	material_request_type(frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		if (row.item_code) {
			// The order UOM follows the type: the purchase UOM for purchases. A qty the buyer typed is kept.
			let keep_qty = flt(row.qty) && flt(row.qty) != flt(row.proposed_qty);
			frm.events.get_row_details(frm, row, row.material_request_type, null, keep_qty);
		}
	},

	uom(frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		if (row.item_code && row.uom && row.uom != row.__details_uom) {
			// As on transactions, the order qty stays as entered: the stock qty and rate follow the new UOM
			frm.events.get_row_details(frm, row, row.material_request_type, row.uom, true);
		}
	},

	qty(frm, cdt, cdn) {
		frm.events.calculate_row_amount(frm, locals[cdt][cdn]);
	},

	dismiss(frm) {
		frm.events.calculate_totals(frm);
	},

	items_remove(frm) {
		frm.events.calculate_totals(frm);
	},
});
