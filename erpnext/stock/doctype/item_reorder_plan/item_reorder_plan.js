// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.provide("erpnext.stock.item_reorder_plan");

// The same colours as Item Reorder Status
erpnext.stock.item_reorder_plan.status_colors = {
	"Backorder": "orange",
	"Out of Stock": "red",
	"Low Stock": "orange",
	"On Order": "blue",
	"OK": "green",
	"Excess": "purple",
};

// Green and blue need darker shades to read as text
erpnext.stock.item_reorder_plan.theme_color = (color) => `var(--${color}-${{green: 800, blue: 700}[color] || 600})`;

// Field colours as in Item Reorder Status, by the plan's values. No greys for zeros: the form shows one plan, not rows
// to scan
erpnext.stock.item_reorder_plan.get_field_style = function(fieldname, doc) {
	let theme_color = erpnext.stock.item_reorder_plan.theme_color;
	let red_if_not_positive = (value) => (flt(value) <= 0 ? {color: "var(--red-600)"} : {});

	switch (fieldname) {
		case "status": {
			let color = erpnext.stock.item_reorder_plan.status_colors[doc.status];
			return color ? {color: theme_color(color)} : {};
		}
		case "movement_class": {
			let color = (erpnext.stock.item_reorder_plan.class_colors || {})[doc.movement_class];
			return color ? {color: theme_color(color)} : {};
		}
		case "lead_time_source":
			// A fallback: neither the item nor its supplier has a lead time
			return doc.lead_time_source == "Policy" ? {color: "var(--yellow-700)"} : {};
		case "returned_picks_12m":
			// Customer returns, already taken off the picks
			return flt(doc.returned_picks_12m) > 0 ? {color: "var(--red-600)"} : {};
		case "picks_12m":
		case "qty_12m":
		case "valuation_rate":
			return red_if_not_positive(doc[fieldname]);
		case "actual_qty": {
			// An empty shelf matters only for items that should be stocked
			let is_shortage = flt(doc.actual_qty) < 0 || (flt(doc.actual_qty) == 0 && flt(doc.reorder_level) > 0);
			return is_shortage ? {color: "var(--red-600)"} : {};
		}
		case "projected_qty":
			return flt(doc.projected_qty) < 0 ? {color: "var(--red-600)"} : {};
		case "suggested_qty":
			return flt(doc.suggested_qty) ? {"font-weight": "bold"} : {};
		case "excess_qty":
		case "excess_value":
			return flt(doc[fieldname]) > 0 ? {color: "var(--orange-600)"} : {};
		case "stock_value":
			// Stock without value means a missing rate
			return flt(doc.stock_value) < 0 || (flt(doc.stock_value) == 0 && flt(doc.actual_qty) > 0)
				? {color: "var(--red-600)"} : {};
	}
	return {};
};

