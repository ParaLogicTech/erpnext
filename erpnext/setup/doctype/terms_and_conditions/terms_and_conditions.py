# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json

import frappe
from frappe import _, throw
from frappe.model.document import Document
from frappe.utils import cint
from frappe.utils.jinja import validate_template


class TermsandConditions(Document):
	def validate(self):
		if self.terms:
			validate_template(self.terms)
		if not cint(self.buying) and not cint(self.selling) and not cint(self.hr) and not cint(self.disabled):
			throw(_("At least one of the Applicable Modules should be selected"))


@frappe.whitelist()
def get_terms_and_conditions(template_name: str, doc: str | dict):
	if isinstance(doc, str):
		doc = json.loads(doc)

	terms_and_conditions = frappe.get_cached_doc("Terms and Conditions", template_name)

	controller = frappe.get_doc(doc)
	context = doc
	context["doc"] = controller

	if terms_and_conditions.terms:
		return frappe.render_template(terms_and_conditions.terms, context)
