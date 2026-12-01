# Copyright (c) 2015, Frappe Technologies and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class PartyType(Document):
	pass


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_party_type(doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict | None):
	cond = ""
	values = {"txt": "%" + txt + "%", "start": start, "page_len": page_len}
	if filters and filters.get("account"):
		cond = "and account_type = %(account_type)s"
		values["account_type"] = frappe.db.get_value("Account", filters.get("account"), "account_type")

	return frappe.db.sql("""select name from `tabParty Type`
			where `{key}` LIKE %(txt)s {cond}
			order by name limit %(start)s, %(page_len)s"""
			.format(key=searchfield, cond=cond), values)
