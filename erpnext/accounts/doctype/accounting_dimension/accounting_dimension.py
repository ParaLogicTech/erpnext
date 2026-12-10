# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json
import re

import frappe
from frappe import _, scrub
from frappe.custom.doctype.custom_field.custom_field import create_custom_field
from frappe.custom.doctype.property_setter.property_setter import delete_property_setter, make_property_setter
from frappe.model import core_doctypes_list
from frappe.model.document import Document
from frappe.utils import cstr


class AccountingDimension(Document):
	def before_insert(self):
		self.set_fieldname_and_label()

	def validate(self):
		if self.document_type in core_doctypes_list + ("Accounting Dimension", "Project",
				"Cost Center", "Accounting Dimension Detail"):

			msg = _("Not allowed to create accounting dimension for {0}").format(self.document_type)
			frappe.throw(msg)

		exists = frappe.db.get_value("Accounting Dimension", {"document_type": self.document_type}, ["name"])

		if exists and self.is_new():
			frappe.throw("Document Type already used as a dimension")

		self.validate_fieldname()

	def validate_fieldname(self):
		# The fieldname becomes a column in the accounting DocTypes and is used in their queries
		if not self.is_new() and not self.has_value_changed("fieldname"):
			return

		if not re.fullmatch(r"[a-z][a-z0-9_]*", self.fieldname or ""):
			frappe.throw(_("Fieldname {0} can only have lowercase letters, numbers and underscores, and must start with a letter").format(
				self.fieldname))

	def after_insert(self):
		if frappe.flags.in_test:
			make_dimension_in_accounting_doctypes(dimension_doc=self)
		else:
			frappe.enqueue(make_dimension_in_accounting_doctypes, dimension_doc=self)

	def on_update(self):
		frappe.cache.delete_key("bootinfo")
		clear_dimension_local_cache()

		if not self.flags.in_insert and self.has_value_changed("apply_user_permissions"):
			set_user_permissions_on_dimension_fields(self)

	def on_trash(self):
		frappe.cache.delete_key("bootinfo")
		clear_dimension_local_cache()

		if frappe.flags.in_test:
			delete_accounting_dimension(doc=self)
		else:
			frappe.enqueue(delete_accounting_dimension, doc=self)

	def set_fieldname_and_label(self):
		if not self.label:
			self.label = cstr(self.document_type)

		if not self.fieldname:
			self.fieldname = re.sub(r"[^a-z0-9_]", "", scrub(self.label))


def clear_dimension_local_cache():
	"""Dimensions and their mandatory checks are cached for the request, which may still use them after a change"""
	for namespace in ("accounting_dimensions", "get_checks_for_pl_and_bs_accounts"):
		frappe.local.cache.pop(namespace, None)


def make_dimension_in_accounting_doctypes(dimension_doc):
	doclist = get_doctypes_with_dimensions()
	dimension_count = len(get_accounting_dimensions(cache=False))
	count = 0

	for doctype in doclist:
		make_dimension_field_for_doctype(doctype, dimension_doc, dimension_count=dimension_count)
		count += 1

		frappe.publish_progress(count * 100 / len(doclist), title=_("Creating Dimensions..."))
		frappe.clear_cache(doctype=doctype)


def make_dimension_field_for_doctype(doctype, dimension_doc, dimension_count=None):
	if dimension_count is None:
		dimension_count = len(get_accounting_dimensions())

	if (dimension_count + 1) % 2 == 0:
		insert_after_field = "dimension_col_break"
	else:
		insert_after_field = "accounting_dimensions_section"

	df = {
		"fieldname": dimension_doc.fieldname,
		"label": dimension_doc.label,
		"fieldtype": "Link",
		"options": dimension_doc.document_type,
		"insert_after": insert_after_field,
		"ignore_user_permissions": 1,
		"owner": "Administrator",
	}

	if doctype == "Budget":
		add_dimension_to_budget_doctype(df, dimension_doc)
	elif not frappe.get_meta(doctype).has_field(dimension_doc.fieldname):
		create_custom_field(doctype, df, is_system_generated=False)
	else:
		return

	if dimension_doc.get("apply_user_permissions"):
		set_user_permissions_on_dimension_field(doctype, dimension_doc)


def add_dimension_to_budget_doctype(df, doc):
	df.update({
		"insert_after": "cost_center",
		"depends_on": "eval:doc.budget_against == '{0}'".format(doc.document_type),
	})

	create_custom_field("Budget", df, is_system_generated=False)

	property_setter = frappe.db.exists("Property Setter", "Budget-budget_against-options")

	if property_setter:
		property_setter_doc = frappe.get_doc("Property Setter", "Budget-budget_against-options")
		property_setter_doc.value = property_setter_doc.value + "\n" + doc.document_type
		property_setter_doc.save()

		frappe.clear_cache(doctype="Budget")
	else:
		frappe.get_doc({
			"doctype": "Property Setter",
			"doctype_or_field": "DocField",
			"doc_type": "Budget",
			"field_name": "budget_against",
			"property": "options",
			"property_type": "Text",
			"value": "\nCost Center\nProject\n" + doc.document_type,
		}).insert(ignore_permissions=True)


def delete_accounting_dimension(doc):
	doclist = get_doctypes_with_dimensions()

	frappe.db.sql("""
		DELETE FROM `tabCustom Field`
		WHERE fieldname = %s
		AND dt IN (%s)""" %			# nosec
		("%s", ", ".join(["%s"] * len(doclist))), tuple([doc.fieldname] + doclist))

	frappe.db.sql("""
		DELETE FROM `tabProperty Setter`
		WHERE field_name = %s
		AND doc_type IN (%s)""" %		# nosec
		("%s", ", ".join(["%s"] * len(doclist))), tuple([doc.fieldname] + doclist))

	budget_against_property = frappe.get_doc("Property Setter", "Budget-budget_against-options")
	value_list = budget_against_property.value.split("\n")[3:]

	if doc.document_type in value_list:
		value_list.remove(doc.document_type)

	budget_against_property.value = "\nCost Center\nProject\n" + "\n".join(value_list)
	budget_against_property.save()

	for doctype in doclist:
		frappe.clear_cache(doctype=doctype)


