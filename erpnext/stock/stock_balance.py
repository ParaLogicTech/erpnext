# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.utils import cstr, flt, getdate, nowdate, nowtime

from erpnext.controllers.stock_controller import update_gl_entries_after
from erpnext.stock.stock_ledger import update_entries_after
from erpnext.stock.utils import get_bin, update_bin

# Still to produce, plus finished goods in the WIP warehouse still to be packed
work_order_planned_qty = """
	if(production_status = 'Produced', 0, greatest(producible_qty - produced_qty - process_loss_qty, 0))
	+ if(produce_fg_in_wip_warehouse = 1, greatest(produced_qty - packed_qty - rejected_qty - reconciled_qty, 0), 0)
"""


def repost(only_actual=False, allow_negative_stock=False, allow_zero_rate=False, only_bin=False, posting_date=None, posting_time=None):
	"""
	Repost everything!
	"""
	frappe.db.auto_commit_on_many_writes = 1

	if allow_negative_stock:
		existing_allow_negative_stock = frappe.db.get_single_value("Stock Settings", "allow_negative_stock")
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)

	item_warehouses = frappe.db.sql("""
		select distinct item_code, warehouse
		from
			(select item_code, warehouse from tabBin
			union
			select item_code, warehouse from `tabStock Ledger Entry`) a
	""")

	count = len(item_warehouses)
	for i, d in enumerate(item_warehouses):
		print("{0}/{1}: Reposting SLE for {2}".format(i + 1, count, d))
		try:
			repost_stock(d[0], d[1], allow_zero_rate, only_actual, only_bin, allow_negative_stock,
				posting_date=posting_date, posting_time=posting_time)
			frappe.db.commit()
		except Exception:
			print("ERROR on {0}".format(d))
			frappe.db.rollback()

	if allow_negative_stock:
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", existing_allow_negative_stock)
	frappe.db.auto_commit_on_many_writes = 0


def repost_stock(item_code, warehouse, allow_zero_rate=False,
	only_actual=False, only_bin=False, allow_negative_stock=False, posting_date=None, posting_time=None):

	if not only_bin:
		repost_actual_qty(item_code, warehouse, allow_zero_rate, allow_negative_stock,
			posting_date=posting_date, posting_time=posting_time)

	if item_code and warehouse and not only_actual:
		qty_dict = {
			"reserved_qty": get_reserved_qty(item_code, warehouse),
			"indented_qty": get_indented_qty(item_code, warehouse),
			"ordered_qty": get_ordered_qty(item_code, warehouse),
			"planned_qty": get_planned_qty(item_code, warehouse),
			"in_transit_qty": get_in_transit_qty(item_code, warehouse),
			"packed_qty_for_customers": get_packed_qty_for_customers(item_code, warehouse),
			"expired_qty": get_expired_qty(item_code, warehouse),
		}
		if only_bin:
			last_sle = get_last_sle(item_code, warehouse)
			qty_dict.update({
				"actual_qty": flt(last_sle.qty_after_transaction),
				"packed_qty": flt(last_sle.total_packed_qty_after_transaction),
				"valuation_rate": flt(last_sle.valuation_rate),
				"stock_value": flt(last_sle.stock_value),
			})

		update_bin_qty(item_code, warehouse, qty_dict)

		bin = get_bin(item_code, warehouse)
		bin.update_reserved_qty_for_production()
		bin.update_reserved_qty_for_sub_contracting()


def repost_actual_qty(item_code, warehouse, allow_zero_rate=False, allow_negative_stock=False, posting_date=None, posting_time=None):
	update_entries_after({"item_code": item_code, "warehouse": warehouse, "posting_date": posting_date, "posting_time": posting_time},
		allow_zero_rate=allow_zero_rate, allow_negative_stock=allow_negative_stock)


