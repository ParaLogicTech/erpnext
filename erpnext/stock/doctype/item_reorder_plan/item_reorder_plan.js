// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.provide("erpnext.stock");

erpnext.stock.ItemReorderPlanController = class ItemReorderPlanController extends frappe.ui.form.Controller {
	setup() {
		this.setup_currency_fields();
		this.setup_formatters();
	}

	refresh() {
		erpnext.hide_company(this.frm);
		// Read-only, even for Administrator
		this.frm.disable_save();
		this.setup_buttons();
		this.setup_dashboard();
		this.render_monthly_demand();
		this.set_status_indicator();
	}

	setup_currency_fields() {
		// Display only
		for (let fieldname of ["stock_value", "excess_value"]) {
			frappe.meta.get_docfield(this.frm.doctype, fieldname).options = "Company:company:default_currency";
		}
	}

	setup_formatters() {
		let fieldnames = [
			"status", "movement_class", "lead_time_source", "picks_12m", "returned_picks_12m", "qty_12m", "valuation_rate",
			"actual_qty", "expired_qty", "projected_qty", "suggested_qty", "excess_qty", "excess_value", "stock_value",
		];
		for (let fieldname of fieldnames) {
			let df = frappe.meta.get_docfield(this.frm.doctype, fieldname);
			df.formatter = (value, df, options, doc) => {
				options = Object.assign({}, options);
				options.css = this.get_field_style(df.fieldname, doc || {});
				if (["status", "lead_time_source"].includes(df.fieldname) && value) {
					value = __(value);
				}
				return frappe.format(value, df, options, doc, true);
			};
		}
	}

	get_field_style(fieldname, doc) {
		let red_if_not_positive = (value) => (flt(value) <= 0 ? {color: "var(--red-600)"} : {});

		switch (fieldname) {
			case "status": {
				let color = erpnext.stock.reorder.status_colors[doc.status];
				return color ? {color: erpnext.stock.reorder.theme_color(color)} : {};
			}
			case "movement_class": {
				let color = (this.frm.doc.__onload?.class_colors || {})[doc.movement_class];
				return color ? {color: erpnext.stock.reorder.theme_color(color)} : {};
			}
			case "lead_time_source":
				return doc.lead_time_source == "Policy" ? {color: "var(--yellow-700)"} : {};
			case "returned_picks_12m":
				return flt(doc.returned_picks_12m) > 0 ? {color: "var(--red-600)"} : {};
			case "picks_12m":
			case "qty_12m":
			case "valuation_rate":
				return red_if_not_positive(doc[fieldname]);
			case "actual_qty": {
				let is_shortage = flt(doc.actual_qty) < 0 || (flt(doc.actual_qty) == 0 && flt(doc.reorder_level) > 0);
				return is_shortage ? {color: "var(--red-600)"} : {};
			}
			case "expired_qty":
				return flt(doc.expired_qty) > 0 ? {color: "var(--red-600)"} : {};
			case "projected_qty":
				return flt(doc.projected_qty) < 0 ? {color: "var(--red-600)"} : {};
			case "suggested_qty":
				return flt(doc.suggested_qty) ? {"font-weight": "bold"} : {};
			case "excess_qty":
			case "excess_value":
				return flt(doc[fieldname]) > 0 ? {color: "var(--orange-600)"} : {};
			case "stock_value":
				return flt(doc.stock_value) < 0 || (flt(doc.stock_value) == 0 && flt(doc.actual_qty) > 0)
					? {color: "var(--red-600)"} : {};
		}
		return {};
	}

	setup_buttons() {
		this.frm.add_custom_button(__("Item Reorder Status"), () => {
			frappe.route_options = {
				company: this.frm.doc.company,
				reorder_area: this.frm.doc.reorder_area,
				item_code: this.frm.doc.item_code,
			};
			frappe.set_route("query-report", "Item Reorder Status");
		}, __("View"));
	}

	setup_dashboard() {
		let months = this.get_months();
		if (!months.length) {
			return;
		}

		let section = this.frm.dashboard.add_section("", __("Monthly Demand"));
		let chart_wrapper = $("<div>").appendTo(section);
		new frappe.Chart(chart_wrapper[0], {
			// axis-mixed's axis doesn't start at 0
			type: "bar",
			height: 220,
			colors: ["blue", "orange"],
			data: {
				labels: months.map((d) => d.label),
				datasets: [
					{name: __("Qty"), values: months.map((d) => d.qty), chartType: "bar"},
					{name: __("Forecast (Monthly)"), values: months.map(() => flt(this.frm.doc.forecast)), chartType: "line"},
				],
			},
			axisOptions: {xIsSeries: 1},
			lineOptions: {hideDots: 1},
			tooltipOptions: {formatTooltipY: (value) => format_number(value, null, 2)},
		});
	}

	set_status_indicator() {
		if (this.frm.doc.status) {
			let color = erpnext.stock.reorder.status_colors[this.frm.doc.status] || "gray";
			this.frm.page.set_indicator(__(this.frm.doc.status), color);
		}
	}

	render_monthly_demand() {
		let wrapper = this.frm.get_field("monthly_demand_html").$wrapper;
		wrapper.empty();

		let months = this.get_months();
		if (!months.length) {
			return;
		}

		let headers = months.map((d) => `<th class="text-right">${frappe.utils.escape_html(d.label)}</th>`).join("");
		let get_color = (value) => {
			if (value < 0) {
				return "var(--red-600)";
			}
			return value ? "" : "var(--gray-500)";
		};

		let get_cells = (fieldname, decimals) => {
			let cells = months.map((d) => {
				let value = d[fieldname];
				return `<td class="text-right" style="color: ${get_color(value)}">${format_number(value, null, decimals)}</td>`;
			});
			return cells.join("");
		};

		$(`<div class="table-responsive">
			<table class="table table-bordered table-sm">
				<thead><tr><th></th>${headers}</tr></thead>
				<tbody>
					<tr><th>${__("Qty")}</th>${get_cells("qty", 2)}</tr>
					<tr><th>${__("Picks")}</th>${get_cells("picks", 0)}</tr>
				</tbody>
			</table>
		</div>`).appendTo(wrapper);
	}

	get_months() {
		let doc = this.frm.doc;
		if (!doc.calculated_on) {
			return [];
		}

		let months = [];
		for (let i = 12; i >= 1; i--) {
			months.push({
				label: moment(doc.calculated_on).subtract(i, "months").format("MMM YY"),
				qty: flt(doc[`m${String(i).padStart(2, "0")}`]),
				picks: cint(doc[`p${String(i).padStart(2, "0")}`]),
			});
		}
		return months;
	}
};

cur_frm.script_manager.make(erpnext.stock.ItemReorderPlanController);
