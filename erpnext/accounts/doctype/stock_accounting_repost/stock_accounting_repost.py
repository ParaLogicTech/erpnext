# Copyright (c) 2026, ParaLogic and contributors
# For license information, please see license.txt

"""After a stock transaction changes the stock value of more vouchers than the limit in Accounts Settings, their accounting
entries are updated in the background: one voucher at a time, committed after each. Those in a closed or frozen period are
adjusted together, by one Journal Entry.

Each record is a voucher still to be updated, and is deleted once it's done.
"""

from contextlib import contextmanager, suppress
from itertools import chain
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.model.document import Document, notify_doc_update
from frappe.permissions import get_allowed_docs_for_doctype, get_user_permissions
from frappe.utils import add_to_date, cint, cstr, formatdate, getdate, now, now_datetime, strip_html_tags
from frappe.utils.scheduler import is_scheduler_inactive
from frappe.utils.user import get_users_with_role
from rq.timeouts import JobTimeoutException

import erpnext
from erpnext.accounts.doctype.accounting_period.accounting_period import get_closed_accounting_period
from erpnext.accounts.doctype.gl_entry.gl_entry import is_frozen_for_user, is_in_frozen_period
from erpnext.accounts.general_ledger import StockAccountInvalidTransaction
from erpnext.accounts.stock_accounting_adjustment import (
	ADJUSTABLE_STOCK_VOUCHER_TYPES,
	can_post_stock_accounting_adjustment,
	get_stock_accounting_adjustment_role,
	get_stock_accounting_adjustment_rows,
	is_stock_accounting_adjustment_allowed,
)

MAX_ATTEMPTS = 3
OVERDUE_AFTER_HOURS = 1
RESUME_AFTER_MINUTES = 10
JOB_TIMEOUT = 3600
LOCK_WAIT_TIMEOUT = 2

BUSY_ERRORS = (frappe.QueryDeadlockError, frappe.QueryTimeoutError)
# not caused by the voucher
JOB_ERRORS = (*BUSY_ERRORS, JobTimeoutException)

exclude_from_linked_with = True


class StockAccountingRepost(Document):
	pass


def is_over_stock_accounting_repost_limit(vouchers):
	# without background jobs, they would wait forever
	if frappe.flags.in_migrate or frappe.flags.in_patch or frappe.flags.in_install or is_scheduler_inactive(verbose=False):
		return False

	limit = cint(frappe.db.get_single_value("Accounts Settings", "stock_accounting_repost_limit", cache=True))
	return bool(limit) and len(vouchers) > limit


def add_stock_accounting_reposts(vouchers, source, adjustment_args=None, revalued_receipts=None):
	"""Vouchers that prevent the transaction are still checked at once, and the receipts it revalues updated"""
	from erpnext.controllers.stock_controller import update_gl_entries_for_stock_voucher

	revalued_receipts = revalued_receipts or []
	details = get_voucher_details(vouchers)
	adjusted_by_source = get_vouchers_adjusted_by_source(vouchers, adjustment_args)

	vouchers_to_check = []
	receipts_to_update = []
	waiting_vouchers = []
	vouchers_to_adjust = set(adjusted_by_source)
	for voucher in vouchers:
		d = details[voucher]
		if not cint(erpnext.is_perpetual_inventory_enabled(d.company)):
			continue

		if is_blocked(voucher[0], d.company, d.posting_date):
			if can_be_adjusted(voucher, d.company, adjustment_args):
				waiting_vouchers.append(voucher)
				vouchers_to_adjust.add(voucher)
			else:
				vouchers_to_check.append(voucher)
		elif voucher in revalued_receipts and voucher not in adjusted_by_source:
			receipts_to_update.append(voucher)
		else:
			waiting_vouchers.append(voucher)

	adjustable = [d for d in vouchers_to_check if is_adjustable_type(d, adjustment_args)]
	not_adjustable = [d for d in vouchers_to_check if d not in adjustable]
	# without adjustment_args, the message doesn't suggest a Journal Entry
	update_gl_entries_for_stock_voucher(not_adjustable, revalued_receipts=revalued_receipts, stop_when_refused=True)
	update_gl_entries_for_stock_voucher(adjustable, adjustment_args=adjustment_args,
		revalued_receipts=revalued_receipts, stop_when_refused=True)

	update_gl_entries_for_stock_voucher(receipts_to_update, adjustment_args=adjustment_args,
		revalued_receipts=revalued_receipts)

	if waiting_vouchers:
		insert_stock_accounting_reposts(waiting_vouchers, details, source, adjustment_args, vouchers_to_adjust)
		enqueue_stock_accounting_repost(*source, frappe.session.user)
		count_label = get_voucher_count_label(len(waiting_vouchers))
		frappe.msgprint(_("Accounting entries of {0} are being updated in the background").format(count_label), alert=True)


