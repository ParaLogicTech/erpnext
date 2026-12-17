# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
import frappe.defaults
from frappe.model.document import Document
from frappe.utils import flt, nowdate

bin_qty_fields = [
	"actual_qty",
	"projected_qty",
	"reserved_qty",
	"packed_qty",
	"packed_qty_for_customers",
	"reserved_qty_for_production",
	"reserved_qty_for_sub_contract",
	"planned_qty",
]


class Bin(Document):
	def before_save(self):
		if self.get("__islocal") or not self.stock_uom:
			self.stock_uom = frappe.get_cached_value("Item", self.item_code, "stock_uom")
		self.company = frappe.get_cached_value("Warehouse", self.warehouse, "company")
		self.set_projected_qty()

	def on_change(self):
		clear_bin_qty_cache(self.item_code, self.warehouse)

	def clear_cache(self):
		super().clear_cache()
		clear_bin_qty_cache(self.item_code, self.warehouse)

	def update_stock(self, args, allow_negative_stock=False, via_landed_cost_voucher=False):
		if args.get("actual_qty") or args.get("voucher_type") == "Stock Reconciliation":
			from erpnext.stock.stock_ledger import update_entries_after

			if not args.get("posting_date"):
				args["posting_date"] = nowdate()

			# update valuation and qty after transaction for post dated entry
			if args.get("is_cancelled") == "Yes" and via_landed_cost_voucher:
				return
			update_entries_after({
				"item_code": self.item_code,
				"warehouse": self.warehouse,
				"batch_no": args.get("batch_no"),
				"posting_date": args.get("posting_date"),
				"posting_time": args.get("posting_time"),
				"creation": args.get("creation"),
				"sle_id": args.get("sle_id"),
				"voucher_no": args.get("voucher_no"),
			}, allow_negative_stock=allow_negative_stock, via_landed_cost_voucher=via_landed_cost_voucher)

	def set_projected_qty(self):
		self.projected_qty = (flt(self.actual_qty) + flt(self.ordered_qty)
			+ flt(self.indented_qty) + flt(self.planned_qty) + flt(self.in_transit_qty) - flt(self.reserved_qty)
			- flt(self.packed_qty_for_customers)
			- flt(self.reserved_qty_for_production) - flt(self.reserved_qty_for_sub_contract))

	def get_first_sle(self):
		sle = frappe.db.sql("""
			select * from `tabStock Ledger Entry`
			where item_code = %s
			and warehouse = %s
			order by timestamp(posting_date, posting_time) asc, creation asc
			limit 1
		""", (self.item_code, self.warehouse), as_dict=1)
		return (sle and sle[0]) or None

	def update_reserved_qty_for_production(self):
		"""Update the qty open Work Orders reserve in this warehouse: materials still to be transferred or consumed,
		and finished goods produced in the WIP warehouse that are still to be packed"""
		self.reserved_qty_for_production = get_reserved_qty_for_production(self.item_code, self.warehouse)

		self.set_projected_qty()

		self.db_set("reserved_qty_for_production", flt(self.reserved_qty_for_production))
		self.db_set("projected_qty", self.projected_qty)

	def update_reserved_qty_for_sub_contracting(self):
		# reserved qty
		reserved_qty_for_sub_contract = frappe.db.sql("""
			select ifnull(sum(itemsup.required_qty), 0)
			from `tabPurchase Order` po, `tabPurchase Order Item Supplied` itemsup
			where
				itemsup.rm_item_code = %s
				and itemsup.parent = po.name
				and po.docstatus = 1
				and po.is_subcontracted = 1
				and po.status != 'Closed'
				and po.receipt_status = 'To Receive'
				and itemsup.reserve_warehouse = %s""", (self.item_code, self.warehouse))[0][0]

		# Get Transferred Entries
		materials_transferred = frappe.db.sql("""
			select
				ifnull(sum(sed.stock_qty), 0)
			from
				`tabStock Entry` se, `tabStock Entry Detail` sed, `tabPurchase Order` po
			where
				se.docstatus=1
				and se.purpose='Send to Subcontractor'
				and ifnull(se.purchase_order, '') != ''
				and (sed.item_code = %(item)s or sed.original_item = %(item)s)
				and se.name = sed.parent
				and se.purchase_order = po.name
				and po.docstatus = 1
				and po.is_subcontracted = 1
				and po.status != 'Closed'
				and po.receipt_status = 'To Receive'
		""", {"item": self.item_code})[0][0]

		if reserved_qty_for_sub_contract > materials_transferred:
			reserved_qty_for_sub_contract = reserved_qty_for_sub_contract - materials_transferred
		else:
			reserved_qty_for_sub_contract = 0

		self.db_set("reserved_qty_for_sub_contract", reserved_qty_for_sub_contract)
		self.set_projected_qty()
		self.db_set("projected_qty", self.projected_qty)