frappe.ui.form.on("Item Reorder Plan", {
	setup(frm) {
		frm.events.setup_currency_fields(frm);
		frm.events.setup_formatters(frm);
	},

	refresh(frm) {
		erpnext.hide_company(frm);
		// Only the calculation writes plans: no role can, but Administrator has every permission
		frm.disable_save();
		frm.events.setup_buttons(frm);
		frm.events.setup_dashboard(frm);
		frm.events.render_monthly_demand(frm);
		frm.events.set_class_colors(frm);
		frm.events.set_live_values(frm);
	},

	setup_currency_fields(frm) {
		// Virtual fields can't have it on the server, where options compute their value: set it for display only
		for (let fieldname of ["stock_value", "excess_value"]) {
			frappe.meta.get_docfield(frm.doctype, fieldname).options = "Company:company:default_currency";
		}
	},

	setup_formatters(frm) {
		let fieldnames = [
			"status", "movement_class", "lead_time_source", "picks_12m", "returned_picks_12m", "qty_12m", "valuation_rate",
			"actual_qty", "projected_qty", "suggested_qty", "excess_qty", "excess_value", "stock_value",
		];
		for (let fieldname of fieldnames) {
			let df = frappe.meta.get_docfield(frm.doctype, fieldname);
			df.formatter = (value, df, options, doc) => {
				options = Object.assign({}, options);
				options.css = erpnext.stock.item_reorder_plan.get_field_style(df.fieldname, doc || {});
				// Statuses and lead time sources are fixed keys: show them translated
				if (["status", "lead_time_source"].includes(df.fieldname) && value) {
					value = __(value);
				}
				return frappe.format(value, df, options, doc, true);
			};
		}
	},

	setup_buttons(frm) {
		frm.add_custom_button(__("Item Reorder Status"), () => {
			frappe.route_options = {
				company: frm.doc.company,
				reorder_area: frm.doc.reorder_area,
				item_code: frm.doc.item_code,
			};
			frappe.set_route("query-report", "Item Reorder Status");
		}, __("View"));
	},

	setup_dashboard(frm) {
		let months = frm.events.get_months(frm);
		if (!months.length) {
			return;
		}

		let section = frm.dashboard.add_section("", __("Monthly Demand"));
		let chart_wrapper = $("<div>").appendTo(section);
		new frappe.Chart(chart_wrapper[0], {
			// A bar chart, with the forecast drawn as a line: "axis-mixed" is a line chart, whose axis doesn't start at 0
			type: "bar",
			height: 220,
			colors: ["blue", "orange"],
			data: {
				labels: months.map((d) => d.label),
				datasets: [
					{name: __("Qty"), values: months.map((d) => d.qty), chartType: "bar"},
					{name: __("Forecast (Monthly)"), values: months.map(() => flt(frm.doc.forecast)), chartType: "line"},
				],
			},
			axisOptions: {xIsSeries: 1},
			lineOptions: {hideDots: 1},
			tooltipOptions: {formatTooltipY: (value) => format_number(value, null, 2)},
		});
	},

	set_class_colors(frm) {
		// Loaded once: there are only a few classes
		if (erpnext.stock.item_reorder_plan.class_colors) {
			return;
		}

		frappe.db.get_list("Item Movement Class", {fields: ["name", "indicator_color"], limit: 0}).then((classes) => {
			erpnext.stock.item_reorder_plan.class_colors = {};
			for (let d of classes) {
				erpnext.stock.item_reorder_plan.class_colors[d.name] = d.indicator_color;
			}
			frm.refresh_field("movement_class");
		});
	},

	set_live_values(frm) {
		// Live values for the virtual fields: read only when the form is open
		frappe.call({
			method: "erpnext.stock.doctype.item_reorder_plan.item_reorder_plan.get_live_values_for_form",
			args: {name: frm.doc.name},
		}).then((r) => {
			for (let [fieldname, value] of Object.entries(r.message || {})) {
				frm.doc[fieldname] = value;
				frm.refresh_field(fieldname);
			}

			if (frm.doc.status) {
				let color = erpnext.stock.item_reorder_plan.status_colors[frm.doc.status] || "gray";
				frm.page.set_indicator(__(frm.doc.status), color);
			}
		});
	},

	render_monthly_demand(frm) {
		let wrapper = frm.get_field("monthly_demand_html").$wrapper;
		wrapper.empty();

		let months = frm.events.get_months(frm);
		if (!months.length) {
			return;
		}

		let headers = months.map((d) => `<th class="text-right">${frappe.utils.escape_html(d.label)}</th>`).join("");
		// No demand fades out, net returns stand out
		let get_cells = (fieldname, decimals) => months.map((d) => {
			let color = d[fieldname] < 0 ? "var(--red-600)" : (d[fieldname] ? "" : "var(--gray-500)");
			return `<td class="text-right" style="color: ${color}">${format_number(d[fieldname], null, decimals)}</td>`;
		}).join("");

		$(`<div class="table-responsive">
			<table class="table table-bordered table-sm">
				<thead><tr><th></th>${headers}</tr></thead>
				<tbody>
					<tr><th>${__("Qty")}</th>${get_cells("qty", 2)}</tr>
					<tr><th>${__("Picks")}</th>${get_cells("picks", 0)}</tr>
				</tbody>
			</table>
		</div>`).appendTo(wrapper);
	},

	get_months(frm) {
		// M-1 is the last closed month before the calculation: oldest month first
		if (!frm.doc.calculated_on) {
			return [];
		}

		let months = [];
		for (let i = 12; i >= 1; i--) {
			months.push({
				label: moment(frm.doc.calculated_on).subtract(i, "months").format("MMM YY"),
				qty: flt(frm.doc[`m${String(i).padStart(2, "0")}`]),
				picks: cint(frm.doc[`p${String(i).padStart(2, "0")}`]),
			});
		}
		return months;
	},
});