def get_voucher_details(vouchers):
	voucher_nos = {}
	for voucher_type, voucher_no in vouchers:
		voucher_nos.setdefault(voucher_type, []).append(voucher_no)

	fields = ["name", "company", "posting_date"]
	details = {}
	for voucher_type, names in voucher_nos.items():
		for d in frappe.get_all(voucher_type, filters={"name": ["in", names]}, fields=fields):
			details[voucher_type, d.name] = d

		for name in names:
			if (voucher_type, name) in details:
				continue

			# submitted by someone else meanwhile: only a locking read finds it
			d = frappe.db.get_value(voucher_type, name, fields, as_dict=True, for_update=True)
			details[voucher_type, name] = d

	return details


def get_vouchers_adjusted_by_source(vouchers, adjustment_args):
	"""Cancelling it undoes its adjustments by another Journal Entry, also if the vouchers' period is open again"""
	if not adjustment_args or not adjustment_args.is_cancelled:
		return set()

	source = (adjustment_args.source_type, adjustment_args.source)
	adjusted_by_source = set()
	for voucher, adjustments in get_stock_accounting_adjustment_rows(vouchers).items():
		for d in adjustments:
			if (d.stock_adjustment_source_type, d.stock_adjustment_source) == source:
				adjusted_by_source.add(voucher)

	return adjusted_by_source


def is_blocked(voucher_type, company, posting_date):
	if get_closed_accounting_period(company, posting_date, voucher_type):
		return True

	return is_frozen_for_user(company, posting_date)


def can_be_adjusted(voucher, company, adjustment_args):
	return (
		is_adjustable_type(voucher, adjustment_args)
		and bool(adjustment_args.posting_date)
		and is_stock_accounting_adjustment_allowed()
		and can_post_stock_accounting_adjustment(company, adjustment_args)
	)


def is_adjustable_type(voucher, adjustment_args):
	if not adjustment_args:
		return False

	voucher_type, voucher_no = voucher
	if adjustment_args.all_stock_vouchers:
		return voucher_type in ADJUSTABLE_STOCK_VOUCHER_TYPES

	if voucher_type != "Sales Invoice":
		return False

	update_stock = frappe.db.get_value("Sales Invoice", voucher_no, "update_stock", cache=True)
	return not update_stock


def insert_stock_accounting_reposts(vouchers, details, source, adjustment_args, vouchers_to_adjust):
	source_type, source_name = source
	user = frappe.session.user
	creation = now()

	rows = []
	for voucher in vouchers:
		voucher_type, voucher_no = voucher
		voucher_details = details[voucher]
		adjustment_posting_date = adjustment_args.posting_date if voucher in vouchers_to_adjust else None
		rows.append({
			"name": frappe.generate_hash(length=10),
			"owner": user,
			"modified_by": user,
			"creation": creation,
			"modified": creation,
			"status": "Waiting",
			"voucher_type": voucher_type,
			"voucher_no": voucher_no,
			"company": voucher_details.company,
			"posting_date": voucher_details.posting_date,
			"source_type": source_type,
			"source": source_name,
			"adjustment_posting_date": adjustment_posting_date,
		})

	fields = list(rows[0])
	values = [tuple(row.values()) for row in rows]
	frappe.db.bulk_insert("Stock Accounting Repost", fields, values)


def enqueue_stock_accounting_repost(source_type, source, repost_user, **kwargs):
	frappe.enqueue(repost_waiting_vouchers, queue="long", timeout=JOB_TIMEOUT, enqueue_after_commit=True,
		source_type=source_type, source=source, repost_user=repost_user, **kwargs)