@frappe.whitelist(methods=["POST"])
def disable_dimension(doc: str):
	frappe.has_permission("Accounting Dimension", "write", throw=True)

	if frappe.flags.in_test:
		toggle_disabling(doc=doc)
	else:
		frappe.enqueue(toggle_disabling, doc=doc)


def toggle_disabling(doc):
	doc = json.loads(doc)

	if doc.get("disabled"):
		df = {"read_only": 1}
	else:
		df = {"read_only": 0}

	doclist = get_doctypes_with_dimensions()

	for doctype in doclist:
		field = frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": doc.get("fieldname")})
		if field:
			custom_field = frappe.get_doc("Custom Field", field)
			custom_field.update(df)
			custom_field.save()

		frappe.clear_cache(doctype=doctype)


def set_user_permissions_on_dimension_fields(dimension_doc):
	# Only the fields the dimension added: fields a DocType has of its own keep their setting
	doctypes = frappe.get_all("Custom Field", filters={
		"fieldname": dimension_doc.fieldname,
		"dt": ["in", get_doctypes_with_dimensions()],
	}, pluck="dt")

	for doctype in doctypes:
		set_user_permissions_on_dimension_field(doctype, dimension_doc)


def set_user_permissions_on_dimension_field(doctype, dimension_doc):
	# A Property Setter rather than a change to the Custom Field: apps' fixtures that include the field would put
	# their value back on migrate. Without it, the field's own setting applies again.
	delete_property_setter(doctype, "ignore_user_permissions", dimension_doc.fieldname)
	if dimension_doc.apply_user_permissions:
		make_property_setter(
			doctype,
			dimension_doc.fieldname,
			"ignore_user_permissions",
			0,
			"Check",
			validate_fields_for_doctype=False,
		)

	frappe.clear_cache(doctype=doctype)


def get_doctypes_with_dimensions():
	return frappe.get_hooks("accounting_dimension_doctypes")


def get_all_valid_dimension_fields(doctype):
	dimension_fields = get_all_dimension_fields()
	if doctype:
		dimension_fields = [f for f in dimension_fields if frappe.get_meta(doctype).has_field(f)]

	return dimension_fields


def get_all_dimension_fields():
	return ["cost_center", "project"] + get_accounting_dimensions()


def get_accounting_dimensions(as_list=True, cache=True):
	accounting_dimensions = _get_accounting_dimensions(cache=cache)

	if as_list:
		return [d.fieldname for d in accounting_dimensions]
	else:
		return accounting_dimensions


def _get_accounting_dimensions(cache=False):
	def generator():
		return frappe.get_all(
			"Accounting Dimension",
			fields=["label", "fieldname", "disabled", "document_type", "disable_pcv"],
			filters={"disabled": 0},
		)

	if cache:
		return frappe.local_cache("accounting_dimensions", "accounting_dimensions", generator)
	else:
		return generator()


def get_checks_for_pl_and_bs_accounts():
	def generator():
		return frappe.db.sql("""
			SELECT p.name, p.label, p.disabled, p.fieldname, c.default_dimension, c.company, c.mandatory_for_pl, c.mandatory_for_bs
			FROM `tabAccounting Dimension`p ,`tabAccounting Dimension Detail` c
			WHERE p.name = c.parent
		""", as_dict=1)

	return frappe.local_cache("get_checks_for_pl_and_bs_accounts", "", generator)


def get_dimension_with_children(doctype, dimension):
	if isinstance(dimension, list):
		dimension = dimension[0]

	all_dimensions = []
	lft, rgt = frappe.db.get_value(doctype, dimension, ["lft", "rgt"])
	children = frappe.get_all(doctype, filters={"lft": [">=", lft], "rgt": ["<=", rgt]}, order_by="lft")
	all_dimensions += [c.name for c in children]

	return all_dimensions


def get_dimension_filters():
	dimension_filters = frappe.db.sql("""
		SELECT label, fieldname, document_type
		FROM `tabAccounting Dimension`
		WHERE disabled = 0
	""", as_dict=1)

	default_dimensions = frappe.db.sql("""SELECT p.fieldname, c.company, c.default_dimension
		FROM `tabAccounting Dimension Detail` c, `tabAccounting Dimension` p
		WHERE c.parent = p.name""", as_dict=1)

	default_dimensions_map = {}
	for dimension in default_dimensions:
		default_dimensions_map.setdefault(dimension.company, {})
		default_dimensions_map[dimension.company][dimension.fieldname] = dimension.default_dimension

	return dimension_filters, default_dimensions_map


def get_document_dimensions(doctype, name, with_remarks=False, cache=True):
	def generator():
		dimension_fields = get_all_valid_dimension_fields(doctype)
		if with_remarks and frappe.get_meta(doctype).has_field("user_remark"):
			dimension_fields.append("user_remark")

		dimensions = {}
		if dimension_fields:
			dimensions = frappe.db.get_value(doctype, name, dimension_fields, as_dict=True) or {}

		dimensions = frappe._dict({f: v for f, v in dimensions.items() if v})
		return dimensions

	if cache:
		key = (doctype, name, bool(with_remarks))
		return frappe.local_cache("get_document_dimensions", key, generator)
	else:
		return generator()
