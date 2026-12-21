// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.provide("erpnext.stock");

erpnext.stock.ReorderAreaController = class ReorderAreaController extends frappe.ui.form.Controller {
	setup() {
		this.frm.set_query("planning_warehouse", () => {
			let filters = {company: this.frm.doc.company};
			if (this.frm.doc.branch) {
				filters.branch = ["in", [this.frm.doc.branch, ""]];
			}
			return {filters};
		});
		this.frm.set_query("receiving_warehouse", () => {
			return erpnext.queries.warehouse(this.frm.doc, (filters) => {
				filters.push(["Warehouse", "stock_type", "=", "Available"]);
			});
		});
		this.frm.set_query("warehouse", "excluded_warehouses", () => {
			return {filters: {company: this.frm.doc.company}};
		});

		this.setup_progress();
	}

	refresh() {
		erpnext.hide_company(this.frm);
		this.setup_buttons();

		frappe.model.with_doctype("Item", () => {
			this.render_item_filters("item_filters");
			this.render_item_filters("reorder_item_filters");
		});
	}

	setup_buttons() {
		if (this.frm.is_new()) {
			return;
		}

		this.frm.add_custom_button(__("Item Reorder Status"), () => {
			frappe.set_route("query-report", "Item Reorder Status", {reorder_area: this.frm.doc.name});
		}, __("View"));
		this.frm.add_custom_button(__("Item Reorder Summary"), () => {
			frappe.set_route("query-report", "Item Reorder Summary", {reorder_area: this.frm.doc.name});
		}, __("View"));

		if (this.frm.doc.disabled || !this.frm.has_perm("write")) {
			return;
		}

		this.frm.add_custom_button(__("Recalculate Plans"), () => {
			let area = frappe.utils.escape_html(this.frm.doc.name).bold();
			frappe.confirm(
				__("Recalculate the reorder plans of {0} from the last 12 closed months?", [area]),
				() => frappe.call({
					method: "erpnext.stock.doctype.reorder_area.reorder_area.recalculate",
					args: {area: this.frm.doc.name},
				}),
			);
		});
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

	render_item_filters(fieldname) {
		let wrapper = this.frm.get_field(`${fieldname}_html`).$wrapper.empty();
		let df = this.frm.fields_dict[fieldname].df;
		let filters = JSON.parse(this.frm.doc[fieldname] || "[]");

		$(`<label class="control-label">${__(df.label)}</label>`).appendTo(wrapper);
		let table = $(`<table class="table table-bordered" style="cursor: pointer; margin: 0;">
			<thead><tr>
				<th style="width: 33%">${__("Item Field")}</th>
				<th style="width: 33%">${__("Condition")}</th>
				<th>${__("Value")}</th>
			</tr></thead>
			<tbody></tbody>
		</table>`).appendTo(wrapper);
		$(`<p class="help-box small text-muted">${__(df.description)}</p>`).appendTo(wrapper);

		for (let filter of filters) {
			let item_df = frappe.meta.get_docfield("Item", filter[1]);
			let value = Array.isArray(filter[3]) ? filter[3].join(", ") : filter[3];
			$(`<tr>
				<td>${frappe.utils.escape_html(item_df ? __(item_df.label) : filter[1])}</td>
				<td>${frappe.utils.escape_html(filter[2] || "")}</td>
				<td>${frappe.utils.escape_html(value ?? "")}</td>
			</tr>`).appendTo(table.find("tbody"));
		}

		if (!filters.length) {
			$(`<tr><td colspan="3" class="text-muted text-center">
				${this.frm.has_perm("write") ? __("All stock items. Click to set filters") : __("All stock items")}
			</td></tr>`).appendTo(table.find("tbody"));
		}

		table.on("click", () => {
			if (!this.frm.has_perm("write")) {
				return;
			}

			let dialog = new frappe.ui.Dialog({
				title: __(df.label),
				fields: [{fieldtype: "HTML", fieldname: "filter_area"}],
				primary_action_label: __("Set"),
				primary_action: () => {
					this.frm.set_value(fieldname, JSON.stringify(this.item_filter_group.get_filters()));
					this.render_item_filters(fieldname);
					dialog.hide();
				},
			});

			this.item_filter_group = new frappe.ui.FilterGroup({
				parent: dialog.get_field("filter_area").$wrapper,
				doctype: "Item",
				on_change: () => {},
			});
			this.item_filter_group.add_filters_to_filter_group(filters);

			dialog.show();
		});
	}
};

cur_frm.script_manager.make(erpnext.stock.ReorderAreaController);