def resume_stock_accounting_reposts():
	"""Scheduled: vouchers that were busy, or whose job was stopped"""
	modified_before = add_to_date(now_datetime(), minutes=-RESUME_AFTER_MINUTES)
	sources = frappe.db.sql("""
		select source_type, source, owner
		from `tabStock Accounting Repost`
		where notified = 0
		group by source_type, source, owner
		having max(modified) < %s
	""", [modified_before], as_dict=True)

	for d in sources:
		job_id = f"stock_accounting_repost::{d.source_type}::{d.source}::{d.owner}"
		enqueue_stock_accounting_repost(d.source_type, d.source, d.owner, deduplicate=True, job_id=job_id)


def repost_waiting_vouchers(source_type, source, repost_user):
	"""Background job. Commits after each voucher"""
	# whose roles were checked when it was submitted. The scheduled run starts it as Administrator
	frappe.set_user(repost_user)  # nosemgrep

	reposts = get_waiting_reposts(source_type, source, repost_user)
	if reposts:
		update_waiting_reposts(reposts, source_type, source)

	notify_failed_reposts(source_type, source, repost_user)
	if reposts:
		show_updated_message(reposts, source_type, source, repost_user)
		notify_updated_documents(reposts, source_type, source)


def update_waiting_reposts(reposts, source_type, source):
	adjustment_args, revalued_receipts = get_source_adjustment_args(source_type, source)
	vouchers = [(d.voucher_type, d.voucher_no) for d in reposts]
	adjusted_by_source = get_vouchers_adjusted_by_source(vouchers, adjustment_args)

	# names of the records of each voucher
	vouchers_to_adjust = {}
	vouchers_to_repost = {}
	for d in reposts:
		voucher = (d.voucher_type, d.voucher_no)
		if voucher in adjusted_by_source or is_blocked(d.voucher_type, d.company, d.posting_date):
			vouchers_to_adjust.setdefault(voucher, []).append(d.name)
		else:
			vouchers_to_repost.setdefault(voucher, []).append(d.name)

	one_by_one = [{voucher: names} for voucher, names in vouchers_to_repost.items()]
	with short_lock_wait_timeout():
		busy = repost_batches(one_by_one, adjustment_args, revalued_receipts)
		repost_batches(busy, adjustment_args, revalued_receipts)

	# the normal timeout, as trying again would repeat the work for all of them
	if vouchers_to_adjust:
		# it can be cancelled meanwhile
		adjustment_args, revalued_receipts = get_source_adjustment_args(source_type, source)
		busy = repost_batches([vouchers_to_adjust], adjustment_args, revalued_receipts)
		repost_batches(busy, adjustment_args, revalued_receipts)


def get_waiting_reposts(source_type, source, repost_user):
	# one that stopped the job goes last
	return frappe.get_all("Stock Accounting Repost", filters={
		"status": "Waiting",
		"source_type": source_type,
		"source": source,
		"owner": repost_user,
	}, fields=["name", "voucher_type", "voucher_no", "company", "posting_date", "retried_by"],
		order_by="attempts, posting_date, voucher_no")


def get_source_adjustment_args(source_type, source):
	"""The same as when it was submitted or cancelled"""
	from erpnext.controllers.stock_controller import get_adjustment_args_for_revalued_receipts

	# a cancelled one can be deleted
	if not frappe.db.exists(source_type, source):
		return None, []

	doc = frappe.get_doc(source_type, source)
	if hasattr(doc, "get_receipts_to_revalue"):
		receipts = list(doc.get_receipts_to_revalue())
		if receipts:
			receipt_docs = [frappe.get_doc(*d) for d in receipts]
			return get_adjustment_args_for_revalued_receipts(receipt_docs, doc), receipts

	if hasattr(doc, "get_stock_accounting_adjustment_args"):
		return doc.get_stock_accounting_adjustment_args(), []

	return None, []


@contextmanager
def short_lock_wait_timeout():
	"""Others aren't kept waiting by a job that itself waits"""
	previous_timeout = frappe.db.sql("select @@session.innodb_lock_wait_timeout")[0][0]
	frappe.db.sql("set session innodb_lock_wait_timeout = %s", [LOCK_WAIT_TIMEOUT])
	try:
		yield
	finally:
		frappe.db.sql("set session innodb_lock_wait_timeout = %s", [previous_timeout])


