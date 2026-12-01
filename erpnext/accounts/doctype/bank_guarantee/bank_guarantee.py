# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class BankGuarantee(Document):
	def validate(self):
		if not (self.customer or self.supplier):
			frappe.throw(_("Select the customer or supplier."))

	def on_submit(self):
		if not self.bank_guarantee_number:
			frappe.throw(_("Enter the Bank Guarantee Number before submittting."))
		if not self.name_of_beneficiary:
			frappe.throw(_("Enter the name of the Beneficiary before submittting."))
		if not self.bank:
			frappe.throw(_("Enter the name of the bank or lending institution before submittting."))


@frappe.whitelist()
def get_vouchar_detials(column_list: str | list, doctype: str, docname: str):
	if doctype not in ["Sales Order", "Purchase Order"]:
		frappe.throw(_("Reference Document Type must be Sales Order or Purchase Order"))

	frappe.has_permission(doctype, "read", docname, throw=True)
	return frappe.db.get_value(doctype, docname, frappe.parse_json(column_list), as_dict=1)
