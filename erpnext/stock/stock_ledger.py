# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt
import datetime
import heapq
import json
from collections import Counter, deque
from itertools import count

import frappe
from frappe import _
from frappe.utils import cint, create_batch, cstr, flt, get_time, getdate, now, nowdate

import erpnext
from erpnext.stock.doctype.stock_ledger_entry_dependency.stock_ledger_entry_dependency import is_dependency_source
from erpnext.stock.utils import get_bin, get_valuation_method


class NegativeStockError(frappe.ValidationError):
	pass


_exceptions = frappe.local("stockledger_exceptions")


def make_sl_entries(sl_entries, *, allow_negative_stock=False, via_landed_cost_voucher=False):
	if sl_entries:
		cancel = True if sl_entries[0].get("is_cancelled") == "Yes" else False
		if cancel:
			set_as_cancel(sl_entries[0].get("voucher_no"), sl_entries[0].get("voucher_type"))

		bins_to_update = []
		bins_visited = set()

		for sle in sl_entries:
			sle_id = None
			creation = None
			if sle.get("is_cancelled") == "Yes":
				sle["actual_qty"] = -flt(sle["actual_qty"])

			sle_allow_negative_stock = cint(sle.get("allow_negative_stock"))

			if sle.get("actual_qty") or sle.get("voucher_type") == "Stock Reconciliation":
				sle_doc = make_entry(sle, sle_allow_negative_stock or allow_negative_stock, via_landed_cost_voucher)
				sle_id = sle_doc.get("name")
				# entries at the same time still have the balance from before the receipt's entries were deleted
				creation = None if cancel or via_landed_cost_voucher else sle_doc.get("creation")

			bin_key = (sle.get("item_code"), sle.get("warehouse"))
			if sle_id and bin_key not in bins_visited:
				bins_visited.add(bin_key)
				bin_args = {
					"item_code": sle.get("item_code"),
					"warehouse": sle.get("warehouse"),
					"batch_no": sle.get("batch_no"),
					"posting_date": sle.get("posting_date") or nowdate(),
					"posting_time": sle.get("posting_time"),
					"creation": creation,
					"sle_id": sle_id,
					"voucher_no": sle.get("voucher_no"),
				}
				bins_to_update.append((bin_args, sle_allow_negative_stock or allow_negative_stock))

		# the receipt's entries are made again right after
		if not (cancel and via_landed_cost_voucher):
			repost = StockLedgerRepost()
			for bin_args, bin_allow_negative_stock in bins_to_update:
				repost.add_bin(bin_args, bin_allow_negative_stock)

			repost.run()

		if cancel:
			delete_cancelled_entry(sl_entries[0].get("voucher_type"), sl_entries[0].get("voucher_no"))


def set_as_cancel(voucher_type, voucher_no):
	frappe.db.sql("""
		update `tabStock Ledger Entry`
		set is_cancelled='Yes', modified=%s, modified_by=%s
		where voucher_no=%s and voucher_type=%s
	""", (now(), frappe.session.user, voucher_type, voucher_no))


def make_entry(args, allow_negative_stock=False, via_landed_cost_voucher=False):
	args.update({"doctype": "Stock Ledger Entry"})
	sle = frappe.get_doc(args)
	sle.flags.ignore_permissions = 1
	sle.allow_negative_stock = allow_negative_stock
	sle.via_landed_cost_voucher = via_landed_cost_voucher
	# sle.insert()
	sle.submit()
	return sle


def delete_cancelled_entry(voucher_type, voucher_no):
	meta = frappe.get_meta("Stock Ledger Entry")
	table_fields = meta.get_table_fields()

	for df in table_fields:
		frappe.db.sql("""
			delete ch
			from `tab{0}` ch
			inner join `tabStock Ledger Entry` sle on ch.parent = sle.name
			where sle.voucher_type=%s and sle.voucher_no=%s
		""".format(df.options), (voucher_type, voucher_no))

	frappe.db.sql("""
		delete from `tabStock Ledger Entry`
		where voucher_type=%s and voucher_no=%s
	""", (voucher_type, voucher_no))


def get_allow_negative_stock(sle=None):
	if sle and sle.get("allow_negative_stock"):
		return True
	allow_negative_stock_setting = cint(frappe.db.get_single_value("Stock Settings", "allow_negative_stock"))
	allow_negative_stock_role = frappe.db.get_single_value("Stock Settings", "restrict_negative_stock_to_role")
	has_negative_stock_role_permission = not allow_negative_stock_role or allow_negative_stock_role in frappe.get_roles()
	return cint(allow_negative_stock_setting and has_negative_stock_role_permission)


def clear_reposted_vouchers():
	frappe.flags.stock_ledger_vouchers_reposted = None
	frappe.flags.stock_ledger_vouchers_value_changed = None


def update_entries_after(args, allow_zero_rate=False, allow_negative_stock=None, verbose=1):
	"""Recalculates a Bin's entries from the given time onwards, and the entries in other Bins that depend on them

		args = {
			"item_code": "ABC",
			"warehouse": "XYZ",
			"posting_date": "2012-12-12",
			"posting_time": "12:00"
		}
	"""
	repost = StockLedgerRepost(allow_zero_rate=allow_zero_rate, verbose=verbose)
	repost.add_bin(args, allow_negative_stock)
	repost.run()


