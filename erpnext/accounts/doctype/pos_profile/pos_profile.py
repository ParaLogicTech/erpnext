# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _, msgprint
from frappe.desk.reportview import get_match_cond
from frappe.model.document import Document
from frappe.utils import getdate


class POSProfile(Document):
	def validate(self):
		self.validate_default_profile()
		set_account_for_mode_of_payment(self)
		self.validate_all_link_fields()
		self.check_default_payment()

	def validate_default_profile(self):
		for row in self.applicable_for_users:
			res = frappe.db.sql("""select pf.name
				from
					`tabPOS Profile User` pfu, `tabPOS Profile` pf
				where
					pf.name = pfu.parent and pfu.user = %s and pf.name != %s and pf.company = %s
					and pfu.default=1 and pf.disabled = 0""", (row.user, self.name, self.company))

			if row.default and res:
				msgprint(_("Already set default in pos profile {0} for user {1}, kindly disabled default")
					.format(res[0][0], row.user), raise_exception=1)
			elif not row.default and not res:
				msgprint(_("User {0} doesn't have any default POS Profile. Check Default at Row {1} for this User.")
					.format(row.user, row.idx))

	def validate_all_link_fields(self):
		accounts = {
			"Account": [self.income_account, self.expense_account],
			"Cost Center": [self.cost_center],
			"Warehouse": [self.warehouse],
		}

		for link_dt, dn_list in accounts.items():
			for link_dn in dn_list:
				if link_dn and not frappe.db.exists({"doctype": link_dt,
						"company": self.company, "name": link_dn}):
					frappe.throw(_("{0} does not belong to Company {1}").format(link_dn, self.company))

	def check_default_payment(self):
		if self.payments:
			default_mode_of_payment = [d.default for d in self.payments if d.default]
			if len(default_mode_of_payment) > 1:
				frappe.throw(_("Multiple default mode of payment is not allowed"))


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def pos_profile_query(doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None):
	filters = filters or {}

	user = filters.get("user") or frappe.session["user"]
	company = filters.get("company") or frappe.defaults.get_user_default("company")
	branch = filters.get("branch") or frappe.defaults.get_user_default("branch")

	mcond = get_match_cond("POS Profile").replace("%", "%%")
	args = {
		"user": user,
		"start": start,
		"company": company,
		"branch": branch,
		"page_len": page_len,
		"txt": "%%%s%%" % txt,
	}

	pos_profile = []

	if not pos_profile:
		branch_condition = ""
		if branch:
			branch_condition = " and branch = %(branch)s"

		pos_profile = frappe.db.sql(f"""
			select `tabPOS Profile`.name
			from `tabPOS Profile`
			inner join `tabPOS Profile User` on `tabPOS Profile User`.parent = `tabPOS Profile`.name
			where `tabPOS Profile User`.user = %(user)s
				and `tabPOS Profile`.company = %(company)s
				and (`tabPOS Profile`.name like %(txt)s)
				and `tabPOS Profile`.disabled = 0
				{mcond}
				{branch_condition}
			limit %(start)s, %(page_len)s
		""", args)

	if not pos_profile and branch and company:
		pos_profile = frappe.db.sql(f"""
			select `tabPOS Profile`.name
			from `tabPOS Profile`
			where
				`tabPOS Profile`.company = %(company)s
				and `tabPOS Profile`.branch = %(branch)s
				and `tabPOS Profile`.name like %(txt)s
				and `tabPOS Profile`.disabled = 0
				{mcond}
		""", args)

	if not pos_profile and company:
		pos_profile = frappe.db.sql(f"""
			select `tabPOS Profile`.name
			from `tabPOS Profile`
			where
				`tabPOS Profile`.company = %(company)s
				and ifnull(`tabPOS Profile`.branch, '') = ''
				and `tabPOS Profile`.name like %(txt)s
				and `tabPOS Profile`.disabled = 0
				{mcond}
		""", args)

	return pos_profile


def set_account_for_mode_of_payment(doc, force=False):
	from erpnext.accounts.doctype.mode_of_payment.mode_of_payment import get_mode_of_payment_account
	pos_profile = doc.get("pos_profile") if doc.doctype != "POS Profile" else None
	for data in doc.payments:
		if not data.account or force:
			data.account = get_mode_of_payment_account(
				data.mode_of_payment,
				doc.company,
				pos_profile=pos_profile,
				direction="incoming",
			)


