import frappe

from erpnext.patches.v15_0.remove_unused_regional_features import DOCTYPES


def execute():
	# Custom Fields on other DocTypes that link to the removed regional DocTypes, and the HSN/SAC fields copied from Item
	removed = {
		(d.dt, d.fieldname): d.name
		for d in frappe.get_all("Custom Field", filters={
			"fieldtype": ("in", ["Link", "Table", "Table MultiSelect"]),
			"options": ("in", DOCTYPES),
		}, fields=["name", "dt", "fieldname"])
	}
	removed.update({
		(d.dt, d.fieldname): d.name
		for d in frappe.get_all("Custom Field", filters={"fieldname": "gst_hsn_code"}, fields=["name", "dt", "fieldname"])
	})

	# Custom Fields that fetch through or from a removed field, repeated for fields fetching from those
	fetch_fields = frappe.get_all("Custom Field", filters={"fetch_from": ("like", "%.%")}, fields=["name", "dt", "fieldname", "fetch_from"])
	found = True
	while found:
		found = False
		for d in fetch_fields:
			if (d.dt, d.fieldname) in removed or not frappe.db.exists("DocType", d.dt):
				continue

			link_fieldname, source_fieldname = d.fetch_from.split(".", 1)
			link_field = frappe.get_meta(d.dt).get_field(link_fieldname)
			if (
				(d.dt, link_fieldname) in removed
				or (link_field and link_field.fieldtype == "Link" and (link_field.options, source_fieldname) in removed)
			):
				removed[d.dt, d.fieldname] = d.name
				found = True

	for name in removed.values():
		frappe.delete_doc("Custom Field", name, ignore_missing=True, force=True)
