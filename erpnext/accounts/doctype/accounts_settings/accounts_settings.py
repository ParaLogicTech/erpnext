# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

# For license information, please see license.txt

import frappe
from frappe import _
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.model.document import Document
from frappe.utils import cint, cstr

from erpnext.setup.utils import get_exchange_rate_providers


class AccountsSettings(Document):
	def onload(self):
		self.set_onload("exchange_rate_providers", get_exchange_rate_providers())

	def on_update(self):
		frappe.clear_cache()

	def validate(self):
		frappe.db.set_default("add_taxes_from_item_tax_template",
			self.get("add_taxes_from_item_tax_template", 0))

		self.validate_freezing_roles_change()
		self.validate_stale_days()
		self.enable_payment_schedule_in_print()

	def validate_freezing_roles_change(self):
		# Accounts Managers can edit these settings, and could allow themselves
		if "System Manager" in frappe.get_roles():
			return

		previous = self.get_doc_before_save() or frappe._dict()
		for fieldname in ("role_allowed_to_freeze_accounts", "frozen_accounts_modifier"):
			if cstr(self.get(fieldname)) != cstr(previous.get(fieldname)):
				frappe.throw(_("Only System Managers can change {0}").format(
					frappe.bold(_(self.meta.get_label(fieldname))),
				), exc=frappe.PermissionError)

	def validate_stale_days(self):
		if not self.allow_stale and cint(self.stale_days) <= 0:
			frappe.msgprint(
				"Stale Days should start from 1.", title="Error", indicator="red",
				raise_exception=1)

	def enable_payment_schedule_in_print(self):
		show_in_print = cint(self.show_payment_schedule_in_print)
		for doctype in ("Sales Order", "Sales Invoice", "Purchase Order", "Purchase Invoice"):
			make_property_setter(doctype, "due_date", "print_hide", show_in_print, "Check")
			make_property_setter(doctype, "payment_schedule", "print_hide", 0 if show_in_print else 1, "Check")
