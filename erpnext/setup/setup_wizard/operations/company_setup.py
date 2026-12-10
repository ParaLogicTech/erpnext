# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe

from .default_website import website_maker


def create_email_digest():
	from frappe.utils.user import get_system_managers
	system_managers = get_system_managers()
	if not system_managers:
		return

	companies = frappe.db.sql_list("select name FROM `tabCompany`")
	for company in companies:
		if not frappe.db.exists("Email Digest", "Default Weekly Digest - " + company):
			edigest = frappe.get_doc({
				"doctype": "Email Digest",
				"name": "Default Weekly Digest - " + company,
				"company": company,
				"frequency": "Weekly",
				"recipient_list": "\n".join(system_managers),
			})

			for df in edigest.meta.get("fields", {"fieldtype": "Check"}):
				if df.fieldname != "enabled":
					edigest.set(df.fieldname, 1)

			edigest.insert()

	# scheduler errors digest
	if companies and not frappe.db.exists("Email Digest", "Scheduler Errors"):
		edigest = frappe.new_doc("Email Digest")
		edigest.update({
			"name": "Scheduler Errors",
			"company": companies[0],
			"frequency": "Daily",
			"recipient_list": "\n".join(system_managers),
			"scheduler_errors": 1,
		})
		edigest.insert()


def create_logo(args):
	if args.get("attach_logo"):
		attach_logo = args.get("attach_logo").split(",")
		if len(attach_logo) == 3:
			filename, _filetype, _content = attach_logo
			file = frappe.get_doc({
				"doctype": "File",
				"file_name": filename,
				"attached_to_doctype": "Website Settings",
				"attached_to_name": "Website Settings",
				"decode": True})
			file.save()
			fileurl = file.file_url
			frappe.db.set_value("Website Settings", "Website Settings", "brand_html",
				"<img src='{0}' style='max-width: 40px; max-height: 25px;'> {1}".format(fileurl, args.get("company_name")))


def create_website(args):
	website_maker(args)