def get_last_sle(item_code, warehouse):
	"""Latest entry, future-dated ones included, as Bin quantities include them"""
	last_sle = frappe.db.get_value(
		"Stock Ledger Entry",
		{"item_code": item_code, "warehouse": warehouse, "is_cancelled": "No"},
		["qty_after_transaction", "total_packed_qty_after_transaction", "valuation_rate", "stock_value"],
		order_by="posting_date desc, posting_time desc, creation desc",
		as_dict=True,
	)

	return last_sle or frappe._dict()


def get_reserved_qty(item_code, warehouse, sales_orders=None):
	# Only orders still To Deliver: Closed ones and ones delivered within the under-delivery allowance aren't.
	args = {"item_code": item_code, "warehouse": warehouse, "sales_orders": sales_orders}
	sales_order_condition = "and so.name in %(sales_orders)s" if sales_orders else ""

	reserved_qty = frappe.db.sql("""
		select sum((i.qty - i.delivered_qty) * i.conversion_factor)
		from `tabSales Order Item` i
		inner join `tabSales Order` so on so.name = i.parent
		where i.item_code = %(item_code)s and i.warehouse = %(warehouse)s
			and i.skip_delivery_note = 0 and i.qty >= i.delivered_qty
			and so.docstatus = 1 and so.delivery_status = 'To Deliver' and so.skip_delivery_note = 0
			{sales_order_condition}
	""".format(sales_order_condition=sales_order_condition), args)

	bundled_reserved_qty = frappe.db.sql("""
		select sum(b.qty * (i.qty - i.delivered_qty) / i.qty)
		from `tabBundled Item` b
		inner join `tabSales Order Item` i on i.name = b.parent_detail_docname
		inner join `tabSales Order` so on so.name = b.parent
		where b.item_code = %(item_code)s and b.warehouse = %(warehouse)s
			and b.parenttype = 'Sales Order' and b.item_code != b.parent_item
			and i.skip_delivery_note = 0 and i.qty >= i.delivered_qty
			and so.docstatus = 1 and so.delivery_status = 'To Deliver'
			{sales_order_condition}
	""".format(sales_order_condition=sales_order_condition), args)

	reserved_qty = flt(reserved_qty[0][0]) if reserved_qty else 0
	bundled_reserved_qty = flt(bundled_reserved_qty[0][0]) if bundled_reserved_qty else 0

	return reserved_qty + bundled_reserved_qty


def get_indented_qty(item_code, warehouse):
	no_partial_indent = frappe.get_cached_value("Stock Settings", None, "no_partial_indent")

	if no_partial_indent:
		qty_condition = "mr.per_ordered = 0 and mr.per_received = 0"
	else:
		qty_condition = "mr_item.ordered_qty < mr_item.stock_qty and mr_item.received_qty < mr_item.stock_qty"

	# Ordered Qty is always maintained in stock UOM
	inward_qty = frappe.db.sql("""
		select sum(mr_item.stock_qty - mr_item.ordered_qty)
		from `tabMaterial Request Item` mr_item, `tabMaterial Request` mr
		where mr_item.item_code = %s and mr_item.warehouse = %s
			and mr.material_request_type in ('Purchase', 'Manufacture', 'Customer Provided', 'Material Transfer')
			and mr.status != 'Stopped' and mr.docstatus = 1
			and mr_item.parent = mr.name
			and ({0})
	""".format(qty_condition), (item_code, warehouse))
	inward_qty = flt(inward_qty[0][0]) if inward_qty else 0

	# a transfer request goes out of its source warehouse until it is sent
	outward_qty = frappe.db.sql("""
		select sum(mr_item.stock_qty - mr_item.ordered_qty)
		from `tabMaterial Request Item` mr_item, `tabMaterial Request` mr
		where mr_item.item_code = %(item_code)s
			and (
				(mr.material_request_type = 'Material Issue' and mr_item.warehouse = %(warehouse)s)
				or (mr.material_request_type = 'Material Transfer' and mr.from_warehouse = %(warehouse)s)
			)
			and mr.status!='Stopped' and mr.docstatus = 1
			and mr_item.parent=mr.name
			and ({0})
	""".format(qty_condition), {"item_code": item_code, "warehouse": warehouse})
	outward_qty = flt(outward_qty[0][0]) if outward_qty else 0

	requested_qty = inward_qty - outward_qty

	return requested_qty


