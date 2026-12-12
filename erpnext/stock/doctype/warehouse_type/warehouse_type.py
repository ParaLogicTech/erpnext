# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class WarehouseType(Document):
	def on_update(self):
		frappe.db.set_value("Warehouse", {"warehouse_type": self.name}, "stock_type", self.stock_type, update_modified=False)
