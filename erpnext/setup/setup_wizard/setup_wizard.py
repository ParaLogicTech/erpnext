# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe import _

from .operations import company_setup
from .operations import install_fixtures as fixtures


def get_setup_stages(setup_args=None):
	if frappe.db.sql("select name from tabCompany"):
		stages = [
			{
				"status": _("Wrapping up"),
				"fail_msg": _("Failed to login"),
				"tasks": [
					{
						"fn": fin,
						"args": setup_args,
						"fail_msg": _("Failed to login"),
					},
				],
			},
		]
	else:
		stages = [
			{
				"status": _("Installing presets"),
				"fail_msg": _("Failed to install presets"),
				"tasks": [
					{
						"fn": stage_fixtures,
						"args": setup_args,
						"fail_msg": _("Failed to install presets"),
					},
				],
			},
			{
				"status": _("Setting up company"),
				"fail_msg": _("Failed to setup company"),
				"tasks": [
					{
						"fn": setup_company,
						"args": setup_args,
						"fail_msg": _("Failed to setup company"),
					},
				],
			},
			{
				"status": _("Setting defaults"),
				"fail_msg": "Failed to set defaults",
				"tasks": [
					{
						"fn": setup_defaults,
						"args": setup_args,
						"fail_msg": _("Failed to setup defaults"),
					},
					{
						"fn": stage_four,
						"args": setup_args,
						"fail_msg": _("Failed to create website"),
					},
					{
						"fn": set_active_domains,
						"args": setup_args,
						"fail_msg": _("Failed to add Domain"),
					},
				],
			},
			{
				"status": _("Wrapping up"),
				"fail_msg": _("Failed to login"),
				"tasks": [
					{
						"fn": fin,
						"args": setup_args,
						"fail_msg": _("Failed to login"),
					},
				],
			},
		]

	return stages


def stage_fixtures(setup_args):
	fixtures.install(setup_args.get("country"))


def setup_company(setup_args):
	fixtures.install_company(setup_args)


def setup_defaults(setup_args):
	fixtures.install_defaults(frappe._dict(setup_args))


def stage_four(setup_args):
	company_setup.create_website(setup_args)
	company_setup.create_email_digest()
	company_setup.create_logo(setup_args)


def fin(setup_args):
	frappe.local.message_log = []
	login_as_first_user(setup_args)


def login_as_first_user(setup_args):
	if setup_args.get("email") and hasattr(frappe.local, "login_manager"):
		frappe.local.login_manager.login_as(setup_args.get("email"))


# Only for programmatical use
def setup_complete(setup_args=None):
	stage_fixtures(setup_args)
	setup_company(setup_args)
	setup_defaults(setup_args)
	stage_four(setup_args)
	fin(setup_args)


def set_active_domains(setup_args):
	domain_settings = frappe.get_single("Domain Settings")
	domain_settings.set_active_domains(setup_args.get("domains"))
