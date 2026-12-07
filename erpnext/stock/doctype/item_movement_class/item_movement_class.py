# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class ItemMovementClass(Document):
	def on_trash(self):
		if self.is_system_generated:
			frappe.throw(_("Movement Class {0} is assigned by the system and can't be deleted")
				.format(frappe.bold(self.name)))
