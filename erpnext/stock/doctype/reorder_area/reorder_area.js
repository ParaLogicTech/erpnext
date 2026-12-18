// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Reorder Area", {
	setup(frm) {
		frm.set_query("planning_warehouse", () => {
			let filters = {company: frm.doc.company};
			if (frm.doc.branch) {
				filters.branch = ["in", [frm.doc.branch, ""]];
			}
			return {filters};
		});
		frm.set_query("receiving_warehouse", () => erpnext.queries.warehouse(frm.doc, (filters) => {
			filters.push(["Warehouse", "stock_type", "=", "Available"]);
		}));
		frm.set_query("warehouse", "excluded_warehouses", () => {
			return {filters: {company: frm.doc.company}};
		});

		frm.events.setup_progress(frm);
	},

	refresh(frm) {
		erpnext.hide_company(frm);
		frm.events.setup_buttons(frm);

		// Filters are on Item fields, so Item's meta must be loaded to show and edit them
		frappe.model.with_doctype("Item", () => {
			frm.events.render_item_filters(frm, "item_filters");
			frm.events.render_item_filters(frm, "reorder_item_filters");
		});
	},

	setup_buttons(frm) {
		if (frm.is_new()) {
			return;
		}

		frm.add_custom_button(__("Item Reorder Status"), () => {
			frappe.set_route("query-report", "Item Reorder Status", {reorder_area: frm.doc.name});
		}, __("View"));
		frm.add_custom_button(__("Item Reorder Summary"), () => {
			frappe.set_route("query-report", "Item Reorder Summary", {reorder_area: frm.doc.name});
		}, __("View"));

		if (frm.doc.disabled || !frm.has_perm("write")) {
			return;
		}

		frm.add_custom_button(__("Recalculate Plans"), () => {
			let area = frappe.utils.escape_html(frm.doc.name).bold();
			frappe.confirm(
				__("Recalculate the reorder plans of {0} from the last 12 closed months?", [area]),
				() => frappe.call({
					method: "erpnext.stock.doctype.reorder_area.reorder_area.recalculate",
					args: {area: frm.doc.name},
				}),
			);
		});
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

	render_item_filters(frm, fieldname) {
		let wrapper = frm.get_field(`${fieldname}_html`).$wrapper.empty();
		let df = frm.fields_dict[fieldname].df;
		let filters = JSON.parse(frm.doc[fieldname] || "[]");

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
				${frm.has_perm("write") ? __("All stock items. Click to set filters") : __("All stock items")}
			</td></tr>`).appendTo(table.find("tbody"));
		}

		table.on("click", () => {
			if (!frm.has_perm("write")) {
				return;
			}

			let dialog = new frappe.ui.Dialog({
				title: __(frm.fields_dict[fieldname].df.label),
				fields: [{fieldtype: "HTML", fieldname: "filter_area"}],
				primary_action_label: __("Set"),
				primary_action() {
					frm.set_value(fieldname, JSON.stringify(frm.item_filter_group.get_filters()));
					frm.events.render_item_filters(frm, fieldname);
					dialog.hide();
				},
			});

			frm.item_filter_group = new frappe.ui.FilterGroup({
				parent: dialog.get_field("filter_area").$wrapper,
				doctype: "Item",
				on_change: () => {},
			});
			frm.item_filter_group.add_filters_to_filter_group(filters);

			dialog.show();
		});
	},
});
