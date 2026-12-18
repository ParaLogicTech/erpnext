// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Reorder Policy", {
	setup(frm) {
		frm.events.setup_progress(frm);
	},

	refresh(frm) {
		frm.events.setup_buttons(frm);
		frm.events.render_calculation_help(frm);
	},

	setup_buttons(frm) {
		if (frm.is_new() || !frm.has_perm("write")) {
			return;
		}

		frm.add_custom_button(__("Recalculate Plans"), () => {
			let policy = frappe.utils.escape_html(frm.doc.name).bold();
			frappe.confirm(
				__("Recalculate the reorder plans of every enabled area using {0} from the last 12 closed months?",
					[policy]),
				() => frappe.call({
					method: "erpnext.stock.doctype.reorder_policy.reorder_policy.recalculate",
					args: {policy: frm.doc.name},
				}),
			);
		});
	},

	render_calculation_help(frm) {
		let esc = frappe.utils.escape_html;
		let weights = esc(frm.doc.forecast_weights || "0.3, 0.2, 0.2, 0.2, 0.1");
		let currency = esc(frm.doc.currency || __("the policy currency"));
		let lead_time = cint(frm.doc.default_lead_time_days);

		let html = `<div class="text-muted small" style="line-height: 1.7;">
			<p>${__("Plans are worked out per item and Reorder Area from the last 12 closed months, monthly and when you click Recalculate Plans. Stock and open orders are always read live.")}</p>
			<ol>
				<li><b>${__("Demand")}</b>: ${__("sales, deliveries, issues, consumption and packaging used on Packing Slips. Each request for an item on a day is one pick (a document, or a work order however many entries it has); a whole return is minus one. Transfers, items processed back into themselves and Stock Entry Types marked Not Demand don't count.")}</li>
				<li><b>${__("Class")}</b>: ${__("the class with the highest Min Picks the item reaches. Items first stocked within {0} months with under {1} months of demand are New; items with no demand and no stock are Inactive.", [cint(frm.doc.new_item_months), cint(frm.doc.new_item_min_demand_months)])}</li>
				<li><b>${__("Forecast (Monthly)")}</b>: ${__("drop the highest and lowest month, then a weighted average of the remaining months, most recent first, with weights {0}.", [`<code>${weights}</code>`])}</li>
				<li><b>${__("Wait")}</b>: <code>${__("Lead Time + Order Cycle")}</code>. ${__("Lead time is the Item's, else its default supplier's, else {0} days from this policy. Order Cycle is set on the Reorder Area.", [lead_time])}</li>
				<li><b>${__("Safety Stock")}</b>: <code>${__("Forecast × Safety Factor")}</code></li>
				<li><b>${__("Reorder Level")}</b>: <code>${__("round up (Forecast × Wait ÷ 30 + Safety Stock)")}</code>, ${__("at least Forecast × Minimum Cover ({0} months).", [flt(frm.doc.min_cover_months)])} ${__("Below 0.5 it becomes 0 (ordered only against customer orders) unless the class keeps a minimum.")}</li>
				<li><b>${__("Max Level")}</b>: <code>${__("Reorder Level + round (Forecast × Extra Cover Months)")}</code>. ${__("Extra cover months come from the Extra Cover table, by the item's valuation rate in {0}: cheap items are ordered for longer, expensive ones kept lean.", [currency])}</li>
				<li><b>${__("Suggested Qty")}</b>: <code>${__("Max Level − Projected Qty")}</code>, ${__("when projected stock is at or below the reorder level, or below 0 for items without levels.")} ${__("Projected Qty = In Stock + Ordered + Requested − Reserved.")}</li>
			</ol>
			<p>${__("Classes without Propose Orders get no levels. After changing this policy, click Recalculate Plans.")}</p>
		</div>`;

		frm.get_field("calculation_help").$wrapper.html(html);
	},

	setup_progress(frm) {
		// Background recalculation progress
		frappe.realtime.on("reorder_plan_progress", (data) => {
			if (data.doctype != frm.doctype || data.name != frm.doc.name) {
				return;
			}

			let title = __("Recalculating Plans");
			if (data.error) {
				frm.dashboard.hide_progress(title);
				frappe.msgprint({message: data.error, indicator: "red", title: __("Recalculate Plans")});
			} else if (data.done) {
				frm.dashboard.hide_progress(title);
				frappe.show_alert({message: __("Reorder plans recalculated"), indicator: "green"});
				frm.reload_doc();
			} else {
				frm.dashboard.show_progress(title, data.percent, data.description);
			}
		});
	},
});