def get_in_transit_qty(item_code, warehouse):
	"""Qty sent with Send to Warehouse and not received yet: incoming at the entry's target warehouse,
	outgoing at the transit warehouse that holds it"""
	# transfer_status is indexed, so the query reads only the sends still in transit, not the item's whole history
	in_transit_qty = frappe.db.sql("""
		select sum((sed.qty - sed.transferred_qty) * sed.conversion_factor
			* (if(se.to_warehouse = %(warehouse)s, 1, 0) - if(sed.t_warehouse = %(warehouse)s, 1, 0)))
		from `tabStock Entry Detail` sed
		inner join `tabStock Entry` se on se.name = sed.parent
		where sed.item_code = %(item_code)s
			and (se.to_warehouse = %(warehouse)s or sed.t_warehouse = %(warehouse)s)
			and se.purpose = 'Send to Warehouse' and se.docstatus = 1 and se.transfer_status = 'In Transit'
			and ifnull(se.to_warehouse, '') != ''
			and sed.qty > sed.transferred_qty
	""", {"item_code": item_code, "warehouse": warehouse})

	return flt(in_transit_qty[0][0]) if in_transit_qty else 0


def update_bin_in_transit_qty(item_warehouses):
	"""Recalculates the qty in transit in the Bins of the given (item_code, warehouse) pairs"""
	for item_code, warehouse in item_warehouses:
		update_bin_qty(item_code, warehouse, {"in_transit_qty": get_in_transit_qty(item_code, warehouse)})


def get_packed_qty_for_customers(item_code, warehouse):
	"""Packages for external customers with no open order. Open orders' rows count in reserved qty instead."""
	packed_qty = frappe.db.sql("""
		select sum(i.stock_qty)
		from `tabPacking Slip Item` i
		inner join `tabPacking Slip` p on p.name = i.parent
		inner join `tabCustomer` c on c.name = p.customer
		left join `tabSales Order` so on so.name = i.sales_order
		where i.item_code = %(item_code)s and p.warehouse = %(warehouse)s
			and p.docstatus = 1 and p.status in ('In Stock', 'Rejected')
			and c.is_internal_customer = 0
			and (so.name is null or so.docstatus != 1 or so.delivery_status != 'To Deliver')
	""", {"item_code": item_code, "warehouse": warehouse})

	return flt(packed_qty[0][0]) if packed_qty else 0


def update_bin_packed_qty_for_customers(item_warehouses):
	for item_code, warehouse in item_warehouses:
		update_bin_qty(item_code, warehouse, {
			"packed_qty_for_customers": get_packed_qty_for_customers(item_code, warehouse),
		})


def update_expired_qty_in_bins():
	"""Stock expires by the calendar, without a transaction"""
	for item_code, warehouse in get_item_warehouses_with_expired_qty():
		try:
			update_bin_expired_qty([(item_code, warehouse)])
			if not frappe.flags.in_test:
				# Releases the Bin
				frappe.db.commit()  # nosemgrep
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=_("Expired Qty not updated for {0} in {1}").format(item_code, warehouse))


def get_item_warehouses_with_expired_qty():
	"""Also those with a stored qty that is no longer expired"""
	return frappe.db.sql("""
		select sle.item_code, sle.warehouse
		from `tabBatch` b
		inner join `tabStock Ledger Entry` sle on sle.batch_no = b.name
		where b.expiry_date < %s and sle.is_cancelled = 'No'
		group by sle.item_code, sle.warehouse, sle.batch_no
		having sum(sle.actual_qty) > 0
		union
		select item_code, warehouse
		from `tabBin`
		where expired_qty != 0
	""", getdate())


