# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class GSTSettings(Document):
	def onload(self):
		data = frappe._dict()
		data.total_addresses = frappe.db.sql('''select count(*) from tabAddress where country = "India"''')
		data.total_addresses_with_gstin = frappe.db.sql("""select distinct count(*)
			from tabAddress where country = "India" and ifnull(gstin, '')!='' """)
		self.set_onload("data", data)