def repost_batches(batches, adjustment_args, revalued_receipts):
	"""Each in its own transaction. Returns those that were busy"""
	busy = []
	for batch in batches:
		frappe.clear_messages()
		names = list(chain.from_iterable(batch.values()))
		try:
			if add_attempt(names) > MAX_ATTEMPTS:
				set_failed(names, _("The background job stopped {0} times while updating it").format(MAX_ATTEMPTS))
			else:
				repost_or_fail(batch, names, adjustment_args, revalued_receipts)
			frappe.db.commit()
		except BUSY_ERRORS:
			frappe.db.rollback()
			reset_attempts(names)
			busy.append(batch)

	return busy


def add_attempt(names):
	"""Committed first, to know which voucher stopped the job"""
	frappe.db.sql("""
		update `tabStock Accounting Repost`
		set attempts = attempts + 1, modified = %s
		where name in %s
	""", [now(), names])
	attempts = frappe.db.sql("select max(attempts) from `tabStock Accounting Repost` where name in %s", [names])[0][0]
	# stays if the job is stopped
	frappe.db.commit()  # nosemgrep
	return cint(attempts)


def reset_attempts(names):
	# another job can be updating the same voucher
	with suppress(*BUSY_ERRORS):
		frappe.db.sql("update `tabStock Accounting Repost` set attempts = 0 where name in %s", [names])
	# frees its locks before the next voucher
	frappe.db.commit()  # nosemgrep


def repost_or_fail(batch, names, adjustment_args, revalued_receipts):
	try:
		repost_vouchers(batch, adjustment_args, revalued_receipts)
	except JOB_ERRORS:
		raise
	except Exception as e:
		frappe.db.rollback()
		log_unexpected_error(e)
		set_failed(names, get_error_message(e))


def log_unexpected_error(error):
	if not isinstance(error, frappe.ValidationError):
		frappe.log_error(title=_("Stock Accounting Repost failed"))


def repost_vouchers(batch, adjustment_args, revalued_receipts):
	from erpnext.controllers.stock_controller import get_voucherwise_gl_entries, update_gl_entries_for_stock_voucher
	from erpnext.stock.stock_ledger import lock_stock_ledger_entries

	# before any other read, to see what others saved until now, and in the same order in every job
	submitted_vouchers = []
	for voucher in sorted(batch):
		docstatus = frappe.db.get_value(*voucher, "docstatus", for_update=True)
		if docstatus == 1:
			submitted_vouchers.append(voucher)

	# before the accounts, like transactions do, or both can wait for each other
	lock_stock_ledger_entries(submitted_vouchers)
	# locked by transactions that are still posting their adjustments
	get_voucherwise_gl_entries(submitted_vouchers)

	# from any source. A record added after this is for a later change, and stays
	names = get_repost_names(batch)
	submitted_vouchers = [d for d in submitted_vouchers if names.get(d)]

	refused_vouchers = {}
	update_gl_entries_for_stock_voucher(submitted_vouchers, adjustment_args=adjustment_args,
		revalued_receipts=revalued_receipts, refused_vouchers=refused_vouchers)

	for voucher, error in refused_vouchers.items():
		if error:
			message = get_error_message(error)
		else:
			message = _("It's in a closed or frozen period, and its difference can't be posted by the transaction's Journal Entry")
		set_failed(batch[voucher], message)

	done = []
	for voucher, voucher_names in names.items():
		if voucher not in refused_vouchers:
			done.extend(voucher_names)
	if done:
		frappe.db.delete("Stock Accounting Repost", {"name": ["in", done]})


def get_repost_names(vouchers):
	voucher_nos = [voucher_no for _voucher_type, voucher_no in vouchers]
	reposts = frappe.get_all("Stock Accounting Repost", filters={
		"voucher_no": ["in", voucher_nos],
	}, fields=["name", "voucher_type", "voucher_no"])

	names = {}
	for d in reposts:
		voucher = (d.voucher_type, d.voucher_no)
		if voucher in vouchers:
			names.setdefault(voucher, []).append(d.name)
	return names


def set_failed(names, error):
	frappe.db.sql("""
		update `tabStock Accounting Repost`
		set status = 'Failed', error = %s, notified = 0, modified = %s
		where name in %s
	""", [error, now(), names])