def update_bin_expired_qty_for_batch(batch_no):
	item_warehouses = frappe.db.sql("""
		select distinct item_code, warehouse
		from `tabStock Ledger Entry`
		where batch_no = %s
	""", batch_no)

	update_bin_expired_qty(item_warehouses)


def update_bin_expired_qty(item_warehouses):
	for item_code, warehouse in item_warehouses:
		# Locked first, so the qty isn't from before another user's stock update
		get_bin(item_code, warehouse)
		update_bin_qty(item_code, warehouse, {"expired_qty": get_expired_qty(item_code, warehouse)})


def get_expired_qty(item_code, warehouse):
	"""Loose stock of batches past their expiry date. Packages are left out: other quantities count them."""
	if not frappe.get_cached_value("Item", item_code, "has_batch_no"):
		return 0

	expired_batches = frappe.db.sql_list("""
		select name
		from `tabBatch`
		where item = %s and expiry_date < %s
	""", (item_code, getdate()))
	if not expired_batches:
		return 0

	batch_qtys = frappe.db.sql_list("""
		select sum(actual_qty)
		from `tabStock Ledger Entry`
		where batch_no in %(batches)s and warehouse = %(warehouse)s and item_code = %(item_code)s
			and ifnull(packing_slip, '') = '' and is_cancelled = 'No'
		group by batch_no
		for update
	""", {"batches": expired_batches, "warehouse": warehouse, "item_code": item_code})

	return flt(sum(max(flt(qty), 0) for qty in batch_qtys), 9)


def get_ordered_qty(item_code, warehouse):
	ordered_qty = frappe.db.sql("""
		select sum((po_item.qty - po_item.received_qty)*po_item.conversion_factor)
		from `tabPurchase Order Item` po_item, `tabPurchase Order` po
		where po_item.item_code=%s and po_item.warehouse=%s
		and po_item.qty > po_item.received_qty and po_item.parent=po.name
		and po.status not in ('Closed', 'Delivered') and po.docstatus=1
		and po_item.delivered_by_supplier = 0""", (item_code, warehouse))

	return flt(ordered_qty[0][0]) if ordered_qty else 0


def get_planned_qty(item_code, warehouse):
	planned_qty = frappe.db.sql("""
		select sum({work_order_planned_qty})
		from `tabWork Order`
		where production_item = %s and fg_warehouse = %s
			and docstatus = 1
			and status not in ('Stopped', 'Completed')
	""".format(work_order_planned_qty=work_order_planned_qty), (item_code, warehouse))

	return flt(planned_qty[0][0]) if planned_qty else 0


def update_bin_qty(item_code, warehouse, qty_dict=None):
	bin = get_bin(item_code, warehouse)
	mismatch = False
	for field, value in qty_dict.items():
		if flt(bin.get(field)) != flt(value):
			bin.set(field, flt(value))
			mismatch = True

	if mismatch:
		bin.set_projected_qty()
		bin.db_update()
		bin.clear_cache()


