# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

# For license information, please see license.txt

import frappe
from frappe import _
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.model.document import Document
from frappe.utils import cint


class HRSettings(Document):
	def validate(self):
		self.set_naming_series()
		self.validate_password_policy()
		self.validate_default_expense_claim_type()

	def set_naming_series(self):
		from erpnext.utilities.naming import set_by_naming_series
		set_by_naming_series("Employee", "employee_number",
			self.get("emp_created_by") == "Naming Series", hide_name_field=True)

	def validate_password_policy(self):
		if self.email_salary_slip_to_employee and self.encrypt_salary_slips_in_emails:
			if not self.password_policy:
				frappe.throw(_("Password policy for Salary Slips is not set"))

	def validate_default_expense_claim_type(self):
		if not self.enable_employee_reimbursement:
			self.default_expense_claim_type = None
			return

		if self.default_expense_claim_type and not frappe.db.get_value(
			"Expense Claim Type", self.default_expense_claim_type, "requires_purchase_invoice",
		):
			frappe.throw(_("Default Expense Claim Type {0} must be marked as Requires Purchase Invoice").format(
				frappe.bold(self.default_expense_claim_type)))

	def on_update(self):
		self.toggle_rounded_total()
		frappe.clear_cache()

	def toggle_rounded_total(self):
		disable_rounded_total = cint(self.disable_rounded_total)
		make_property_setter("Salary Slip", "rounded_total", "hidden", disable_rounded_total, "Check")
		make_property_setter("Salary Slip", "rounded_total", "print_hide", disable_rounded_total, "Check")