def get_reserved_qty_for_production(item_code, warehouse, work_orders=None):
	args = {"item_code": item_code, "warehouse": warehouse, "work_orders": work_orders}
	work_order_condition = " and wo.name in %(work_orders)s" if work_orders else ""

	return (
		get_materials_reserved_at_source_warehouse(args, work_order_condition)
		+ get_materials_reserved_at_wip_warehouse(args, work_order_condition)
		+ get_finished_goods_reserved_at_wip_warehouse(args, work_order_condition)
	)


def get_materials_reserved_at_source_warehouse(args, work_order_condition):
	# Materials still to be transferred to the WIP warehouse, or to be consumed when transfer is skipped.
	# Materials consumed from the WIP warehouse are reserved there instead.
	return flt(frappe.db.sql("""
		select sum(greatest(if(wo.skip_transfer = 1 or item.skip_transfer_for_manufacture = 1,
			item.required_qty - item.consumed_qty,
			item.required_qty - item.transferred_qty
		), 0) * item.conversion_factor)
		from `tabWork Order` wo
		inner join `tabWork Order Item` item on item.parent = wo.name
		where item.item_code = %(item_code)s
			and item.source_warehouse = %(warehouse)s
			and (wo.from_wip_warehouse = 0 or item.skip_transfer_for_manufacture = 1)
			and wo.docstatus = 1
			and wo.status not in ('Stopped', 'Completed')
			and wo.production_status != 'Produced'
			{0}
	""".format(work_order_condition), args)[0][0])


def get_materials_reserved_at_wip_warehouse(args, work_order_condition):
	# Materials transferred to the WIP warehouse and not consumed yet. What was transferred over the required qty
	# is not needed, so it stays available. Without transfer, materials consumed from the WIP warehouse.
	return flt(frappe.db.sql("""
		select sum(greatest(if(wo.skip_transfer = 1,
			item.required_qty - item.consumed_qty,
			least(item.transferred_qty, item.required_qty) - item.consumed_qty
		), 0) * item.conversion_factor)
		from `tabWork Order` wo
		inner join `tabWork Order Item` item on item.parent = wo.name
		where item.item_code = %(item_code)s
			and wo.wip_warehouse = %(warehouse)s
			and (wo.skip_transfer = 0 or wo.from_wip_warehouse = 1)
			and item.skip_transfer_for_manufacture = 0
			and wo.docstatus = 1
			and wo.status not in ('Stopped', 'Completed')
			and wo.production_status != 'Produced'
			{0}
	""".format(work_order_condition), args)[0][0])


def get_finished_goods_reserved_at_wip_warehouse(args, work_order_condition):
	# Finished goods produced in the WIP warehouse wait there until they are packed into the FG warehouse
	return flt(frappe.db.sql("""
		select sum(greatest(wo.produced_qty - wo.packed_qty - wo.rejected_qty - wo.reconciled_qty, 0))
		from `tabWork Order` wo
		where wo.production_item = %(item_code)s
			and wo.wip_warehouse = %(warehouse)s
			and wo.produce_fg_in_wip_warehouse = 1
			and wo.docstatus = 1
			and wo.status not in ('Stopped', 'Completed')
			{0}
	""".format(work_order_condition), args)[0][0])


def get_cached_bin_qty(item_code, warehouse):
	"""Cleared when the Bin changes"""
	def generator():
		return frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, bin_qty_fields,
			as_dict=True)

	bin_qty = frappe.local_cache("bin_qty", (item_code, warehouse), generator)
	return frappe._dict(bin_qty) if bin_qty else None


def clear_bin_qty_cache(item_code, warehouse):
	frappe.local.cache.get("bin_qty", {}).pop((item_code, warehouse), None)


def on_doctype_update():
	frappe.db.add_unique("Bin", ["item_code", "warehouse"], constraint_name="unique_item_warehouse")