def set_stock_balance_as_per_serial_no(item_code=None, posting_date=None, posting_time=None,
	 	fiscal_year=None):
	if not posting_date:
		posting_date = nowdate()
	if not posting_time:
		posting_time = nowtime()

	condition = " and item.name='%s'" % item_code.replace("'", "'") if item_code else ""

	bin = frappe.db.sql("""select bin.item_code, bin.warehouse, bin.actual_qty, item.stock_uom
		from `tabBin` bin, tabItem item
		where bin.item_code = item.name and item.has_serial_no = 1 %s""" % condition)

	for d in bin:
		serial_nos = frappe.db.sql("""select count(name) from `tabSerial No`
			where item_code=%s and warehouse=%s and docstatus < 2""", (d[0], d[1]))

		if serial_nos and flt(serial_nos[0][0]) != flt(d[2]):
			print(d[0], d[1], d[2], serial_nos[0][0])

		sle = frappe.db.sql("""select valuation_rate, company from `tabStock Ledger Entry`
			where item_code = %s and warehouse = %s and ifnull(is_cancelled, 'No') = 'No'
			order by posting_date desc limit 1""", (d[0], d[1]))

		sle_dict = {
			"doctype": "Stock Ledger Entry",
			"item_code": d[0],
			"warehouse": d[1],
			"transaction_date": nowdate(),
			"posting_date": posting_date,
			"posting_time": posting_time,
			"voucher_type": "Stock Reconciliation (Manual)",
			"voucher_no": "",
			"voucher_detail_no": "",
			"actual_qty": flt(serial_nos[0][0]) - flt(d[2]),
			"stock_uom": d[3],
			"incoming_rate": (sle and flt(serial_nos[0][0]) > flt(d[2]) and flt(sle[0][0])) or 0,
			"company": (sle and cstr(sle[0][1])) or 0,
			"is_cancelled": "No",
			"batch_no": "",
			"serial_no": "",
		}

		sle_doc = frappe.get_doc(sle_dict)
		sle_doc.flags.ignore_validate = True
		sle_doc.flags.ignore_links = True
		sle_doc.insert()

		args = sle_dict.copy()
		args.update({
			"sle_id": sle_doc.name,
		})

		update_bin(args)
		update_entries_after({
			"item_code": d[0],
			"warehouse": d[1],
			"posting_date": posting_date,
			"posting_time": posting_time,
		})


def reset_serial_no_status_and_warehouse(serial_nos=None):
	if not serial_nos:
		serial_nos = frappe.db.sql_list("""select name from `tabSerial No` where docstatus = 0""")
		for serial_no in serial_nos:
			try:
				sr = frappe.get_doc("Serial No", serial_no)
				last_sle = sr.get_last_sle()
				if flt(last_sle.actual_qty) > 0:
					sr.warehouse = last_sle.warehouse

				sr.via_stock_ledger = True
				sr.save()
			except Exception:
				pass


def repost_gle_for_stock_transactions(posting_date=None, posting_time=None, for_warehouses=None):
	frappe.db.auto_commit_on_many_writes = 1

	if not posting_date:
		posting_date = "1900-01-01"
	if not posting_time:
		posting_time = "00:00"

	update_gl_entries_after(posting_date, posting_time, for_warehouses=for_warehouses)

	frappe.db.auto_commit_on_many_writes = 0


def repost_stock_mismatch_gle(company, from_date=None, to_date=None, auto_commit=False):
	from erpnext.controllers.stock_controller import (
		delete_voucher_gl_entries,
		get_unbilled_stock_vouchers,
		update_gl_entries_for_stock_voucher,
	)
	from erpnext.stock.report.stock_and_account_value_comparison.stock_and_account_value_comparison import (
		StockAndAccountValueComparison,
	)

	filters = {"company": company, "from_date": from_date, "to_date": to_date}
	mismatch_data = StockAndAccountValueComparison(filters).get_data()
	stock_vouchers = list(dict.fromkeys((d.voucher_type, d.voucher_no) for d in mismatch_data
		if d.voucher_type != "Journal Entry"))
	count = len(stock_vouchers)

	print("REPOSTING Stock Vouchers with GLE And SLE mismatch")
	for i, (voucher_type, voucher_no) in enumerate(stock_vouchers):
		print("{0}/{1}: {2} | {3}".format(i + 1, count, voucher_type, voucher_no))
		doc = frappe.get_doc(voucher_type, voucher_no)
		delete_voucher_gl_entries(voucher_type, voucher_no)
		doc.make_gl_entries(repost_future_gle=False, from_repost=True)
		doc.clear_cache()
		if auto_commit:
			frappe.db.commit()

	unbilled_stock_vouchers = get_unbilled_stock_vouchers(stock_vouchers)
	if unbilled_stock_vouchers:
		print()
		print("REPOSTING linked Sales Invoices and Delivery Note returns with Unbilled Stock Accounts")
		update_gl_entries_for_stock_voucher(unbilled_stock_vouchers, verbose=True)
		if auto_commit:
			frappe.db.commit()