def delete_failed_stock_accounting_reposts(vouchers):
	"""Once their accounting entries are right, or they are cancelled"""
	voucher_nos = [voucher_no for _voucher_type, voucher_no in vouchers]
	if not voucher_nos:
		return

	reposts = frappe.get_all("Stock Accounting Repost", filters={
		"status": "Failed",
		"voucher_no": ["in", voucher_nos],
	}, fields=["name", "voucher_type", "voucher_no"])

	names = [d.name for d in reposts if (d.voucher_type, d.voucher_no) in vouchers]
	# by name, to lock nothing when there are none
	if names:
		frappe.db.delete("Stock Accounting Repost", {"name": ["in", names], "status": "Failed"})


def get_error_message(error):
	return strip_html_tags(cstr(error)).strip() or type(error).__name__


def notify_failed_reposts(source_type, source, repost_user):
	"""Once for all that failed since the last time, also in a job that was stopped"""
	reposts = frappe.get_all("Stock Accounting Repost", filters={
		"status": "Failed",
		"notified": 0,
		"source_type": source_type,
		"source": source,
		"owner": repost_user,
	}, fields=["name", "voucher_type", "voucher_no", "company", "retried_by"])
	if not reposts:
		return

	# not those retried meanwhile
	frappe.db.sql("""
		update `tabStock Accounting Repost`
		set notified = 1
		where name in %s and status = 'Failed'
	""", [[d.name for d in reposts]])

	failed_reposts = {}
	for d in reposts:
		failed_reposts.setdefault(d.retried_by, []).append(d)

	for retried_by, user_reposts in failed_reposts.items():
		if retried_by:
			users = {retried_by}
		else:
			companies = {d.company for d in user_reposts}
			users = {repost_user, *get_users_to_notify(companies)}

		vouchers = {(d.voucher_type, d.voucher_no) for d in user_reposts}
		create_failure_notification(users, len(vouchers), source_type, source)

	# at the end of the job, so that it isn't sent twice
	frappe.db.commit()  # nosemgrep


def get_users_to_notify(companies):
	role = get_stock_accounting_adjustment_role() or "Accounts Manager"
	return [d for d in get_users_with_role(role) if has_access_to_any_company(d, companies)]


def has_access_to_any_company(user, companies):
	company_permissions = get_user_permissions(user).get("Company", [])
	allowed_companies = get_allowed_docs_for_doctype(company_permissions, "Stock Accounting Repost")
	return not allowed_companies or bool(companies.intersection(allowed_companies))


def create_failure_notification(users, no_of_vouchers, source_type, source):
	from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification

	count_label = frappe.bold(get_voucher_count_label(no_of_vouchers))
	subject = _("Accounting entries of {0} could not be updated after {1} {2}").format(
		count_label, _(source_type), frappe.bold(source))

	users_with_list = {d for d in users if frappe.has_permission("Stock Accounting Repost", "read", user=d)}
	# the others are sent to the transaction
	for recipients, link in ((users_with_list, get_repost_list_route(source=source)), (users - users_with_list, None)):
		if not recipients:
			continue

		# Administrator's name isn't an email
		emails = frappe.get_all("User", filters={"name": ["in", list(recipients)]}, pluck="email")
		enqueue_create_notification(emails, {
			"type": "Alert",
			"document_type": source_type,
			"document_name": source,
			"subject": subject,
			"link": link,
			"from_user": "Administrator",
		})


def show_updated_message(reposts, source_type, source, repost_user):
	names = [d.name for d in reposts]
	remaining = frappe.get_all("Stock Accounting Repost", filters={"name": ["in", names]}, pluck="name")

	updated_vouchers = {}
	for d in reposts:
		if d.name in remaining:
			continue

		user = d.retried_by or repost_user
		updated_vouchers.setdefault(user, set()).add((d.voucher_type, d.voucher_no))

	for user, vouchers in updated_vouchers.items():
		count_label = frappe.bold(get_voucher_count_label(len(vouchers)))
		message = _("Accounting entries of {0} were updated after {1} {2}").format(
			count_label, _(source_type), frappe.bold(source))
		frappe.publish_realtime("msgprint", {
			"message": message,
			"alert": True,
			"indicator": "green",
		}, user=user, after_commit=True)


def get_voucher_count_label(count):
	return _("1 voucher") if count == 1 else _("{0} vouchers").format(count)