class StockLedgerRepost:
	"""Recalculates the entries of several Bins, and of the Bins that depend on them, in date order

	Entries take their value from earlier ones, so in date order everything an entry needs is final when it's reached and
	each entry is recalculated once. Only an entry dated before one it depends on is recalculated again."""

	max_restarts = 100  # per entry and the entry it depends on

	def __init__(self, allow_zero_rate=False, verbose=1):
		self.allow_zero_rate = allow_zero_rate
		self.verbose = verbose
		self.bins = {}
		self.queue = []
		self.queue_order = count()
		self.failed_bin = None
		self.restarts = Counter()

		if not frappe.flags.stock_ledger_vouchers_reposted:
			frappe.flags.stock_ledger_vouchers_reposted = []
			frappe.flags.stock_ledger_vouchers_visited = set()
			frappe.flags.stock_ledger_vouchers_value_changed = set()

		# bulk actions go on after a rollback. Added each time, as a commit removes it
		frappe.db.after_rollback.add(clear_reposted_vouchers)

	def add_bin(self, args, allow_negative_stock=None):
		"""Loads the Bin's entries from args onwards, replacing what was loaded of it"""
		bin_key = (args.get("item_code"), args.get("warehouse"))
		replaced = self.bins.get(bin_key)

		bin_repost = BinRepost(args, allow_zero_rate=self.allow_zero_rate, allow_negative_stock=allow_negative_stock,
			verbose=self.verbose)
		bin_repost.position = replaced.position if replaced else len(self.bins)
		self.bins[bin_key] = bin_repost
		self.queue_next_entry(bin_repost)

	def run(self):
		while self.queue:
			*_sort_key, bin_repost, dependent = heapq.heappop(self.queue)
			if dependent:
				self.process_dependent(dependent)
			elif self.bins[bin_repost.bin_key] is bin_repost:
				self.process_next_entry(bin_repost)

		if self.failed_bin:
			self.failed_bin.raise_exceptions()

		for bin_repost in self.bins.values():
			bin_repost.update_bin()

	def process_next_entry(self, bin_repost):
		if self.failed_bin and bin_repost.position > self.failed_bin.position:
			return

		sle = bin_repost.pop_next_entry()
		bin_repost.process_sle(sle)

		# the shortage to report is the one in the first Bin, which may only turn up later
		if bin_repost.exceptions:
			self.failed_bin = bin_repost

		if not self.failed_bin:
			for entry in bin_repost.pop_dependent_entries(sle):
				dependent = frappe._dict(entry)
				dependent.depends_on = sle.name
				dependent.allow_negative_stock = bin_repost.allow_negative_stock
				self.add_to_queue(dependent, dependent=dependent)

		self.queue_next_entry(bin_repost)

	def process_dependent(self, dependent):
		if self.failed_bin:
			return

		allow_negative_stock = dependent.allow_negative_stock
		bin_repost = self.bins.get((dependent.item_code, dependent.warehouse))
		if bin_repost:
			bin_repost.allow_negative_stock = allow_negative_stock = \
				allow_negative_stock and bin_repost.allow_negative_stock

			if bin_repost.is_pending(dependent):
				return

			# dated before the entry it depends on, and already recalculated with that entry's old value
			restart_key = (dependent.name, dependent.depends_on)
			self.restarts[restart_key] += 1
			if self.restarts[restart_key] > self.max_restarts:
				frappe.throw(_("Stock Ledger Entries of {0} in {1} cannot be recalculated because they depend on each other")
					.format(frappe.get_desk_link("Item", dependent.item_code),
						frappe.get_desk_link("Warehouse", dependent.warehouse)))

		self.add_bin({
			"item_code": dependent.item_code,
			"warehouse": dependent.warehouse,
			"batch_no": dependent.batch_no,
			"posting_date": dependent.posting_date,
			"posting_time": dependent.posting_time,
			"creation": dependent.creation,
			"sle_id": dependent.name,
			"voucher_no": dependent.voucher_no,
		}, allow_negative_stock)

	def queue_next_entry(self, bin_repost):
		if bin_repost.entries:
			self.add_to_queue(bin_repost.entries[0], bin_repost=bin_repost)

	def add_to_queue(self, sle, bin_repost=None, dependent=None):
		# a dependent is checked before the same entry is recalculated, or it would look like it was missed
		sort_key = (sle.posting_date, sle.posting_time, sle.creation, 0 if dependent else 1, next(self.queue_order))
		heapq.heappush(self.queue, (*sort_key, bin_repost, dependent))


