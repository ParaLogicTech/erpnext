// Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.provide("erpnext.stock");

erpnext.stock.PickListController = class PickListController extends erpnext.stock.StockController {
	setup() {
		this.frm.custom_make_buttons = {
			"Delivery Note": "Delivery Note",
			"Stock Entry": "Stock Entry",
		};

		this.setup_queries();
	}

	onload() {
		this.parent_warehouse_stock_type = this.frm.doc.__onload?.parent_warehouse_stock_type;
	}

	refresh() {
		this.setup_buttons();
	}

	setup_queries() {
		this.setup_warehouse_query();
		erpnext.queries.setup_warehouse_qty_query(this.frm, "warehouse", "locations");

		this.frm.set_query("work_order", () => {
			return {
				query: "erpnext.stock.doctype.pick_list.pick_list.get_pending_work_orders",
				filters: {
					"company": this.frm.doc.company,
				},
			};
		});

		this.frm.set_query("material_request", () => {
			return {
				filters: {
					"material_request_type": this.frm.doc.purpose,
				},
			};
		});

		this.frm.set_query("item_code", "locations", () => {
			return erpnext.queries.item({"is_stock_item": 1});
		});

		this.frm.set_query("uom", "locations", (doc, cdt, cdn) => {
			let row = frappe.get_doc(cdt, cdn);
			return erpnext.queries.item_uom(row.item_code);
		});

		this.frm.set_query("batch_no", "locations", (doc, cdt, cdn) => {
			let row = frappe.get_doc(cdt, cdn);
			return {
				query: "erpnext.controllers.queries.get_batch_no",
				filters: {
					item_code: row.item_code,
					warehouse: row.warehouse,
				},
			};
		});
	}

	get_warehouse_filters(fieldname, filters) {
		if (fieldname == "parent_warehouse") {
			let is_group_filter = filters.find((f) => f[1] == "is_group");
			is_group_filter[3] = 1;
		}

		let stock_types = this.frm.doc.purpose == "Delivery" ? ["In Transit", "In Progress"] : ["In Transit"];
		// rejected stock is picked only under a Rejected Parent Warehouse
		if (fieldname == "warehouse" && this.parent_warehouse_stock_type != "Rejected") {
			stock_types.push("Rejected");
		}
		filters.push(["Warehouse", "stock_type", "not in", stock_types]);

		// a transfer can take stock from another branch
		if (this.frm.doc.purpose != "Delivery") {
			erpnext.queries.remove_branch_filter(filters);
		}
	}

	setup_buttons() {
		if (this.frm.doc.docstatus == 0 && this.frm.doc.purpose == "Delivery") {
			this.frm.add_custom_button(__("Sales Order"), () => this.get_items_from_sales_order(),
				__("Get Items From"));
		}

		if (this.frm.doc.docstatus == 1) {
			frappe.xcall("erpnext.stock.doctype.pick_list.pick_list.target_document_exists", {
				"pick_list_name": this.frm.doc.name,
				"purpose": this.frm.doc.purpose,
			}).then((target_document_exists) => {
				this.frm.set_df_property("locations", "allow_on_submit", target_document_exists ? 0 : 1);
				if (target_document_exists) return;

				if (!this.frm.doc.pick_manually) {
					this.frm.add_custom_button(__("Update Current Stock"), () => this.set_item_locations(true));
				}

				if (this.frm.doc.purpose == "Delivery") {
					this.frm.add_custom_button(__("Delivery Note"), () => this.make_delivery_note(), __("Create"));
				} else {
					this.frm.add_custom_button(__("Stock Entry"), () => this.make_stock_entry(), __("Create"));
				}
			});
		}
	}

	purpose() {
		this.frm.clear_table("locations");
		this.frm.refresh_field("locations");
		this.frm.clear_custom_buttons();
		this.setup_buttons();
	}

	work_order() {
		if (!this.frm.doc.work_order) return;

		let fields = [
			"qty", "max_qty", "producible_qty", "material_transferred_for_manufacturing", "produced_qty", "process_loss_qty",
			"skip_transfer",
		];
		frappe.model.with_doctype("Work Order", () => frappe.db.get_value("Work Order", this.frm.doc.work_order, fields).then((r) => {
			let [max, max_with_allowance] = erpnext.manufacturing.get_max_transferable_qty(r.message,
				"Material Transfer for Manufacture");

			frappe.prompt({
				fieldtype: "Float",
				label: __("Qty of Finished Goods Item"),
				fieldname: "qty",
				description: __("Max: {0}", [frappe.format(max, {"fieldtype": "Float"}, {"inline": 1})]),
				default: max,
			}, (data) => {
				if (flt(data.qty) > max_with_allowance) {
					frappe.msgprint(__("Quantity must not be more than {0}",
						[frappe.format(max_with_allowance, {"fieldtype": "Float"}, {"inline": 1})]));
					return;
				}

				this.frm.set_value("for_qty", data.qty);
				this.frm.clear_table("locations");
				erpnext.utils.map_current_doc({
					method: "erpnext.manufacturing.doctype.work_order.work_order.create_pick_list",
					target: this.frm,
					source_name: this.frm.doc.work_order,
				});
			}, __("Select Quantity"), __("Get Items"));
		}));
	}

	material_request() {
		erpnext.utils.map_current_doc({
			method: "erpnext.stock.doctype.material_request.material_request.create_pick_list",
			target: this.frm,
			source_name: this.frm.doc.material_request,
		});
	}

	parent_warehouse() {
		this.set_parent_warehouse_stock_type();

		if (this.frm.doc.docstatus == 0 && !this.frm.doc.pick_manually && (this.frm.doc.locations || []).length) {
			this.set_item_locations(false);
		}
	}

	set_parent_warehouse_stock_type() {
		let parent_warehouse = this.frm.doc.parent_warehouse;
		this.parent_warehouse_stock_type = null;
		if (parent_warehouse) {
			frappe.db.get_value("Warehouse", parent_warehouse, "stock_type", (r) => {
				// a reply for a Parent Warehouse changed since is ignored
				if (this.frm.doc.parent_warehouse == parent_warehouse) {
					this.parent_warehouse_stock_type = r && r.stock_type;
				}
			});
		}
	}

	get_item_locations() {
		this.set_item_locations(false);
	}

	item_code(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		if (!row.item_code) return;

		this.get_item_details(row.item_code).then((data) => {
			frappe.model.set_value(cdt, cdn, "uom", data.stock_uom);
			frappe.model.set_value(cdt, cdn, "stock_uom", data.stock_uom);
			frappe.model.set_value(cdt, cdn, "conversion_factor", 1);
		});
	}

	uom(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		if (!row.item_code || !row.uom) return;

		this.get_item_details(row.item_code, row.uom).then((data) => {
			frappe.model.set_value(cdt, cdn, "conversion_factor", data.conversion_factor);
		});
	}

	qty(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		frappe.model.set_value(cdt, cdn, "stock_qty", flt(row.qty * row.conversion_factor, 6));
	}

	picked_qty(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		frappe.model.set_value(cdt, cdn, "stock_picked_qty", flt(row.picked_qty * row.conversion_factor, 6));
	}

	conversion_factor(doc, cdt, cdn) {
		let row = frappe.get_doc(cdt, cdn);
		frappe.model.set_value(cdt, cdn, "stock_qty", flt(row.qty * row.conversion_factor, 6));
		frappe.model.set_value(cdt, cdn, "stock_picked_qty", flt(row.picked_qty * row.conversion_factor, 6));
	}

	get_item_details(item_code, uom) {
		return frappe.xcall("erpnext.stock.doctype.pick_list.pick_list.get_item_details", {
			item_code: item_code,
			uom: uom,
		});
	}

	set_item_locations(save) {
		if (!(this.frm.doc.locations || []).length) {
			frappe.msgprint(__("Add items in the Item Locations table"));
			return;
		}

		this.frm.call({
			method: "set_item_locations",
			doc: this.frm.doc,
			args: {save: save},
			freeze: true,
			freeze_message: __("Getting Item Locations..."),
		});
	}

	get_items_from_sales_order() {
		erpnext.utils.map_current_doc({
			method: "erpnext.selling.doctype.sales_order.sales_order.create_pick_list",
			source_doctype: "Sales Order",
			target: this.frm,
			date_field: "transaction_date",
			setters: [
				{
					fieldtype: "Link",
					label: __("Customer"),
					options: "Customer",
					fieldname: "customer",
					default: this.frm.doc.customer || undefined,
				},
				{
					fieldtype: "Link",
					label: __("Project"),
					options: "Project",
					fieldname: "project",
					default: this.frm.doc.project || undefined,
				},
				{
					fieldtype: "Link",
					label: __("Branch"),
					options: "Branch",
					fieldname: "branch",
					default: this.frm.doc.branch || undefined,
				},
				{
					fieldtype: "DateRange",
					label: __("Date Range"),
					fieldname: "transaction_date",
				},
			],
			columns: ["customer_name", "transaction_date", "project"],
			get_query_filters: {
				company: this.frm.doc.company,
				docstatus: 1,
				status: ["not in", ["Closed", "On Hold"]],
				delivery_status: "To Deliver",
				// packed qty is delivered through its Packing Slip
				packing_status: ["!=", "Packed"],
				skip_delivery_note: 0,
			},
		});
	}

	make_delivery_note() {
		frappe.model.open_mapped_doc({
			method: "erpnext.stock.doctype.pick_list.pick_list.create_delivery_note",
			frm: this.frm,
		});
	}

	make_stock_entry() {
		frappe.xcall("erpnext.stock.doctype.pick_list.pick_list.create_stock_entry", {
			"pick_list": this.frm.doc.name,
		}).then((stock_entry) => {
			frappe.model.sync(stock_entry);
			frappe.set_route("Form", "Stock Entry", stock_entry.name);
		});
	}
};

extend_cscript(cur_frm.cscript, new erpnext.stock.PickListController({frm: cur_frm})); // nosemgrep: frappe-cur-frm-usage