def notify_updated_documents(reposts, source_type, source):
	"""Reloads their open forms"""
	names = [d.name for d in reposts]
	remaining = frappe.get_all("Stock Accounting Repost", filters={"name": ["in", names]}, pluck="name")
	for name in names:
		if name in remaining:
			notify_doc_update("Stock Accounting Repost", name, now_datetime())
		else:
			# only removed from lists, as an open form can't reload a deleted record
			frappe.publish_realtime("list_update", {
				"doctype": "Stock Accounting Repost",
				"name": name,
				"user": frappe.session.user,
			}, doctype="Stock Accounting Repost", after_commit=True)

	transactions = {(d.voucher_type, d.voucher_no) for d in reposts}
	transactions.add((source_type, source))
	for doctype, name in transactions:
		# open lists would show old vouchers
		notify_doc_update(doctype, name, now_datetime(), notify_list=False)


def get_repost_list_route(**filters):
	return "/app/stock-accounting-repost?" + urlencode(filters)


def get_repost_list_link(**filters):
	return f'<a href="{get_repost_list_route(**filters)}">{_("Stock Accounting Repost")}</a>'


def get_stock_accounting_repost_status(source_type, source):
	"""Shown on the transaction's form"""
	overdue_before = add_to_date(now_datetime(), hours=-OVERDUE_AFTER_HOURS)
	# a voucher is there twice if the transaction was cancelled while it was waiting
	status = frappe.db.sql("""
		select count(distinct if(status = 'Waiting', voucher_type, null), voucher_no) as waiting,
			count(distinct if(status = 'Failed', voucher_type, null), voucher_no) as failed,
			count(distinct if(status = 'Waiting' and creation < %s, voucher_type, null), voucher_no) as overdue
		from `tabStock Accounting Repost`
		where source_type = %s and source = %s
	""", [overdue_before, source_type, source], as_dict=True)[0]
	return dict(status) if status.waiting or status.failed else None


def get_voucher_stock_accounting_repost_status(voucher_type, voucher_no):
	repost = frappe.db.get_value("Stock Accounting Repost", {
		"voucher_type": voucher_type,
		"voucher_no": voucher_no,
	}, ["status", "creation", "source_type", "source", "error"], as_dict=True, order_by="status, creation")
	if not repost:
		return None

	overdue_before = add_to_date(now_datetime(), hours=-OVERDUE_AFTER_HOURS)
	status = {
		"failed": repost.status == "Failed",
		"overdue": repost.status == "Waiting" and repost.creation < overdue_before,
	}
	if frappe.has_permission("Stock Accounting Repost", "read"):
		status.update({"source_type": repost.source_type, "source": repost.source, "error": repost.error})
	return status


def validate_no_stock_accounting_reposts(company, to_date, from_date=None, voucher_types=None):
	"""Before accounts are closed or frozen: they still have the old cost"""
	conditions = ["company = %(company)s"]
	date_condition = "{0} <= %(to_date)s" + (" and {0} >= %(from_date)s" if from_date else "")
	voucher_condition = date_condition.format("posting_date")
	if voucher_types is not None:
		voucher_condition += " and voucher_type in %(voucher_types)s"

	# the date of their Journal Entry
	adjustment_condition = date_condition.format("adjustment_posting_date")
	if voucher_types is not None and "Journal Entry" not in voucher_types:
		adjustment_condition = "1 = 0"

	conditions.append(f"(({voucher_condition}) or ({adjustment_condition}))")
	count = frappe.db.sql(f"""
		select count(distinct voucher_type, voucher_no)
		from `tabStock Accounting Repost`
		where {" and ".join(conditions)}
	""", {
		"company": company,
		"from_date": from_date,
		"to_date": to_date,
		"voucher_types": voucher_types or [""],
	})[0][0]
	if count:
		link = get_repost_list_link(company=company)
		count_label = frappe.bold(get_voucher_count_label(count))
		frappe.throw(_("Accounting entries of {0} up to {1} are still to be updated after a stock transaction. Try again once they are done, or see {2} for those that failed.").format(
			count_label, frappe.bold(formatdate(to_date)), link))


def validate_no_waiting_stock_accounting_reposts(company):
	if not frappe.db.exists("Stock Accounting Repost", {"company": company, "status": "Waiting"}):
		return

	link = get_repost_list_link(company=company, status="Waiting")
	frappe.throw(_("Accounting entries of stock transactions are being updated in the background. Please try again once they are done, see {0}.").format(link),
		exc=StockAccountInvalidTransaction)


