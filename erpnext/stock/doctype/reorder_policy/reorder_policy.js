// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.provide("erpnext.stock");

erpnext.stock.ReorderPolicyController = class ReorderPolicyController extends frappe.ui.form.Controller {
	setup() {
		this.setup_progress();
	}

	refresh() {
		this.setup_buttons();
		this.render_calculation_help();
	}

	setup_buttons() {
		if (this.frm.is_new() || !this.frm.has_perm("write")) {
			return;
		}

		this.frm.add_custom_button(__("Recalculate Plans"), () => {
			let policy = frappe.utils.escape_html(this.frm.doc.name).bold();
			frappe.confirm(
				__("Recalculate the reorder plans of every enabled area using {0} from the last 12 closed months?",
					[policy]),
				() => frappe.call({
					method: "erpnext.stock.doctype.reorder_policy.reorder_policy.recalculate",
					args: {policy: this.frm.doc.name},
				}),
			);
		});
	}

	render_calculation_help() {
		let doc = this.frm.doc;
		let weights = frappe.utils.escape_html(doc.forecast_weights || "0.3, 0.2, 0.2, 0.2, 0.1");
		let currency = frappe.utils.escape_html(doc.currency || __("the policy currency"));
		let lead_time = cint(doc.default_lead_time_days);

		let html = `<div class="text-muted small" style="line-height: 1.7;">
			<p>${__("Plans are worked out per item and Reorder Area from the last 12 closed months, monthly and when you click Recalculate Plans. Stock and open orders are always read live.")}</p>
			<ol>
				<li><b>${__("Demand")}</b>: ${__("sales, deliveries, issues, consumption and packaging used on Packing Slips. Each request for an item on a day is one pick (a document, or a work order however many entries it has); a whole return is minus one. Transfers, items processed back into themselves and Stock Entry Types marked Not Demand don't count.")}</li>
				<li><b>${__("Class")}</b>: ${__("the class with the highest Min Picks the item reaches. Items first stocked within {0} months with under {1} months of demand are New; items with no demand and no stock are Inactive.", [cint(doc.new_item_months), cint(doc.new_item_min_demand_months)])}</li>
				<li><b>${__("Forecast (Monthly)")}</b>: ${__("drop the highest and lowest month, then a weighted average of the remaining months, most recent first, with weights {0}.", [`<code>${weights}</code>`])}</li>
				<li><b>${__("Wait")}</b>: <code>${__("Lead Time + Order Cycle")}</code>. ${__("Lead time is the Item's, else its default supplier's, else {0} days from this policy. Order Cycle is set on the Reorder Area.", [lead_time])}</li>
				<li><b>${__("Safety Stock")}</b>: <code>${__("Forecast × Safety Factor")}</code></li>
				<li><b>${__("Reorder Level")}</b>: <code>${__("round up (Forecast × Wait ÷ 30 + Safety Stock)")}</code>, ${__("at least Forecast × the class's Min Cover.")} ${__("Below 0.5 it becomes 0 (ordered only against customer orders) unless the class keeps a minimum.")}</li>
				<li><b>${__("Max Level")}</b>: <code>${__("Reorder Level + round (Forecast × Extra Cover Months)")}</code>. ${__("Extra cover months come from the Extra Cover table, by the item's valuation rate in {0}: cheap items are ordered for longer, expensive ones kept lean.", [currency])} ${__("At least Forecast × the class's Max Cover.")}</li>
				<li><b>${__("Suggested Qty")}</b>: <code>${__("Max Level − Projected Qty")}</code>, ${__("when projected stock is at or below the reorder level, or below 0 for items without levels.")} ${__("Projected Qty = In Stock + Ordered + Requested − Reserved.")}</li>
			</ol>
			<p>${__("Classes without Propose Orders get no levels. After changing this policy, click Recalculate Plans.")}</p>
		</div>`;

		this.frm.get_field("calculation_help").$wrapper.html(html);
	}

	setup_progress() {
		frappe.realtime.on("reorder_plan_progress", (data) => {
			if (data.doctype != this.frm.doctype || data.name != this.frm.doc.name) {
				return;
			}

			let title = __("Recalculating Plans");
			if (data.error) {
				this.frm.dashboard.hide_progress(title);
				frappe.msgprint({message: data.error, indicator: "red", title: __("Recalculate Plans")});
			} else if (data.done) {
				this.frm.dashboard.hide_progress(title);
				frappe.show_alert({message: __("Reorder plans recalculated"), indicator: "green"});
				this.frm.reload_doc();
			} else {
				this.frm.dashboard.show_progress(title, data.percent, data.description);
			}
		});
	}
};

cur_frm.script_manager.make(erpnext.stock.ReorderPolicyController);