@frappe.whitelist()
def get_pos_profile(company: str | None, branch: str | None = None, user: str | None = None):
	if not user:
		user = frappe.session.user

	pos_profile = None

	# User Specific
	if not pos_profile:
		branch_condition = ""
		if branch:
			branch_condition = " AND branch = %(branch)s"

		pos_profile = frappe.db.sql_list(f"""
			SELECT pf.name
			FROM `tabPOS Profile` pf
			INNER JOIN `tabPOS Profile User` pfu ON pf.name = pfu.parent
			WHERE pfu.user = %(user)s
				AND pfu.`default` = 1
				AND pf.company = %(company)s
				AND pf.disabled = 0
				{branch_condition}
		""", {
			"user": user, "company": company, "branch": branch,
		})
		pos_profile = pos_profile[0] if pos_profile else None

	# Branch Default
	if not pos_profile and branch and company:
		pos_profile = frappe.db.sql_list("""
			SELECT pf.name
			FROM `tabPOS Profile` pf
			WHERE pf.company = %(company)s AND pf.branch = %(branch)s AND pf.disabled = 0
		""", {
			"company": company, "branch": branch,
		})
		pos_profile = pos_profile[0] if len(pos_profile) == 1 else None

	# Company Default
	if not pos_profile and company:
		pos_profile = frappe.db.sql_list("""
			SELECT pf.name
			FROM `tabPOS Profile` pf
			WHERE pf.company = %(company)s AND ifnull(pf.branch, '') = '' AND pf.disabled = 0
		""", {
			"company": company,
		})
		pos_profile = pos_profile[0] if len(pos_profile) == 1 else None

	return pos_profile


@frappe.whitelist()
def cashiers_query(doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None):
	from frappe.core.doctype.user.user import user_query

	filters = filters or {}
	pos_profile = filters.pop("pos_profile", None)
	cashiers = get_cashiers(pos_profile)

	if not cashiers:
		return []

	filters["name"] = ["in", cashiers]

	return user_query(doctype, txt, searchfield, start, page_len, filters)


def get_cashiers(pos_profile=None):
	cashier_filters = {}
	if pos_profile:
		cashier_filters["parent"] = pos_profile

	cashiers = frappe.get_all(
		"POS Profile User",
		filters=cashier_filters,
		fields="distinct user as user",
		pluck="user",
	)

	return cashiers


def is_cashier(user=None):
	user = user or frappe.session.user

	return bool(frappe.db.sql("""
		select pf.name
		from `tabPOS Profile User` pfu
		inner join `tabPOS Profile` pf on pf.name = pfu.parent
		where pfu.user = %s and pfu.`default` = 1 and pf.disabled = 0
	""", user))


def check_is_pos_open(user, pos_profile, posting_date, throw=False):
	from erpnext.accounts.doctype.pos_opening_entry.pos_opening_entry import get_pos_opening_entry

	if not pos_profile or not user:
		return

	pos_opening_entry_mandatory = frappe.get_cached_value("POS Profile", pos_profile, "pos_opening_entry_mandatory")

	pos_opening = get_pos_opening_entry(user, pos_profile)
	if not pos_opening and pos_opening_entry_mandatory:
		message = pos_opening_mandatory_message(pos_profile, user)
		frappe.msgprint(message, raise_exception=throw)

	posting_date = getdate(posting_date)
	if posting_date > getdate():
		frappe.throw(_("Posting Date cannot be in the future for POS Entry"))

	if pos_opening:
		if posting_date < getdate(pos_opening.period_start_date):
			frappe.msgprint(_("Posting Date {0} cannot be before POS Opening Start Date {1}").format(
				frappe.bold(frappe.format(posting_date)),
				frappe.bold(frappe.format(getdate(pos_opening.period_start_date))),
			), raise_exception=throw)

		if pos_opening.is_backdated and pos_opening.period_end_date and posting_date > getdate(pos_opening.period_end_date):
			frappe.msgprint(_("Posting Date {0} cannot be after backdated POS Opening End Date {1}").format(
				frappe.bold(frappe.format(posting_date)),
				frappe.bold(frappe.format(getdate(pos_opening.period_end_date))),
			), raise_exception=throw)


def pos_opening_mandatory_message(pos_profile, cashier=None):
	message = _("POS Opening Entry is mandatory for POS Profile {0}{1}").format(
		frappe.bold(pos_profile),
		_(", Cashier {0}").format(frappe.bold(cashier)) if cashier else "",
	)
	message += "<br><br>" + "<a href='/app/pos-opening-entry/new-pos-opening-entry' target='_blank'>{0}</a>".format(
		_("Please create POS Opening Entry"),
	)
	return message


@frappe.whitelist()
def get_cash_denominations():
	settings = frappe.get_cached_doc("POS Settings", None)
	out = [{"denomination": d.denomination} for d in settings.cash_denominations if d.denomination]
	return out
