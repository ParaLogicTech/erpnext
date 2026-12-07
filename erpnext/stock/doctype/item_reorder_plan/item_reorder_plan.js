// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Item Reorder Plan", {
	refresh(frm) {
		frm.events.setup_buttons(frm);
		frm.events.render_demand_chart(frm);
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

	render_demand_chart(frm) {
		let wrapper = frm.get_field("demand_chart").$wrapper;
		wrapper.empty();
		if (!frm.doc.calculated_on) {
			return;
		}

		// M-1 is the last closed month before the calculation: oldest month first
		let labels = [];
		let values = [];
		for (let i = 12; i >= 1; i--) {
			labels.push(moment(frm.doc.calculated_on).subtract(i, "months").format("MMM YY"));
			values.push(flt(frm.doc[`m${String(i).padStart(2, "0")}`]));
		}

		let chart_wrapper = $("<div>").appendTo(wrapper);
		new frappe.Chart(chart_wrapper[0], {
			// A bar chart, with the forecast drawn as a line: "axis-mixed" is a line chart, whose axis doesn't start at 0
			type: "bar",
			height: 220,
			colors: ["blue", "orange"],
			data: {
				labels: labels,
				datasets: [
					{name: __("Qty"), values: values, chartType: "bar"},
					{name: __("Forecast (Monthly)"), values: labels.map(() => flt(frm.doc.forecast)), chartType: "line"},
				],
			},
			axisOptions: {xIsSeries: 1},
			lineOptions: {hideDots: 1},
			tooltipOptions: {formatTooltipY: (value) => format_number(value, null, 2)},
		});
	},
});
