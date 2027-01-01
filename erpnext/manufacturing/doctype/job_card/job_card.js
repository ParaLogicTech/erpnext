// Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.provide("erpnext.manufacturing");

erpnext.manufacturing.JobCard = class JobCard extends frappe.ui.form.Controller {
	setup() {
		this.setup_queries();
	}

	refresh() {
		erpnext.hide_company(this.frm);
		clearInterval(this.timer_interval);
		this.setup_buttons();
	}

	setup_queries() {
		this.frm.set_query("work_order", () => {
			return {
				filters: {docstatus: 1},
			};
		});

		this.frm.set_query("operation", () => {
			return {
				query: "erpnext.manufacturing.doctype.job_card.job_card.get_operations",
				filters: {
					"work_order": this.frm.doc.work_order,
				},
			};
		});

		this.frm.set_query("workstation", () => {
			return erpnext.queries.workstation(this.frm.doc.operation);
		});
	}

	setup_buttons() {
		if (!this.frm.doc.__islocal && this.frm.doc.items && this.frm.doc.items.length) {
			if (
				this.frm.doc.material_transfer_required
				&& flt(this.frm.doc.transferred_qty) < flt(this.frm.doc.for_quantity)
			) {
				this.frm.add_custom_button(__("Material Request"), () => {
					this.make_material_request();
				});

				this.frm.add_custom_button(__("Material Transfer"), () => {
					this.make_material_transfer();
				}).addClass("btn-primary");
			}
		}

		this.toggle_operation_number();

		if (
			!this.frm.is_new()
			&& this.frm.doc.docstatus == 0
			&& this.frm.doc.track_time
			&& this.frm.has_perm("write")
		) {
			if (this.frm.doc.work_order) {
				frappe.db.get_value("Work Order", this.frm.doc.work_order, ["skip_transfer", "status"], (result) => {
					if (result.skip_transfer === 1 || result.status == "In Process" || this.frm.doc.transferred_qty > 0 || !this.frm.doc.items.length) {
						this.prepare_timer_buttons();
					}
				});
			} else {
				this.prepare_timer_buttons();
			}
		}
	}

	work_order() {
		return frappe.run_serially([
			() => this.get_work_order_details(),
			() => this.frm.set_value("operation", null),
			() => this.frm.set_value("workstation", null),
		]);
	}

	get_work_order_details() {
		return this.frm.call({
			method: "erpnext.manufacturing.doctype.job_card.job_card.get_work_order_details",
			child: this.frm.doc,
			args: {
				"work_order": this.frm.doc.work_order,
				"operation": this.frm.doc.operation,
			},
			callback: () => {
				this.frm.refresh_fields();
			},
		});
	}

	operation() {
		return frappe.run_serially([
			() => this.get_operation_id(),
			() => this.get_required_items(),
		]);
	}

	get_operation_id() {
		if (this.frm.doc.work_order && this.frm.doc.operation) {
			return frappe.call({
				method: "erpnext.manufacturing.doctype.job_card.job_card.get_operation_details",
				args: {
					"work_order": this.frm.doc.work_order,
					"operation": this.frm.doc.operation,
				},
				callback: (r) => {
					if (r.message) {
						if (r.message.length == 1) {
							this.frm.set_value("operation_id", r.message[0].name);
						} else {
							this.frm.set_value("operation_id", null);

							let options = [];

							r.message.forEach((row) => {
								options.push({"label": row.idx, "value": row.name});
							});

							let description = __("Operation {0} added multiple times in the work order {1}",
								[this.frm.doc.operation, this.frm.doc.work_order]);

							this.frm.set_df_property("operation_row_number", "options", options);
							this.frm.set_df_property("operation_row_number", "description", description);
						}

						this.toggle_operation_number();
					}
				},
			});
		} else {
			this.frm.set_value("operation_id", null);
			this.toggle_operation_number();
		}
	}

	operation_row_number() {
		if (this.frm.doc.operation_row_number) {
			this.frm.set_value("operation_id", this.frm.doc.operation_row_number);
		}
	}

	toggle_operation_number() {
		this.frm.toggle_display("operation_row_number", !this.frm.doc.operation_id && this.frm.doc.operation);
		this.frm.toggle_reqd("operation_row_number", !this.frm.doc.operation_id && this.frm.doc.operation);
	}

	for_quantity() {
		return this.get_required_items();
	}

	get_required_items() {
		if (flt(this.frm.doc.for_quantity) > 0 && this.frm.doc.operation) {
			return this.frm.call({
				method: "set_required_items",
				doc: this.frm.doc,
				callback: () => {
					this.frm.refresh_field("items");
				},
			});
		} else {
			this.frm.clear_table("items");
			this.frm.refresh_field("items");
		}
	}

	prepare_timer_buttons() {
		this.show_timer();

		let can_finish = this.frm.has_perm("submit");

		let is_running = this.frm.doc.time_logs.some(d => !d.to_time);

		if (!this.frm.doc.time_logs.length) {
			this.frm.add_custom_button(__("Start"), () => {
				this.call_timer_method("start_job_card");
			});
			this.frm.change_custom_button_type(__("Start"), null, "primary");
		} else if (!is_running) {
			this.frm.add_custom_button(__("Resume"), () => {
				this.call_timer_method("resume_job_card");
			});
			this.frm.change_custom_button_type(__("Resume"), null, "primary");

			if (can_finish) {
				this.frm.add_custom_button(__("Finish"), () => {
					this.prompt_finish();
				});
			}
		} else {
			this.frm.add_custom_button(__("Pause"), () => {
				this.prompt_pause();
			});

			if (can_finish) {
				this.frm.add_custom_button(__("Finish"), () => {
					this.prompt_finish();
				});
				this.frm.change_custom_button_type(__("Finish"), null, "primary");
			}
		}
	}

	prompt_pause() {
		frappe.prompt(
			{fieldtype: "Float", label: __("Completed Qty"), fieldname: "completed_qty", default: 0},
			(data) => {
				this.call_timer_method("pause_job_card", {completed_qty: flt(data.completed_qty)});
			},
			__("Pause"),
			__("Pause"),
		);
	}

	prompt_finish() {
		// A paused Job Card already asked for the qty made, so nothing more is assumed
		let is_running = this.frm.doc.time_logs.some(d => !d.to_time);
		let pending_qty = is_running
			? flt(this.frm.doc.for_quantity) - flt(this.frm.doc.total_completed_qty) - flt(this.frm.doc.process_loss_qty)
			: 0;

		frappe.prompt([
			{
				fieldtype: "Float", label: __("Completed Qty"), fieldname: "completed_qty",
				default: Math.max(pending_qty, 0),
			},
			{
				fieldtype: "Float", label: __("Process Loss Qty"), fieldname: "process_loss_qty",
				default: flt(this.frm.doc.process_loss_qty),
			},
		], (data) => {
			this.call_timer_method("finish_job_card", {
				completed_qty: flt(data.completed_qty),
				process_loss_qty: flt(data.process_loss_qty),
			});
		}, __("Finish"), __("Finish"));
	}

	call_timer_method(method, args) {
		// The server saves the document it is sent, so unsaved edits are saved first, not along the way
		return frappe.run_serially([
			() => this.frm.is_dirty() && this.frm.save(),
			() => this.frm.call({method: method, doc: this.frm.doc, args: args, freeze: true}),
			() => this.frm.reload_doc(),
		]);
	}

	show_timer() {
		let $timer = this.frm.page.add_inner_message("00:00:00");
		$timer.css({"font-weight": "bold", "font-size": "var(--text-lg)"});

		let logged_seconds = 0;
		let open_log = null;
		for (let d of this.frm.doc.time_logs) {
			if (d.to_time) {
				logged_seconds += moment(d.to_time).diff(moment(d.from_time), "seconds");
			} else {
				open_log = d;
			}
		}

		const update_timer = () => {
			let seconds = logged_seconds;
			if (open_log) {
				// The browser's clock can be a little behind the server's
				seconds += Math.max(moment(frappe.datetime.now_datetime()).diff(moment(open_log.from_time), "seconds"), 0);
			}

			let hours = String(Math.floor(seconds / 3600)).padStart(2, "0");
			let minutes = String(Math.floor((seconds % 3600) / 60)).padStart(2, "0");
			$timer.text(`${hours}:${minutes}:${String(seconds % 60).padStart(2, "0")}`);
		};

		update_timer();
		if (open_log) {
			this.timer_interval = setInterval(update_timer, 1000);
		}
	}

	completed_qty() {
		this.set_total_completed_qty();
	}

	set_total_completed_qty() {
		this.frm.doc.total_completed_qty = 0;
		this.frm.doc.time_logs.forEach(d => {
			if (d.completed_qty) {
				this.frm.doc.total_completed_qty += d.completed_qty;
			}
		});

		this.frm.refresh_field("total_completed_qty");
	}

	make_material_request() {
		frappe.model.open_mapped_doc({
			method: "erpnext.manufacturing.doctype.job_card.job_card.make_material_request",
			frm: this.frm,
			run_link_triggers: true,
		});
	}

	make_material_transfer() {
		frappe.model.open_mapped_doc({
			method: "erpnext.manufacturing.doctype.job_card.job_card.make_material_transfer",
			frm: this.frm,
			run_link_triggers: true,
		});
	}
};

extend_cscript(cur_frm.cscript, new erpnext.manufacturing.JobCard({frm: cur_frm}));
