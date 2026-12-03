import frappe
from frappe import _


class NamingSeriesNotSetError(frappe.ValidationError):
	pass


def set_by_naming_series(doctype, fieldname, naming_series, hide_name_field=True):
	from frappe.custom.doctype.property_setter.property_setter import make_property_setter

	if naming_series:
		meta = frappe.get_meta(doctype)
		if meta.get_field("naming_series") and not meta.get_field("naming_series").default:
			make_property_setter(doctype, "naming_series", "hidden", 0, "Check")

		make_property_setter(doctype, "naming_series", "reqd", 1, "Check")
		make_property_setter(doctype, fieldname, "depends_on", "", "Text")

		# set values for mandatory
		try:
			frappe.db.sql("""update `tab{doctype}` set naming_series={s} where
				ifnull(naming_series, '')=''""".format(doctype=doctype, s="%s"),
				get_default_naming_series(doctype))
		except NamingSeriesNotSetError:
			pass

		if hide_name_field:
			make_property_setter(doctype, fieldname, "reqd", 0, "Check")
			make_property_setter(doctype, fieldname, "hidden", 1, "Check")
	else:
		make_property_setter(doctype, "naming_series", "reqd", 0, "Check")
		make_property_setter(doctype, "naming_series", "hidden", 1, "Check")
		make_property_setter(doctype, fieldname, "depends_on", "eval:doc.__islocal", "Text")

		if hide_name_field:
			make_property_setter(doctype, fieldname, "hidden", 0, "Check")
			make_property_setter(doctype, fieldname, "reqd", 1, "Check")

			# set values for mandatory
			frappe.db.sql("""update `tab{doctype}` set `{fieldname}`=`name` where
				ifnull({fieldname}, '')=''""".format(doctype=doctype, fieldname=fieldname))


def get_default_naming_series(doctype):
	naming_series = frappe.get_meta(doctype).get_field("naming_series").options or ""
	naming_series = naming_series.split("\n")
	out = naming_series[0] or (naming_series[1] if len(naming_series) > 1 else None)

	if not out:
		frappe.throw(_("Please set Naming Series for {0} in Document Naming Settings").format(doctype),
			NamingSeriesNotSetError)
	else:
		return out