class BinRepost:
	"""Recalculates a Bin's entries one after another, from the balance before the first one"""

	def __init__(self, args, allow_zero_rate=False, allow_negative_stock=None, verbose=1):
		from frappe.model.meta import get_field_precision

		self.exceptions = []
		self.verbose = verbose
		self.allow_zero_rate = allow_zero_rate
		self.allow_negative_stock = allow_negative_stock
		if not self.allow_negative_stock:
			self.allow_negative_stock = get_allow_negative_stock()

		self.args = args
		self.item_code = args.get("item_code")
		self.warehouse = args.get("warehouse")
		self.bin_key = (self.item_code, self.warehouse)

		# locked before its entries, so that two reposts of a Bin wait for each other instead of deadlocking
		self.bin_doc = get_bin(self.item_code, self.warehouse)

		self.previous_sle = self.get_sle_before_datetime()
		self.previous_sle = self.previous_sle[0] if self.previous_sle else frappe._dict()

		self.previous_packing_slip_sle_dict = {}
		self.previous_batch_sle_dict = {}

		for key in ("qty_after_transaction", "valuation_rate", "stock_value", "total_packed_qty_after_transaction"):
			setattr(self, key, flt(self.previous_sle.get(key)))

		self.company = frappe.db.get_value("Warehouse", self.warehouse, "company", cache=1)
		self.value_precision = get_field_precision(frappe.get_meta("Stock Ledger Entry").get_field("stock_value"),
			currency=frappe.get_cached_value("Company", self.company, "default_currency"))

		self.prev_stock_value = self.previous_sle.stock_value or 0.0
		self.stock_queue = json.loads(self.previous_sle.stock_queue or "[]")
		self.valuation_method, self.batch_wise_valuation = get_valuation_method(self.item_code)
		self.stock_value_difference = 0.0

		# includes current entry!
		self.entries = deque(self.get_sle_after_datetime())
		self.pending_entries = {d.name for d in self.entries}
		self.sle_dependency_map = self.get_sle_dependency_map(self.entries)
		self.dependent_entries = self.get_dependent_entries_to_fix(self.entries)

	def pop_next_entry(self):
		sle = self.entries.popleft()
		self.pending_entries.remove(sle.name)
		return sle

	def is_pending(self, sle):
		return sle.name in self.pending_entries

	def pop_dependent_entries(self, sle):
		return self.dependent_entries.pop(sle.name, [])

	def update_bin(self):
		from erpnext.stock.stock_balance import get_expired_qty

		self.bin_doc.update({
			"valuation_rate": self.valuation_rate,
			"actual_qty": self.qty_after_transaction,
			"packed_qty": self.total_packed_qty_after_transaction,
			"expired_qty": get_expired_qty(self.item_code, self.warehouse),
			"stock_value": self.stock_value,
		})
		self.bin_doc.flags.via_stock_ledger_entry = True

		self.bin_doc.save(ignore_permissions=True)

	def process_sle(self, sle):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos, update_args_for_serial_no

		self.get_previous_packing_slip_sle(sle)
		if self.batch_wise_valuation:
			self.get_previous_batch_sle(sle)

		self.get_dependent_values(sle)

		# process values
		serial_nos = get_serial_nos(sle.serial_no)
		if serial_nos:
			if sle.voucher_type == "Stock Reconciliation" and not sle.reset_rate:
				self.set_stock_reconciliation_incoming_rate(sle)

			self.get_serialized_values(sle)
		else:
			if sle.voucher_type == "Stock Reconciliation" and sle.reset_rate:
				self.get_stock_reconciliation_reset_values(sle)
			else:
				if sle.voucher_type == "Stock Reconciliation":
					self.set_stock_reconciliation_actual_qty(sle)
					self.set_stock_reconciliation_incoming_rate(sle)

				if self.valuation_method == "Moving Average":
					self.get_moving_average_values(sle)
				else:
					self.get_fifo_values(sle)

		# set current sle values
		# rounding as per precision
		self.stock_value = flt(self.stock_value, self.value_precision)

		stock_value_difference = self.stock_value - self.prev_stock_value

		self.prev_stock_value = self.stock_value

		if self.batch_wise_valuation:
			self.batch_data.batch_stock_value = flt(self.batch_data.batch_stock_value, self.value_precision)
			self.batch_data.prev_batch_stock_value = self.batch_data.batch_stock_value

		stock_value_difference_changed = flt(stock_value_difference, 9) != sle.stock_value_difference

		sle.qty_after_transaction = self.qty_after_transaction
		sle.valuation_rate = self.valuation_rate
		sle.stock_value = self.stock_value
		sle.stock_queue = json.dumps(self.stock_queue)
		sle.stock_value_difference = stock_value_difference

		# Batch Values
		if self.batch_wise_valuation:
			sle.batch_qty_after_transaction = self.batch_data.batch_qty_after_transaction
			sle.batch_valuation_rate = self.batch_data.batch_valuation_rate
			sle.batch_stock_value = self.batch_data.batch_stock_value
		else:
			sle.batch_qty_after_transaction = self.qty_after_transaction
			sle.batch_valuation_rate = self.valuation_rate
			sle.batch_stock_value = self.stock_value

		# Packing Slip Qty
		self.packing_slip_data.packed_qty_after_transaction += sle.actual_qty
		self.packing_slip_data.packed_qty_after_transaction = flt(self.packing_slip_data.packed_qty_after_transaction, 9)
		sle.packed_qty_after_transaction = self.packing_slip_data.packed_qty_after_transaction

		if sle.packing_slip:
			self.total_packed_qty_after_transaction = flt(self.total_packed_qty_after_transaction + flt(sle.actual_qty), 9)
		sle.total_packed_qty_after_transaction = self.total_packed_qty_after_transaction

		# validate negative stock
		if not cint(self.allow_negative_stock):
			if self.batch_wise_valuation and not self.validate_negative_stock(sle, validate_batch=True):
				return
			if not self.validate_negative_stock(sle):
				return
			if not self.validate_negative_stock(sle, validate_batch=self.batch_wise_valuation, validate_packing_slip=True):
				return

		# update SLE and Serial Nos
		sle.doctype = "Stock Ledger Entry"
		sle.is_processed = 1
		sle.modified = now()
		sle.modified_by = frappe.session.user
		frappe.get_doc(sle).db_update()

		for serial_no in serial_nos:
			sr_doc = frappe.get_doc("Serial No", serial_no)
			update_args_for_serial_no(sr_doc, serial_no, sle)

		self.add_sle_to_reposted_flags(sle, stock_value_difference_changed)

	def validate_negative_stock(self, sle, validate_batch=False, validate_packing_slip=False):
		"""
			validate negative stock for entries current datetime onwards
			will not consider cancelled entries
		"""
		if validate_packing_slip:
			diff = self.packing_slip_data.packed_qty_after_transaction
		elif validate_batch:
			diff = self.batch_data.batch_qty_after_transaction
		else:
			diff = self.qty_after_transaction

		if diff < 0 and abs(diff) > 0.0001:
			# negative stock!
			exc = sle.copy().update({
				"diff": diff, "validate_batch": validate_batch, "validate_packing_slip": validate_packing_slip,
			})
			self.exceptions.append(exc)
			return False
		else:
			return True

	def get_serialized_values(self, sle):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

		incoming_rate = flt(sle.incoming_rate)
		actual_qty = flt(sle.actual_qty)
		serial_nos = get_serial_nos(sle.serial_no)

		if incoming_rate < 0:
			# wrong incoming rate
			incoming_rate = self.valuation_rate

		stock_value_change = 0
		if actual_qty > 0:
			stock_value_change = actual_qty * incoming_rate
		elif actual_qty < 0:
			# In case of delivery/stock issue, get average purchase rate
			# of serial nos of current entry
			outgoing_value = self.get_incoming_value_for_serial_nos(sle, serial_nos)
			stock_value_change = -1 * outgoing_value

		new_stock_qty = self.qty_after_transaction + actual_qty

		if new_stock_qty > 0:
			new_stock_value = (self.qty_after_transaction * self.valuation_rate) + stock_value_change
			if new_stock_value >= 0:
				# calculate new valuation rate only if stock value is positive
				# else it remains the same as that of previous entry
				self.valuation_rate = new_stock_value / new_stock_qty

		if not self.valuation_rate and sle.voucher_detail_no:
			allow_zero_rate = self.check_if_allow_zero_valuation_rate(sle.voucher_type, sle.voucher_detail_no)
			if not allow_zero_rate:
				self.valuation_rate = get_valuation_rate(
					sle.item_code, sle.warehouse,
					voucher_type=sle.voucher_type, voucher_no=sle.voucher_no,
					batch_no=sle.batch_no, allow_zero_rate=self.allow_zero_rate,
					company=sle.company, batch_wise_valuation=0,
					posting_date=sle.posting_date, posting_time=sle.posting_time,
				)

		self.qty_after_transaction += flt(sle.actual_qty)
		self.stock_value = flt(self.qty_after_transaction) * flt(self.valuation_rate)

	def get_incoming_value_for_serial_nos(self, sle, serial_nos):
		previous_sle_map = get_previous_serial_no_sles(sle, incoming_only=True)

		incoming_values = 0
		for serial_no in serial_nos:
			previous_sle = previous_sle_map.get(serial_no)
			if not previous_sle:
				item_link = frappe.get_desk_link("Item", sle.item_code)
				serial_no_link = frappe.get_desk_link("Serial No", serial_no)
				voucher_link = frappe.get_desk_link(sle.voucher_type, sle.voucher_no)
				warehouse_link = frappe.get_desk_link("Warehouse", sle.warehouse)
				frappe.throw(_("Incoming Rate for {0} {1} in {2} cannot be found to process Stock Ledger Entries for {3} on {4} {5}")
					.format(item_link,
						serial_no_link,
						warehouse_link,
						voucher_link,
						frappe.format(sle.posting_date),
						frappe.format(sle.posting_time)),
				)

			incoming_values += flt(previous_sle.incoming_rate)

		return incoming_values

	def get_moving_average_values(self, sle):
		actual_qty = flt(sle.actual_qty)
		prev_qty = flt(self.batch_data.batch_qty_after_transaction if self.batch_wise_valuation else self.qty_after_transaction)

		new_qty = flt(prev_qty + actual_qty, 9)
		prev_valuation_rate = flt(self.batch_data.batch_valuation_rate if self.batch_wise_valuation else self.valuation_rate)
		new_valuation_rate = prev_valuation_rate

		if new_qty >= 0:
			if actual_qty > 0:
				if prev_qty <= 0:
					new_valuation_rate = sle.incoming_rate
				else:
					new_stock_value = (prev_qty * prev_valuation_rate) + \
						(actual_qty * sle.incoming_rate)

					new_valuation_rate = new_stock_value / new_qty

			elif sle.outgoing_rate:
				if new_qty:
					prev_stock_value = prev_qty * prev_valuation_rate
					new_stock_value = prev_stock_value + (actual_qty * sle.outgoing_rate)

					# otherwise it goes out at the previous rate
					if self.has_enough_value_to_return(prev_stock_value, new_stock_value):
						new_valuation_rate = new_stock_value / new_qty
				else:
					new_valuation_rate = sle.outgoing_rate

		else:
			if prev_qty >= 0 and sle.outgoing_rate:
				new_valuation_rate = sle.outgoing_rate

			if not new_valuation_rate and actual_qty > 0:
				new_valuation_rate = sle.incoming_rate

			# Get valuation rate from previous SLE or Item master, if item does not have the
			# allow zero valuration rate flag set
			if not new_valuation_rate and sle.voucher_detail_no:
				allow_zero_valuation_rate = self.check_if_allow_zero_valuation_rate(sle.voucher_type, sle.voucher_detail_no)
				if not allow_zero_valuation_rate:
					new_valuation_rate = get_valuation_rate(
						sle.item_code, sle.warehouse,
						voucher_type=sle.voucher_type, voucher_no=sle.voucher_no,
						batch_no=sle.batch_no, allow_zero_rate=self.allow_zero_rate,
						company=sle.company, batch_wise_valuation=self.batch_wise_valuation,
						posting_date=sle.posting_date, posting_time=sle.posting_time,
					)

		self.qty_after_transaction += flt(sle.actual_qty)
		self.qty_after_transaction = flt(self.qty_after_transaction, 9)
		if self.batch_wise_valuation:
			self.batch_data.batch_qty_after_transaction += flt(sle.actual_qty)
			self.batch_data.batch_qty_after_transaction = flt(self.batch_data.batch_qty_after_transaction, 9)
			self.batch_data.batch_valuation_rate = new_valuation_rate
			self.batch_data.batch_stock_value = flt(self.batch_data.batch_qty_after_transaction) * flt(self.batch_data.batch_valuation_rate)

			stock_value_difference = self.batch_data.batch_stock_value - self.batch_data.prev_batch_stock_value
			self.stock_value = self.prev_stock_value + stock_value_difference
			self.valuation_rate = self.stock_value / self.qty_after_transaction if self.qty_after_transaction \
				else new_valuation_rate
		else:
			self.valuation_rate = new_valuation_rate
			self.stock_value = flt(self.qty_after_transaction) * flt(self.valuation_rate)

	def get_fifo_values(self, sle):
		incoming_rate = flt(sle.incoming_rate)
		actual_qty = flt(sle.actual_qty)
		outgoing_rate = flt(sle.outgoing_rate)

		if actual_qty > 0:
			if not self.stock_queue:
				self.stock_queue.append([0, 0])

			# last row has the same rate, just updated the qty
			if self.stock_queue[-1][1] == incoming_rate:
				self.stock_queue[-1][0] += actual_qty
				self.stock_queue[-1][0] = flt(self.stock_queue[-1][0], 9)
			else:
				if self.stock_queue[-1][0] > 0:
					self.stock_queue.append([actual_qty, incoming_rate])
				else:
					qty = flt(self.stock_queue[-1][0] + actual_qty, 9)
					self.stock_queue[-1] = [qty, incoming_rate]
		else:
			qty_to_pop = abs(actual_qty)
			while qty_to_pop:
				if not self.stock_queue:
					# Get valuation rate from last sle if exists or from valuation rate field in item master
					allow_zero_valuation_rate = self.check_if_allow_zero_valuation_rate(sle.voucher_type, sle.voucher_detail_no)
					if not allow_zero_valuation_rate:
						rate = get_valuation_rate(
							sle.item_code, sle.warehouse,
							voucher_type=sle.voucher_type, voucher_no=sle.voucher_no,
							batch_no=sle.batch_no, allow_zero_rate=self.allow_zero_rate,
							posting_date=sle.posting_date, posting_time=sle.posting_time,
							company=sle.company,
						)
					else:
						rate = 0

					self.stock_queue.append([0, rate])

				index = None
				if outgoing_rate > 0:
					# Find the entry where rate matched with outgoing rate
					for i, v in enumerate(self.stock_queue):
						if v[1] == outgoing_rate:
							index = i
							break

					# If no entry found with outgoing rate, collapse stack
					if index is None:
						prev_stock_value = sum(d[0] * d[1] for d in self.stock_queue)
						new_stock_value = prev_stock_value - qty_to_pop * outgoing_rate
						new_stock_qty = flt(sum(d[0] for d in self.stock_queue) - qty_to_pop, 9)

						# otherwise it goes out like an issue
						if new_stock_qty > 0 and not self.has_enough_value_to_return(prev_stock_value, new_stock_value):
							outgoing_rate = 0
							continue

						self.stock_queue = [[new_stock_qty, flt(new_stock_value / new_stock_qty, 9) if new_stock_qty > 0 else outgoing_rate]]
						break
				else:
					index = 0

				# select first batch or the batch with same rate
				batch = self.stock_queue[index]
				if qty_to_pop >= batch[0]:
					# consume current batch
					qty_to_pop = flt(qty_to_pop - batch[0], 9)
					self.stock_queue.pop(index)
					if not self.stock_queue and qty_to_pop:
						# stock finished, qty still remains to be withdrawn
						# negative stock, keep in as a negative batch
						self.stock_queue.append([-qty_to_pop, outgoing_rate or batch[1]])
						break

				else:
					# qty found in current batch
					# consume it and exit
					batch[0] = flt(batch[0] - qty_to_pop, 9)
					qty_to_pop = 0

		stock_value = sum(flt(batch[0]) * flt(batch[1]) for batch in self.stock_queue)
		stock_qty = flt(sum(flt(batch[0]) for batch in self.stock_queue), 9)

		if stock_qty:
			self.valuation_rate = stock_value / flt(stock_qty)

		if not self.stock_queue:
			self.stock_queue.append([0, flt(sle.incoming_rate or sle.outgoing_rate or self.valuation_rate, 9)])

		self.qty_after_transaction += flt(sle.actual_qty)
		self.stock_value = sum(flt(batch[0]) * flt(batch[1]) for batch in self.stock_queue)

	def has_enough_value_to_return(self, prev_stock_value, new_stock_value):
		"""A purchase return at the receipt's rate must not turn the value of the remaining stock negative"""
		# each partial return's value is rounded, so together they can be worth a few cents more than the receipt
		rounding_allowance = 5 / 10 ** self.value_precision
		return new_stock_value >= -rounding_allowance or prev_stock_value < -rounding_allowance

	def set_stock_reconciliation_actual_qty(self, sle):
		if self.batch_wise_valuation:
			actual_qty = sle.batch_qty_after_transaction - self.batch_data.batch_qty_after_transaction
		else:
			actual_qty = sle.qty_after_transaction - self.qty_after_transaction

		# the incoming rate is divided by it, and float noise would make that huge
		sle.actual_qty = flt(actual_qty, 9)

	def set_stock_reconciliation_incoming_rate(self, sle):
		if flt(sle.actual_qty) > 0:
			if self.batch_wise_valuation:
				sle.incoming_rate = self.batch_data.batch_valuation_rate
			else:
				sle.incoming_rate = self.valuation_rate
		else:
			sle.incoming_rate = 0

	def get_stock_reconciliation_reset_values(self, sle):
		self.set_stock_reconciliation_actual_qty(sle)

		if self.batch_wise_valuation:
			self.qty_after_transaction += sle.actual_qty

			self.batch_data.batch_valuation_rate = sle.batch_valuation_rate
			self.batch_data.batch_qty_after_transaction = sle.batch_qty_after_transaction

			self.batch_data.batch_stock_value = flt(self.batch_data.batch_qty_after_transaction) * flt(
				self.batch_data.batch_valuation_rate)
			stock_value_difference = self.batch_data.batch_stock_value - self.batch_data.prev_batch_stock_value
			self.stock_value = self.prev_stock_value + stock_value_difference

			if self.qty_after_transaction:
				self.valuation_rate = self.stock_value / self.qty_after_transaction

			if flt(sle.actual_qty) > 0:
				sle.incoming_rate = stock_value_difference / sle.actual_qty
			else:
				sle.incoming_rate = 0
		else:
			self.valuation_rate = sle.valuation_rate
			self.qty_after_transaction = sle.qty_after_transaction
			self.stock_queue = [[self.qty_after_transaction, self.valuation_rate]]
			self.stock_value = flt(self.qty_after_transaction) * flt(self.valuation_rate)

			if flt(sle.actual_qty) > 0:
				sle.incoming_rate = (self.stock_value - self.prev_stock_value) / sle.actual_qty
			else:
				sle.incoming_rate = 0

	def get_dependent_values(self, sle):
		dependencies = self.sle_dependency_map.get(sle.name)
		if dependencies:
			dependency_keys = list(dependencies.keys())

			# locked to read the current cost, by name to not block new entries
			dependency_sles = self.get_dependency_sles("""name in (
				select name from `tabStock Ledger Entry`
				where (voucher_type, voucher_no, voucher_detail_no) in %s and name != %s
			)""", [dependency_keys, sle.name])

			# made again under another name since this transaction started, e.g. by a Landed Cost Voucher
			keys_found = {(d.voucher_type, d.voucher_no, d.voucher_detail_no) for d in dependency_sles}
			missing_keys = [key for key in dependency_keys if key not in keys_found]
			if missing_keys:
				dependency_sles += self.get_dependency_sles(
					"(voucher_type, voucher_no, voucher_detail_no) in %s and name != %s", [missing_keys, sle.name])

			dependent_sle_value = flt(sle.additional_cost)

			sources_by_key = {}
			for dep_sle in dependency_sles:
				dependency_key = (dep_sle.voucher_type, dep_sle.voucher_no, dep_sle.voucher_detail_no)
				if is_dependency_source(dependencies[dependency_key], dep_sle):
					sources_by_key.setdefault(dependency_key, []).append(dep_sle)

			for dependency_key, sources in sources_by_key.items():
				dependency_details = dependencies[dependency_key]
				source_value = sum(d.stock_value_difference for d in sources)
				source_qty = sum(d.actual_qty for d in sources)

				if dependency_details.dependency_type == "Rate":
					rate = source_value / source_qty if source_qty else 0
					current_dependency_value = rate * sle.actual_qty
				else:
					current_dependency_value = -1 * source_value

				dependent_sle_value += current_dependency_value * dependency_details.dependency_percentage / 100

			dependent_sle_value = flt(dependent_sle_value, self.value_precision)
			rate = flt(dependent_sle_value / sle.actual_qty, 9)

			if sle.actual_qty > 0:
				sle.incoming_rate = rate
				sle.outgoing_rate = 0
			elif sle.actual_qty < 0:
				sle.outgoing_rate = rate
				sle.incoming_rate = 0

	def get_dependency_sles(self, condition, values):
		return frappe.db.sql(f"""
			select voucher_type, voucher_no, voucher_detail_no, item_code, warehouse, batch_no,
				stock_value_difference, incoming_rate, outgoing_rate, actual_qty
			from `tabStock Ledger Entry`
			where {condition}
				and ifnull(is_cancelled, 'No')='No'
			lock in share mode
		""", values, as_dict=1)

	def get_concurrent_entries(self, sles):
		"""Entries others saved since this transaction started: only a locking read finds their dependencies"""
		names = {d.name for d in sles}
		if not names:
			return []

		if frappe.flags.concurrent_sles is None:
			frappe.flags.concurrent_sles = set()

		# remembered, as they become visible once this transaction updates them
		visible = frappe.db.sql_list("select name from `tabStock Ledger Entry` where name in %s", [names])
		frappe.flags.concurrent_sles |= names - set(visible)
		return [d for d in sles if d.name in frappe.flags.concurrent_sles]

	def get_dependencies(self, key_fields, keys, lock=False):
		dependencies = []
		# a long list can scan the whole table, and lock it
		for batch in create_batch(list(dict.fromkeys(keys)), 100):
			dependencies += frappe.db.sql(f"""
				select parent, dependent_voucher_type, dependent_voucher_no, dependent_voucher_detail_no,
					dependent_item_code, dependent_warehouse, dependent_batch_no,
					dependency_type, dependency_percentage, dependency_qty_filter
				from `tabStock Ledger Entry Dependency`
				where {key_fields} in %s
				{"lock in share mode" if lock else ""}
			""", [batch], as_dict=1)

		return dependencies

	def get_sle_dependency_map(self, sles):
		if not sles:
			return []

		# only these are locked: an entry's own dependencies don't change once it's saved
		concurrent_names = {d.name for d in self.get_concurrent_entries(sles)}
		dependencies = self.get_dependencies("parent", {d.name for d in sles} - concurrent_names)
		dependencies += self.get_dependencies("parent", concurrent_names, lock=True)

		dependency_map = {}
		for d in dependencies:
			dependency_key = (d.dependent_voucher_type, d.dependent_voucher_no, d.dependent_voucher_detail_no)
			sle_dependencies = dependency_map.setdefault(d.parent, {})
			sle_dependencies[dependency_key] = d

		return dependency_map

	def get_dependent_entries_to_fix(self, sles):
		"""Entries in other Bins that take their value from these, by the entry they depend on"""
		sles_by_row = {}
		for sle in sles:
			dependency_key = (sle.voucher_type, sle.voucher_no, sle.voucher_detail_no)
			sles_by_row.setdefault(dependency_key, []).append(sle)

		if not sles_by_row:
			return {}

		# locked to find entries others saved since this transaction started, but blocks some of other items too
		dependencies = self.get_dependencies(
			"(dependent_voucher_type, dependent_voucher_no, dependent_voucher_detail_no)", list(sles_by_row), lock=True)
		if not dependencies:
			return {}

		# cannot be same (item_code, warehouse) since it'll already be in the SLEs to fix list
		# exclude cancelled entries
		# exclude incompletely posted entries
		dependent_entries = frappe.db.sql("""
			select name, item_code, warehouse, batch_no, posting_date, posting_time, creation, voucher_type, voucher_no
			from `tabStock Ledger Entry` force index (primary)
			where name in %(names)s
				and (item_code, warehouse) != (%(item_code)s, %(warehouse)s)
				and ifnull(is_cancelled, 'No') = 'No'
				and is_processed = 1
			for update
		""", {
			"names": list({d.parent for d in dependencies}),
			"item_code": self.item_code,
			"warehouse": self.warehouse,
		}, as_dict=1)
		dependent_entries = {d.name: d for d in dependent_entries}

		dependent_map = {}
		for d in dependencies:
			entry = dependent_entries.get(d.parent)
			if not entry:
				continue

			dependency_key = (d.dependent_voucher_type, d.dependent_voucher_no, d.dependent_voucher_detail_no)
			for sle in sles_by_row.get(dependency_key, []):
				if is_dependency_source(d, sle):
					dependent_map.setdefault(sle.name, []).append(entry)

		return dependent_map

	def check_if_allow_zero_valuation_rate(self, voucher_type, voucher_detail_no):
		ref_item_dt = voucher_type
		if voucher_type == "Stock Entry":
			ref_item_dt = voucher_type + " Detail"
		elif voucher_type in ["Purchase Invoice", "Sales Invoice", "Delivery Note", "Purchase Receipt"]:
			ref_item_dt = voucher_type + " Item"

		if ref_item_dt and frappe.get_meta(ref_item_dt).has_field("allow_zero_valuation_rate"):
			return frappe.db.get_value(ref_item_dt, voucher_detail_no, "allow_zero_valuation_rate")
		else:
			return 1

	def get_sle_before_datetime(self):
		"""get previous stock ledger entry before current time-bucket"""
		if self.args.get("sle_id"):
			self.args["name"] = self.args.get("sle_id")

		operator = "<=" if self.args.get("name") and self.args.get("creation") else "<"
		return get_stock_ledger_entries(self.args, operator, "desc", "limit 1", for_update=True)

	def get_sle_after_datetime(self):
		"""get Stock Ledger Entries after a particular datetime, for reposting"""
		return get_stock_ledger_entries(self.previous_sle or frappe._dict({
				"item_code": self.args.get("item_code"), "warehouse": self.args.get("warehouse"),
			}), ">=", "asc", include_unprocessed=True, for_update=True)

	def get_previous_batch_sle(self, sle):
		self.batch_data = self.previous_batch_sle_dict.get(sle.batch_no)

		if not self.batch_data:
			previous_batch_sle = get_stock_ledger_entries(sle, "<=", "desc", "limit 1",
				for_update=True, batch_sle=True)
			previous_batch_sle = previous_batch_sle[0] if previous_batch_sle else frappe._dict()

			self.batch_data = self.previous_batch_sle_dict[sle.batch_no] = frappe._dict()
			for key in ("batch_qty_after_transaction", "batch_valuation_rate", "batch_stock_value"):
				self.batch_data[key] = flt(previous_batch_sle.get(key))
			self.batch_data.prev_batch_stock_value = self.batch_data.batch_stock_value or 0.0

	def get_previous_packing_slip_sle(self, sle):
		self.packing_slip_data = self.previous_packing_slip_sle_dict.get((cstr(sle.batch_no), cstr(sle.packing_slip)))

		if not self.packing_slip_data:
			previous_packing_slip_sle = get_stock_ledger_entries(sle, "<=", "desc", "limit 1",
				for_update=True, packing_slip_sle=True, batch_sle=bool(sle.batch_no))
			previous_packing_slip_sle = previous_packing_slip_sle[0] if previous_packing_slip_sle else frappe._dict()

			self.packing_slip_data = self.previous_packing_slip_sle_dict[cstr(sle.batch_no), cstr(sle.packing_slip)] = frappe._dict()
			for key in ("packed_qty_after_transaction",):
				self.packing_slip_data[key] = flt(previous_packing_slip_sle.get(key))

	def raise_exceptions(self):
		deficiency = min(e["diff"] for e in self.exceptions)
		exc = list(filter(lambda d: d["diff"] == deficiency, self.exceptions))
		exc = exc[0] if exc else {}

		if self.batch_wise_valuation and exc.get("validate_batch"):
			batch_msg = " ({0})".format(frappe.get_desk_link("Batch", exc.batch_no))
		else:
			batch_msg = ""

		if exc.get("validate_packing_slip"):
			if exc.packing_slip:
				packing_slip_msg = " ({0})".format(frappe.get_desk_link("Packing Slip", exc.packing_slip))
			else:
				packing_slip_msg = _(" (Unpacked)")
		else:
			packing_slip_msg = ""

		if ((self.exceptions[0]["voucher_type"], self.exceptions[0]["voucher_no"]) in
			frappe.local.flags.currently_saving):

			msg = _("{diff} {uom} of {item}{batch}{package} needed in {warehouse} to complete this transaction.").format(
				diff=frappe.bold(frappe.format(abs(deficiency), df={"fieldtype": "Float", "precision": 9})),
				uom=exc.stock_uom,
				item=frappe.get_desk_link("Item", self.item_code),
				batch=batch_msg,
				package=packing_slip_msg,
				warehouse=frappe.get_desk_link("Warehouse", self.warehouse))
		else:
			msg = _("{diff} {uom} of {item}{batch}{package} needed in {warehouse} on {date} {time} for {voucher} to complete this transaction.").format(
				diff=frappe.bold(frappe.format(abs(deficiency), df={"fieldtype": "Float", "precision": 9})),
				uom=exc.stock_uom,
				item=frappe.get_desk_link("Item", self.item_code),
				batch=batch_msg,
				package=packing_slip_msg,
				warehouse=frappe.get_desk_link("Warehouse", self.warehouse),
				date=frappe.format(self.exceptions[0]["posting_date"]),
				time=frappe.format(self.exceptions[0]["posting_time"]),
				voucher=frappe.get_desk_link(self.exceptions[0]["voucher_type"], self.exceptions[0]["voucher_no"]))

		if self.verbose:
			frappe.throw(msg, NegativeStockError, title="Insufficient Stock")
		else:
			raise NegativeStockError(msg)

	def add_sle_to_reposted_flags(self, sle, stock_value_difference_changed):
		voucher_tuple = (sle.voucher_type, sle.voucher_no)

		if stock_value_difference_changed:
			frappe.flags.stock_ledger_vouchers_value_changed.add(voucher_tuple)

		if voucher_tuple not in frappe.flags.stock_ledger_vouchers_visited:
			frappe.flags.stock_ledger_vouchers_visited.add(voucher_tuple)

			frappe.flags.stock_ledger_vouchers_reposted.append(frappe._dict({
				"posting_date": sle.posting_date,
				"posting_time": sle.posting_time,
				"voucher_type": sle.voucher_type,
				"voucher_no": sle.voucher_no,
			}))


