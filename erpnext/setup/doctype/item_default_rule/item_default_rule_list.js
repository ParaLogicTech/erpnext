// Copyright (c) 2026, ParaLogic and contributors
// For license information, please see license.txt

// Here and not in the form script, which loads after the first new document is made
for (let fieldname of ["default_warehouse", "default_rejected_warehouse", "item_group"]) {
	frappe.meta.get_field("Item Default Rule", fieldname).no_default = true;
}
