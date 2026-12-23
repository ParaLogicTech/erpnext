# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt"


import frappe
from frappe.utils import cint


def boot_session(bootinfo):
	"""boot session - send website info if guest"""
	if frappe.session["user"] != "Guest":
		update_page_info(bootinfo)

		load_country_and_currency(bootinfo)
		bootinfo.sysdefaults.territory = frappe.db.get_single_value("Selling Settings", "territory")
		bootinfo.sysdefaults.customer_group = frappe.db.get_single_value("Selling Settings", "customer_group")
		bootinfo.sysdefaults.allow_stale = cint(frappe.db.get_single_value("Accounts Settings", "allow_stale"))
		bootinfo.sysdefaults.allow_cost_center_in_entry_of_bs_account = cint(
			frappe.db.get_single_value("Accounts Settings", "allow_cost_center_in_entry_of_bs_account"))
		bootinfo.sysdefaults.quotation_valid_till = cint(frappe.db.get_single_value("Selling Settings", "default_valid_till"))
		bootinfo.sysdefaults.default_stock_uom = frappe.db.get_single_value("Stock Settings", "stock_uom")

		# if no company, show a dialog box to create a new company
		bootinfo.customer_count = frappe.db.sql("""SELECT count(*) FROM `tabCustomer`""")[0][0]
		if not bootinfo.customer_count:
			bootinfo.setup_complete = (frappe.db.sql("SELECT `name` FROM `tabCompany` LIMIT 1") and "Yes") or "No"

		bootinfo.docs += frappe.db.sql("""
			select
				name, default_currency, cost_center, default_selling_terms, default_buying_terms,
				default_letter_head, default_bank_account, enable_perpetual_inventory, country
			from `tabCompany`
		""", as_dict=1, update={"doctype": ":Company"})

		bootinfo.docs += frappe.db.sql("""
			select
				name, series_pay, series_receive, series_internal_transfer, reference_no_mandatory
			from `tabMode of Payment`
		""", as_dict=1, update={"doctype": ":Mode of Payment"})

		bootinfo.docs += frappe.db.sql("""
			select name, indicator_color
			from `tabItem Movement Class`
		""", as_dict=1, update={"doctype": ":Item Movement Class"})

		update_accounting_dimensions(bootinfo)
		update_party_type_details(bootinfo)
		update_price_list_rate_restriction(bootinfo)


def load_country_and_currency(bootinfo):
	country = frappe.db.get_default("country")
	if country and frappe.db.exists("Country", country):
		bootinfo.docs += [frappe.get_doc("Country", country)]

	bootinfo.docs += frappe.db.sql("""
		select name, fraction, fraction_units, number_format, smallest_currency_fraction_value, symbol
		from tabCurrency
		where enabled = 1
	""", as_dict=1, update={"doctype": ":Currency"})


def update_party_type_details(bootinfo):
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_valid_payment_reference_doctypes
	from erpnext.accounts.utils import get_advance_against_voucher_types

	party_account_types = frappe.db.sql("select name, ifnull(account_type, '') from `tabParty Type`")
	bootinfo.party_account_types = frappe._dict(party_account_types)

	bootinfo.valid_payment_reference_doctypes = {}
	for party_type in bootinfo.party_account_types.keys():
		bootinfo.valid_payment_reference_doctypes[party_type] = get_valid_payment_reference_doctypes(party_type)

	bootinfo.advance_against_voucher_types = get_advance_against_voucher_types()


def update_price_list_rate_restriction(bootinfo):
	selling_settings = frappe.get_single("Selling Settings")
	bootinfo.restrict_price_list_rate = cint(selling_settings.restrict_price_list_rate)

	if bootinfo.restrict_price_list_rate:
		for override in selling_settings.restrict_price_list_rate_overrides:
			if override.role and override.role in frappe.get_roles():
				bootinfo.restrict_price_list_rate_overriden = 1
				break


def update_accounting_dimensions(bootinfo):
	from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_dimension_filters

	bootinfo.accounting_dimensions, bootinfo.default_accounting_dimensions = get_dimension_filters()


def update_page_info(bootinfo):
	bootinfo.page_info.update({
		"Chart of Accounts": {
			"title": "Chart of Accounts",
			"route": "Tree/Account",
		},
		"Chart of Cost Centers": {
			"title": "Chart of Cost Centers",
			"route": "Tree/Cost Center",
		},
		"Item Group Tree": {
			"title": "Item Group Tree",
			"route": "Tree/Item Group",
		},
		"Customer Group Tree": {
			"title": "Customer Group Tree",
			"route": "Tree/Customer Group",
		},
		"Supplier Group Tree": {
			"title": "Supplier Group Tree",
			"route": "Tree/Supplier Group",
		},
		"Territory Tree": {
			"title": "Territory Tree",
			"route": "Tree/Territory",
		},
		"Warehouse Tree": {
			"title": "Warehouse Tree",
			"route": "Tree/Warehouse",
		},
		"Department Tree": {
			"title": "Department Tree",
			"route": "Tree/Department",
		},
		"Location Tree": {
			"title": "Department Tree",
			"route": "Tree/Location",
		},
	})