def get_previous_sle(args, for_update=False, packing_slip_sle=False):
	"""
		get the last sle on or before the current time-bucket,
		to get actual qty before transaction, this function
		is called from various transaction like stock entry, reco etc

		args = {
			"item_code": "ABC",
			"warehouse": "XYZ",
			"posting_date": "2012-12-12",
			"posting_time": "12:00",
			"sle": "name of reference Stock Ledger Entry"
		}
	"""
	if args.get("item_code") and args.get("batch_no"):
		_valuation_method, batch_wise_valuation = get_valuation_method(args.get("item_code"))
	else:
		batch_wise_valuation = 0

	args["name"] = args.get("sle", None) or ""
	sle = get_stock_ledger_entries(
		args,
		operator="<=",
		order="desc",
		limit="limit 1",
		for_update=for_update,
		batch_sle=batch_wise_valuation,
		packing_slip_sle=packing_slip_sle,
	)

	return (sle and sle[0]) or {}


def get_stock_ledger_entries(previous_sle, operator=None,
		order="desc", limit=None, for_update=False,
		batch_sle=False, packing_slip_sle=False, check_serial_no=False,
		include_unprocessed=False, extra_conditions=None,
		debug=False):
	"""get stock ledger entries filtered by specific posting datetime conditions"""
	from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

	conditions = ""

	if previous_sle.get("creation"):
		conditions += " and (posting_date, posting_time, creation) {0} (%(posting_date)s, %(posting_time)s, %(creation)s)".format(operator)
	else:
		conditions += " and (posting_date, posting_time) {0} (%(posting_date)s, %(posting_time)s)".format(operator)

	# narrows both to the right dates, as MariaDB can't use an index to compare several fields together
	conditions += " and posting_date {0} %(posting_date)s".format(">=" if ">" in operator else "<=")

	if previous_sle.get("warehouse"):
		conditions += " and warehouse = %(warehouse)s"

	if check_serial_no and previous_sle.get("serial_no"):
		serial_nos = get_serial_nos(previous_sle.get("serial_no"))
		serial_nos = [frappe.db.escape(d) for d in serial_nos]
		conditions += """ and exists(select sr.name from `tabStock Ledger Entry Serial No` sr
			where sr.parent = `tabStock Ledger Entry`.name and sr.serial_no in ({0}))""".format(", ".join(serial_nos))

	if not previous_sle.get("posting_date"):
		previous_sle["posting_date"] = "1900-01-01"
	if not previous_sle.get("posting_time") and type(previous_sle.get("posting_time")) is not datetime.timedelta:
		previous_sle["posting_time"] = "00:00"

	if batch_sle:
		conditions += " and batch_no = %(batch_no)s"

	if packing_slip_sle:
		if previous_sle.get("packing_slip"):
			conditions += " and packing_slip = %(packing_slip)s"
		else:
			conditions += " and (packing_slip is null or packing_slip = '')"

	if operator in (">", ">=", "<=") and previous_sle.get("name"):
		conditions += " and name!=%(name)s"

	if not include_unprocessed:
		conditions += " and is_processed = 1"

	# from code only: previous_sle can hold client data
	if extra_conditions:
		conditions += " and " + extra_conditions

	# with a limit, MariaDB may read (and lock) other items' entries through posting_sort_index
	return frappe.db.sql("""
		select *, timestamp(posting_date, posting_time) as timestamp
		from `tabStock Ledger Entry` force index (item_warehouse_posting_index, batch_warehouse_posting_index)
		where item_code = %(item_code)s
			{conditions}
			and ifnull(is_cancelled, 'No')='No'
		order by posting_date {order}, posting_time {order}, creation {order}
		{limit} {for_update}
	""".format(
		conditions=conditions,
		limit=limit or "",
		for_update=(for_update and "for update") or "",
		order=order,
	), previous_sle, as_dict=1, debug=debug)


