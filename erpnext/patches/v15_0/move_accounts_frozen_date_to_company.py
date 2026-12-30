import json

import frappe
from frappe import _
from frappe.utils import get_datetime, getdate


def execute():
	# The date is gone from the DocType, but its value stays in tabSingles
	rows = frappe.db.sql("""
		select value
		from `tabSingles`
		where doctype = 'Accounts Settings' and field = 'acc_frozen_upto'
	""")
	# saving Accounts Settings after the move removes it
	if not rows:
		return

	# an emptied date can be stored as 0001-01-01, which getdate returns as None
	frozen_date = getdate(rows[0][0]) if rows[0][0] else None

	for company in frappe.get_all("Company", pluck="name"):
		frappe.db.set_value("Company", company, "accounts_frozen_till_date", frozen_date, update_modified=False)

	copy_history_to_companies()

	# they could change the date in Accounts Settings
	frappe.db.set_single_value("Accounts Settings", "role_allowed_to_freeze_accounts", "Accounts Manager")


def copy_history_to_companies():
	companies = frappe.get_all("Company", fields=["name", "creation"])
	versions = frappe.get_all("Version", filters={
		"ref_doctype": "Accounts Settings",
		"data": ["like", "%acc_frozen_upto%"],
	}, fields=["owner", "creation", "data"], order_by="creation")

	for version in versions:
		for fieldname, old_date, new_date in json.loads(version.data).get("changed") or []:
			if fieldname != "acc_frozen_upto":
				continue

			content = _("Changed Accounts Frozen Till Date from {0} to {1} for all companies, in Accounts Settings").format(
				frappe.bold(old_date or _("empty")),
				frappe.bold(new_date or _("empty")),
			)
			for company in companies:
				if get_datetime(company.creation) > get_datetime(version.creation):
					continue

				# without the notifications of insert
				frappe.get_doc({
					"doctype": "Comment",
					"comment_type": "Label",
					"comment_email": version.owner,
					"reference_doctype": "Company",
					"reference_name": company.name,
					"content": content,
					"owner": version.owner,
					"creation": version.creation,
					"modified": version.creation,
					"modified_by": version.owner,
				}).db_insert()