def validate_no_waiting_stock_accounting_adjustments(source_type, source):
	"""Before the transaction is deleted: its Journal Entry needs its date"""
	count = frappe.db.sql("""
		select count(distinct voucher_type, voucher_no)
		from `tabStock Accounting Repost`
		where source_type = %s and source = %s and adjustment_posting_date is not null
	""", [source_type, source])[0][0]
	if not count:
		return

	link = get_repost_list_link(source=source)
	count_label = frappe.bold(get_voucher_count_label(count))
	frappe.throw(_("{0} can't be deleted while the accounting entries of {1} are still to be adjusted by a Journal Entry. Try again once they are done, or see {2} for those that failed.").format(
		frappe.bold(source), count_label, link), exc=frappe.LinkExistsError)


@frappe.whitelist(methods=["POST"])
def retry_for_form(names: str | list):
	"""Runs as the user who submitted the transaction, so it needs no other permission"""
	frappe.has_permission("Stock Accounting Repost", "read", throw=True)

	reposts = frappe.get_list("Stock Accounting Repost", filters={
		"name": ["in", frappe.parse_json(names)],
	}, fields=["name", "status", "creation", "voucher_type", "voucher_no", "source_type", "source", "owner"])
	# their job can be lost while the scheduler is off
	overdue_before = add_to_date(now_datetime(), hours=-OVERDUE_AFTER_HOURS)
	reposts = [d for d in reposts if d.status == "Failed" or d.creation < overdue_before]
	if not reposts:
		frappe.throw(_("Please select vouchers that failed or are overdue"))

	names_to_retry = [d.name for d in reposts]
	# retried_by depends on the old value of notified
	frappe.db.sql("""
		update `tabStock Accounting Repost`
		set retried_by = if(notified = 1 or ifnull(retried_by, '') != '', %s, null),
			status = 'Waiting', attempts = 0, notified = 0, error = null, modified = %s
		where name in %s
	""", [frappe.session.user, now(), names_to_retry])

	sources = {(d.source_type, d.source, d.owner) for d in reposts}
	for source_type, source, repost_user in sources:
		enqueue_stock_accounting_repost(source_type, source, repost_user)
	vouchers = {(d.voucher_type, d.voucher_no) for d in reposts}
	count_label = get_voucher_count_label(len(vouchers))
	frappe.msgprint(_("{0} will be tried again in the background").format(count_label), alert=True)


@frappe.whitelist(methods=["POST"])
def dismiss_for_form(name: str, reason: str):
	"""Its accounting entries keep the old cost. Only where the cause can't be fixed, or closing would be refused forever"""
	doc = frappe.get_doc("Stock Accounting Repost", name)
	doc.check_permission("read")
	settings_label = frappe.bold(_("Accounts Settings"))
	if not get_stock_accounting_adjustment_role():
		frappe.throw(_("Please set the role allowed to post Stock Accounting Adjustments in {0}").format(settings_label),
			exc=frappe.PermissionError)
	if not is_stock_accounting_adjustment_allowed():
		frappe.throw(_("You need the role set in {0} to post Stock Accounting Adjustments").format(settings_label),
			exc=frappe.PermissionError)

	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Please enter a reason"), exc=frappe.MandatoryError)
	if doc.status != "Failed":
		frappe.throw(_("Only failed ones can be dismissed"))

	is_closed = get_closed_accounting_period(doc.company, getdate(doc.posting_date), doc.voucher_type)
	is_frozen = is_in_frozen_period(doc.company, doc.posting_date)
	if not is_closed and not is_frozen:
		frappe.throw(_("Only vouchers in a closed or frozen period can be dismissed. Fix the error, then try again."))

	frappe.db.delete("Stock Accounting Repost", {
		"voucher_type": doc.voucher_type,
		"voucher_no": doc.voucher_no,
		"status": "Failed",
	})

	comment = _("Dismissed the failed update of its accounting entries after {0} {1}. Reason: {2}").format(
		_(doc.source_type), frappe.bold(doc.source), frappe.utils.escape_html(reason))
	voucher = frappe.get_doc(doc.voucher_type, doc.voucher_no)
	voucher.add_comment("Label", comment)