def lock_stock_ledger_entries(vouchers):
	voucher_nos = [voucher_no for _voucher_type, voucher_no in vouchers]
	# only the index would be locked without a field that isn't in it
	fields = ["name", "stock_value_difference"]
	# a long list can scan the whole table, and lock it
	for batch in create_batch(voucher_nos, 100):
		get_current_sles({"voucher_no": ["in", batch]}, fields, find_with_lock=True)


def get_current_sles(filters, fields, find_with_lock=False):
	"""Entries with their values as they are now, not as they were when this transaction started

	find_with_lock: for a voucher submitted by someone else since then, as a normal read doesn't find its entries"""
	def get_locked(filters):
		query, values = frappe.qb.get_query("Stock Ledger Entry", filters=filters, fields=fields).walk()
		return frappe.db.sql(f"{query} lock in share mode", values, as_dict=1)

	if find_with_lock:
		return get_locked(filters)

	names = frappe.get_all("Stock Ledger Entry", filters=filters, pluck="name", order_by=None)
	if not names:
		return []

	# locked by name to not block new entries, unless they were made again under other names
	sles = get_locked({"name": ["in", names]})
	return sles if len(sles) == len(names) else get_locked(filters)


def get_serial_nos_after_sle(args, for_update=False):
	from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

	data = get_stock_ledger_entries(args, "<=", "asc", batch_sle=args.get("batch_no"), for_update=for_update)

	serial_nos = set()
	for d in data:
		sle_serial_nos = set(get_serial_nos(d.serial_no))
		if d.actual_qty > 0:
			serial_nos = serial_nos.union(sle_serial_nos)
		else:
			serial_nos = serial_nos - sle_serial_nos

	return "\n".join(serial_nos)