def repost_all_stock_vouchers():
	import datetime
	import json
	import os

	frappe.flags.ignored_closed_or_disabled = 1
	frappe.flags.do_not_update_reserved_qty = 1
	frappe.flags.allow_repost_serial_no = 1
	frappe.db.auto_commit_on_many_writes = 1

	print("Enabling Allow Negative Stock")
	frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)

	filename = "repost_all_stock_vouchers_checkpoint.json"
	if not os.path.isfile(filename):
		print("No checkpoint found")
		print("Updating Purchase Valuation Rates")
		precs = frappe.db.sql("select 'Purchase Receipt' as doctype, name from `tabPurchase Receipt` where docstatus=1")
		pinvs = frappe.db.sql("select 'Purchase Invoice' as doctype, name from `tabPurchase Invoice` where docstatus=1")
		for doctype, name in precs + pinvs:
			doc = frappe.get_doc(doctype, name)

			if doc.doctype == "Purchase Receipt":
				doc.set_billed_valuation_amounts()
			if doc.doctype == "Purchase Invoice":
				doc.set_debit_note_amount()

			doc.set_landed_cost_voucher_amount()
			doc.update_valuation_rate("items")

			for d in doc.items:
				d.db_update()

			doc.clear_cache()

		frappe.db.commit()

		print("Getting Stock Vouchers List")
		vouchers = frappe.db.sql("""select distinct voucher_type, voucher_no
			from `tabStock Ledger Entry` sle
			order by posting_date, posting_time, creation""")

		print("Deleting SLEs")
		frappe.db.sql("delete from `tabStock Ledger Entry`")
		frappe.db.sql("delete from `tabStock Ledger Entry Dependency`")
		frappe.db.sql("delete from `tabStock Ledger Entry Serial No`")

		print("Deleting GLEs")
		for voucher_type, voucher_no in vouchers:
			frappe.db.sql("""delete from `tabGL Entry` where voucher_type=%s and voucher_no=%s""", (voucher_type, voucher_no))
		print()

		frappe.db.commit()
	else:
		print("Checkpoint found")
		with open(filename) as f:
			vouchers = json.loads(f.read())

	start_time = datetime.datetime.now()
	print("Starting at: {0}".format(start_time))

	i = 0
	for voucher_type, voucher_no in vouchers:
		try:
			doc = frappe.get_doc(voucher_type, voucher_no)
			if voucher_type == "Stock Entry":
				doc.calculate_rate_and_amount()
			elif voucher_type == "Purchase Receipt" and doc.is_subcontracted:
				doc.validate()

			doc.update_stock_ledger()
			doc.make_gl_entries(repost_future_gle=False, from_repost=True)

			frappe.db.commit()
			i += 1
			doc.clear_cache()

			now_time = datetime.datetime.now()
			total_duration = now_time - start_time
			repost_rate = flt(i) / total_duration.seconds if total_duration.seconds else "Inf"
			remaining_duration = datetime.timedelta(seconds=(len(vouchers) - i) / flt(repost_rate)) if flt(repost_rate) else "N/A"
			print("{0} / {1}: Elapsed Time: {4} | Rate: {5:.2f} Vouchers/Sec | ETA: {6} | {2} {3}".format(i, len(vouchers), voucher_type, voucher_no,
				total_duration, flt(repost_rate), remaining_duration))
		except:
			with open(filename, "w") as f:
				print("Creating checkpoint")
				f.write(json.dumps(vouchers[i:]))

			frappe.db.rollback()
			raise

	print("Disabling Allow Negative Stock")
	frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)
	frappe.db.commit()
	frappe.db.auto_commit_on_many_writes = 0

	if os.path.isfile(filename):
		print("Deleting Checkpoint")
		os.remove(filename)
