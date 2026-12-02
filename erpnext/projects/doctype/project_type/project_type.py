# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import cint


class ProjectType(Document):
	pass


@frappe.whitelist()
def get_project_type_defaults(project_type: str | None):
	out = frappe._dict()
	if not project_type:
		return out

	doc = frappe.get_cached_doc("Project Type", project_type)

	defaults_fields = [
		"is_warranty_claim", "is_internal",
		"cash_billing", "has_stin",
	]

	for f in defaults_fields:
		if doc.get(f):
			out[f] = cint(doc.get(f) == "Yes")

	frappe.utils.call_hook_method("get_project_type_defaults", project_type, out)

	return out