def get_previous_serial_no_sles(sle, incoming_only=True):
	from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

	extra_conditions = "company = %(company)s"
	if incoming_only:
		extra_conditions += " and actual_qty > 0"

	previous_serial_sles = get_stock_ledger_entries(sle.copy(), "<=", order="desc", check_serial_no=True,
		extra_conditions=extra_conditions)
	previous_sle_map = {}
	for previous_sle in previous_serial_sles:
		previous_sle_serial_nos = get_serial_nos(previous_sle.serial_no)
		for sr in previous_sle_serial_nos:
			if sr not in previous_sle_map:
				previous_sle_map[sr] = previous_sle

	return previous_sle_map


def get_valuation_rate(
	item_code,
	warehouse,
	voucher_type,
	voucher_no,
	batch_no=None,
	allow_zero_rate=False,
	company=None,
	raise_error_if_no_rate=False,
	batch_wise_valuation=None,
	posting_date=None,
	posting_time=None,
	ignore_zero_rate=False,
):
	# Get valuation rate from last sle for the same item and warehouse
	if not company:
		company = erpnext.get_default_company()

	posting_date_condition = ""
	if posting_date:
		posting_date = getdate(posting_date)
		if posting_time:
			posting_time = get_time(posting_time)
			posting_date_condition = f"and (posting_date, posting_time) <= ('{posting_date}', '{posting_time}')"
		else:
			posting_date_condition = f"and posting_date <= '{posting_date}'"

	last_valuation_rate = None

	if batch_wise_valuation is None:
		_valuation_method, batch_wise_valuation = get_valuation_method(item_code)

	if batch_no and batch_wise_valuation:
		last_valuation_rate = get_batch_valuation_rate(item_code, warehouse, voucher_type, voucher_no, batch_no,
			posting_date_condition=posting_date_condition)

	if not last_valuation_rate:
		last_valuation_rate = frappe.db.sql(f"""
			select valuation_rate
			from `tabStock Ledger Entry`
			where item_code = %s
				and warehouse = %s
				and valuation_rate {'>' if (batch_no and batch_wise_valuation) or ignore_zero_rate else '>='} 0
				and is_processed = 1
				and not (voucher_no = %s and voucher_type = %s)
				{posting_date_condition}
			order by posting_date desc, posting_time desc, creation desc
			limit 1
		""", (item_code, warehouse, voucher_no, voucher_type))

	if not last_valuation_rate:
		# Get valuation rate from last sle for the item against any warehouse
		if posting_date_condition:
			last_valuation_rate = frappe.db.sql(f"""
				select valuation_rate
				from `tabStock Ledger Entry`
				where
					item_code = %s
					AND valuation_rate > 0
					AND is_processed = 1
					AND NOT(voucher_no = %s AND voucher_type = %s)
					{posting_date_condition}
				order by posting_date desc, posting_time desc, creation desc
				limit 1
			""", (item_code, voucher_no, voucher_type))
		else:
			last_valuation_rate = frappe.db.sql("""
				select sum(stock_value) / sum(actual_qty) as valuation_rate
				from `tabBin`
				where item_code = %s and stock_value > 0 and actual_qty > 0
			""", item_code)

	if last_valuation_rate:
		return flt(last_valuation_rate[0][0])  # as there is previous records, it might come with zero rate

	# If negative stock allowed, and item delivered without any incoming entry,
	# system does not found any SLE, then take valuation rate from Item
	valuation_rate = frappe.db.get_value("Item", item_code, "valuation_rate")

	if (
		not allow_zero_rate
		and not valuation_rate
		and raise_error_if_no_rate
		and cint(erpnext.is_perpetual_inventory_enabled(company))
	):
		frappe.local.message_log = []
		form_link = frappe.utils.get_link_to_form("Item", item_code)

		message = _("Valuation Rate for the Item {0}, is required to do accounting entries for {1} {2}.").format(form_link, voucher_type, voucher_no)
		message += "<br><br>" + _(" Here are the options to proceed:")
		solutions = "<li>" + _("If the item is transacting as a Zero Valuation Rate item in this entry, please enable 'Allow Zero Valuation Rate' in the {0} Item table.").format(voucher_type) + "</li>"
		solutions += "<li>" + _("If not, you can Cancel / Submit this entry ") + _("{0}").format(frappe.bold("after")) + _(" performing either one below:") + "</li>"
		sub_solutions = "<ul><li>" + _("Create an incoming stock transaction for the Item.") + "</li>"
		sub_solutions += "<li>" + _("Mention Valuation Rate in the Item master.") + "</li></ul>"
		msg = message + solutions + sub_solutions + "</li>"

		frappe.throw(msg=msg, title=_("Valuation Rate Missing"))

	return valuation_rate


def get_batch_valuation_rate(item_code, warehouse, voucher_type, voucher_no, batch_no, posting_date_condition=None):
	if not posting_date_condition:
		posting_date_condition = ""

	last_batch_valuation_rate = frappe.db.sql(f"""
		select batch_valuation_rate
		from `tabStock Ledger Entry`
		where
			item_code = %s
			AND warehouse = %s
			AND batch_no = %s
			AND batch_valuation_rate >= 0
			AND is_processed = 1
			AND NOT (voucher_no = %s AND voucher_type = %s)
			{posting_date_condition}
		order by posting_date desc, posting_time desc, creation desc
		limit 1
	""", (item_code, warehouse, batch_no, voucher_no, voucher_type))

	if not last_batch_valuation_rate:
		last_batch_valuation_rate = frappe.db.sql(f"""
			select batch_valuation_rate
			from `tabStock Ledger Entry`
			where
				item_code = %s
				AND batch_no = %s
				AND batch_valuation_rate > 0
				AND is_processed = 1
				AND NOT (voucher_no = %s AND voucher_type = %s)
				{posting_date_condition}
			order by posting_date desc, posting_time desc, creation desc
			limit 1
		""", (item_code, batch_no, voucher_no, voucher_type))

	return last_batch_valuation_rate
