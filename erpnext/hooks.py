from frappe import _

app_name = "erpnext"
app_title = "ERPNext"
app_publisher = "Frappe Technologies Pvt. Ltd."
app_description = """ERP made simple"""
app_icon = "fa fa-th"
app_color = "#e74c3c"
app_email = "info@erpnext.com"
app_license = "GNU General Public License (v3)"
source_link = "https://github.com/frappe/erpnext"
app_logo_url = "/assets/erpnext/images/erpnext-logo.svg"
required_apps = [
	"payments",
	"ParaLogicTech/crm",
]
develop_version = "15.x.x-develop"

# Whitelisted methods are for desk users; mark any a website user needs with @frappe.whitelist(allow_website=True)
desk_only_whitelist = True

app_include_js = "erpnext.bundle.js"
app_include_css = "erpnext.bundle.css"

email_css = "email_erpnext.bundle.css"

doctype_js = {
	"Communication": "overrides/communication_hooks.js",
	"Event": "overrides/event_hooks.js",

	"Sales Person": "overrides/sales_person/sales_person_hooks.js",
	"Territory": "overrides/territory/territory_hooks.js",
	"Lead": "overrides/lead/lead_hooks.js",
	"Opportunity": "overrides/opportunity/opportunity_hooks.js",
	"Appointment Type": "overrides/appointment_type/appointment_type_hooks.js",
	"Appointment": "overrides/appointment/appointment_hooks.js",
	"Customer Feedback": "overrides/customer_feedback/customer_feedback_hooks.js",
}

doctype_list_js = {
	"Appointment": "overrides/appointment/appointment_list_hooks.js",
	"Opportunity": "overrides/opportunity/opportunity_list_hooks.js",
	"Customer Feedback": "overrides/customer_feedback/customer_feedback_list_hooks.js",
}

doctype_tree_js = {
	"Sales Person": "overrides/sales_person/sales_person_tree_hooks.js",
}

override_doctype_class = {
	"Sales Person": "erpnext.overrides.sales_person.sales_person_hooks.SalesPersonERP",
	"Territory": "erpnext.overrides.territory.territory_hooks.TerritoryERP",
	"Lead": "erpnext.overrides.lead.lead_hooks.LeadERP",
	"Opportunity": "erpnext.overrides.opportunity.opportunity_hooks.OpportunityERP",
	"Appointment Type": "erpnext.overrides.appointment_type.appointment_type_hooks.AppointmentTypeERP",
	"Appointment": "erpnext.overrides.appointment.appointment_hooks.AppointmentERP",
	"Customer Feedback": "erpnext.overrides.customer_feedback.customer_feedback_hooks.CustomerFeedbackERP",
}

override_doctype_dashboards = {
	"Sales Person": "erpnext.overrides.sales_person.sales_person_hooks.override_sales_person_dashboard",
	"Lead": "erpnext.overrides.lead.lead_hooks.override_lead_dashboard",
	"Opportunity": "erpnext.overrides.opportunity.opportunity_hooks.override_opportunity_dashboard",
	"Appointment": "erpnext.overrides.appointment.appointment_hooks.override_appointment_dashboard",
	"Campaign": "erpnext.overrides.campaign.campaign_hooks.override_campaign_dashboard",
	"User": "erpnext.overrides.user.user_hooks.override_user_dashboard",
}

fixtures = [
	{
		"doctype": "Custom Field",
		"filters": {
			"name": ["in", [
				"Sales Person-employee",
				"Sales Person-employee_name",
				"Sales Person-cb_employee",
				"Sales Person-branch",
				"Sales Person-department",
				"Sales Person-designation",
				"Sales Person-sales_commission_category",
				"Sales Person-targets_section",
				"Sales Person-targets",

				"Territory-targets_section",
				"Territory-targets",

				"Campaign-voucher_code_required",
				"Campaign-voucher_code_regex",
				"Campaign-validate_duplicate_voucher_code",
				"Campaign-claim_customer",
				"Campaign-claim_customer_name",

				"Lead-customer",

				"Opportunity-company",
				"Opportunity-maintenance_schedule",
				"Opportunity-maintenance_schedule_row",
				"Opportunity-applies_to_variant_of",
				"Opportunity-applies_to_variant_of_name",
				"Opportunity-applies_to_serial_no",
				"Opportunity-applies_to_item",
				"Opportunity-applies_to_item_brand",
				"Opportunity-applies_to_item_name",

				"Opportunity-sec_service_template",
				"Opportunity-service_templates",

				"Opportunity Item-item_code",
				"Opportunity Item-uom",
				"Opportunity Item-item_group",
				"Opportunity Item-brand",

				"Appointment Type-sec_company",
				"Appointment Type-company",
				"Appointment Type-company_cb_1",
				"Appointment Type-branch",
				"Appointment Type-holiday_list",

				"Appointment-company",
				"Appointment-branch",
				"Appointment-sales_order",
				"Appointment-applies_to_variant_of",
				"Appointment-applies_to_variant_of_name",
				"Appointment-applies_to_serial_no",
				"Appointment-applies_to_item",
				"Appointment-applies_to_item_name",

				"Appointment-column_break_ezcc",
				"Appointment-coupon_code",

				"Appointment-sec_service_template",
				"Appointment-service_templates",

				"Customer Feedback-branch",
				"Customer Feedback-project",
				"Customer Feedback-applies_to_variant_of",
				"Customer Feedback-applies_to_variant_of_name",
				"Customer Feedback-applies_to_serial_no",
				"Customer Feedback-applies_to_item",
				"Customer Feedback-applies_to_item_name",
			]],
		},
	},
]

welcome_email = "erpnext.setup.utils.welcome_email"

# setup wizard
setup_wizard_requires = "assets/erpnext/js/setup_wizard.js"
setup_wizard_stages = "erpnext.setup.setup_wizard.setup_wizard.get_setup_stages"

before_install = "erpnext.setup.install.check_setup_wizard_not_completed"
after_install = "erpnext.setup.install.after_install"

boot_session = "erpnext.startup.boot.boot_session"
notification_config = "erpnext.startup.notifications.get_notification_config"
leaderboards = "erpnext.startup.leaderboard.get_leaderboards"

treeviews = [
	"Account",
	"Cost Center",
	"Warehouse",
	"Item Group",
	"Customer Group",
	"Department",
	"Quality Procedure",
	"Location",
	"Service Template Category",
	"Supplier Group",
]

email_append_to = ["Job Applicant", "Issue"]

calendars = ["Task", "Work Order", "Leave Application", "Sales Order", "Holiday List"]

domains = {
	"Distribution": "erpnext.domains.distribution",
	"Manufacturing": "erpnext.domains.manufacturing",
	"Retail": "erpnext.domains.retail",
	"Services": "erpnext.domains.services",
}

website_context = {
	"favicon": 	"/assets/erpnext/images/erpnext-favicon.svg",
	"splash_image": "/assets/erpnext/images/erpnext-logo.svg",
}

before_tests = "erpnext.setup.utils.before_tests"

# Valuation fields are on VALUATION_PERMLEVEL (erpnext.permissions). Register the parent DocType: child tables use
# its permissions
additional_doctype_permissions = {
	"Stock Entry": "erpnext.permissions.get_valuation_permissions",
	"Stock Reconciliation": "erpnext.permissions.get_valuation_permissions",
	"Stock Ledger Entry": "erpnext.permissions.get_valuation_permissions",
	"Bin": "erpnext.permissions.get_valuation_permissions",
	"Item": "erpnext.permissions.get_level_1_valuation_permissions",
	"Sales Order": "erpnext.permissions.get_valuation_permissions",
	"Quotation": "erpnext.permissions.get_valuation_permissions",
	"Project": "erpnext.permissions.get_level_1_valuation_permissions",
}

standard_queries = {
	"Customer": "erpnext.controllers.queries.customer_query",
}

doc_events = {
	"User": {
		"after_insert": "frappe.contacts.doctype.contact.contact.update_contact",
		"validate": "erpnext.hr.doctype.employee.employee.validate_employee_role",
		"on_update": ["erpnext.hr.doctype.employee.employee.update_user_permissions"],
	},
	"Sales Invoice": {
		"on_submit": ["erpnext.regional.create_transaction_log", "erpnext.regional.italy.utils.sales_invoice_on_submit"],
		"on_cancel": "erpnext.regional.italy.utils.sales_invoice_on_cancel",
		"on_trash": "erpnext.regional.check_deletion_permission",
	},
	"Purchase Invoice": {
		"validate": "erpnext.regional.india.utils.update_grand_total_for_rcm",
	},
	"Payment Entry": {
		"on_submit": ["erpnext.regional.create_transaction_log"],
		"on_trash": "erpnext.regional.check_deletion_permission",
	},
	"Address": {
		"validate": ["erpnext.regional.india.utils.validate_gstin_for_india", "erpnext.regional.italy.utils.set_state_code", "erpnext.regional.india.utils.update_gst_category"],
	},
	("Sales Invoice", "Sales Order", "Delivery Note", "Purchase Invoice", "Purchase Order", "Purchase Receipt"): {
		"validate": ["erpnext.regional.india.utils.set_place_of_supply"],
	},
	"Contact": {
		"on_trash": "erpnext.support.doctype.issue.issue.update_issue",
	},
}

naming_series_variables = {
	"FY": "erpnext.accounts.utils.parse_naming_series_variable",
	"CO": "erpnext.accounts.utils.parse_naming_series_variable",
	"BR": "erpnext.accounts.utils.parse_naming_series_variable",
}

scheduler_events = {
	"cron": {
		"0/15 * * * *": [
			"erpnext.maintenance.doctype.maintenance_schedule.maintenance_schedule.send_maintenance_schedule_reminder_notifications",
			"erpnext.selling.doctype.quotation.quotation.send_quotation_reminder_notifications",
		],
	},
	"hourly": [
		"erpnext.hr.doctype.daily_work_summary_group.daily_work_summary_group.trigger_emails",
		"erpnext.accounts.doctype.subscription.subscription.process_all",
		"erpnext.hr.doctype.shift_type.shift_type.process_auto_attendance_for_all_shifts",
		"erpnext.support.doctype.issue.issue.set_service_level_agreement_variance",
		"erpnext.selling.doctype.customer.customer.send_customer_birthday_notifications",
	],
	"daily": [
		"erpnext.stock.reorder_item.reorder_item",
		"erpnext.support.doctype.issue.issue.auto_close_tickets",
		"erpnext.controllers.transaction_controller.set_invoice_as_overdue",
		"erpnext.accounts.doctype.fiscal_year.fiscal_year.auto_create_fiscal_year",
		"erpnext.hr.doctype.employee.employee.send_employee_birthday_notification",
		"erpnext.hr.doctype.employee.employee.send_employee_anniversary_notification",
		"erpnext.projects.doctype.task.task.set_tasks_as_overdue",
		"erpnext.hr.doctype.daily_work_summary_group.daily_work_summary_group.send_summary",
		"erpnext.stock.doctype.serial_no.serial_no.update_warranty_status",
		"erpnext.buying.doctype.supplier_scorecard.supplier_scorecard.refresh_scorecards",
		"erpnext.setup.doctype.company.company.cache_companies_monthly_sales_history",
		"erpnext.assets.doctype.asset.asset.update_maintenance_status",
		"erpnext.assets.doctype.asset.asset.make_post_gl_entry",
		"erpnext.quality_management.doctype.quality_review.quality_review.review",
		"erpnext.support.doctype.service_level_agreement.service_level_agreement.check_agreement_status",
		"erpnext.selling.doctype.quotation.quotation.set_expired_status",
		"erpnext.maintenance.doctype.maintenance_schedule.maintenance_schedule.trigger_maintenance_schedule_opportunities",
		"erpnext.projects.doctype.service_warranty.service_warranty.set_warranty_service_expired",
	],
	"daily_long": [
		"erpnext.setup.doctype.email_digest.email_digest.send",
		"erpnext.manufacturing.doctype.bom_update_tool.bom_update_tool.update_latest_price_in_all_boms",
		"erpnext.hr.doctype.leave_ledger_entry.leave_ledger_entry.process_expired_allocation",
		"erpnext.hr.doctype.leave_encashment.leave_encashment.generate_leave_encashment",
		"erpnext.maintenance.doctype.maintenance_schedule.maintenance_schedule.auto_schedule_next_service_templates",
		"erpnext.assets.doctype.asset.depreciation.post_depreciation_entries",
		"erpnext.hr.doctype.employee_transfer.employee_transfer.process_future_and_temporary_transfers",
	],
	"monthly_long": [
		"erpnext.accounts.deferred_revenue.convert_deferred_revenue_to_income",
		"erpnext.accounts.deferred_revenue.convert_deferred_expense_to_expense",
		"erpnext.hr.utils.allocate_earned_leaves",
	],
}

get_translated_dict = {
	("doctype", "Global Defaults"): "frappe.geo.country_info.get_translated_dict",
}

get_site_info = "erpnext.utilities.get_site_info"

get_customer_feedback_contact_details = [
	"erpnext.overrides.customer_feedback.customer_feedback_hooks.get_customer_feedback_contact_details_hook",
]

get_primary_contact = "erpnext.accounts.party.get_primary_contact_hook"
get_primary_address = "erpnext.accounts.party.get_primary_address_hook"

update_reschedule_appointment_mapper = [
	"erpnext.overrides.appointment.appointment_hooks.update_reschedule_mapper",
]

update_appointment_from_opportunity_mapper = [
	"erpnext.overrides.opportunity.opportunity_hooks.update_appointment_mapper",
]

exchange_rate_providers = {
	"Frankfurter": "erpnext.erpnext_integrations.frankfurter_integration.get_exchange_rate_from_frankfurter",
}

jinja = {
	"methods": [
		"erpnext.stock.utils.format_item_name",
		"erpnext.get_default_company",
		"erpnext.get_default_branch",
		"erpnext.get_company_address_doc",
		"erpnext.accounts.utils.format_account",
		"erpnext.accounts.utils.format_cost_center",
	],
}

regional_overrides = {
	"France": {
		"erpnext.tests.test_regional.test_method": "erpnext.regional.france.utils.test_method",
	},
	"India": {
		"erpnext.tests.test_regional.test_method": "erpnext.regional.india.utils.test_method",
		"erpnext.controllers.taxes_and_totals.get_itemised_tax_breakup_header": "erpnext.regional.india.utils.get_itemised_tax_breakup_header",
		"erpnext.controllers.taxes_and_totals.get_itemised_tax_breakup_data": "erpnext.regional.india.utils.get_itemised_tax_breakup_data",
		"erpnext.accounts.party.get_regional_address_details": "erpnext.regional.india.utils.get_regional_address_details",
		"erpnext.hr.utils.calculate_annual_eligible_hra_exemption": "erpnext.regional.india.utils.calculate_annual_eligible_hra_exemption",
		"erpnext.hr.utils.calculate_hra_exemption_for_period": "erpnext.regional.india.utils.calculate_hra_exemption_for_period",
		"erpnext.accounts.doctype.purchase_invoice.purchase_invoice.make_regional_gl_entries": "erpnext.regional.india.utils.make_regional_gl_entries",
	},
	"Italy": {
		"erpnext.controllers.taxes_and_totals.update_itemised_tax_data": "erpnext.regional.italy.utils.update_itemised_tax_data",
		"erpnext.controllers.accounts_controller.validate_regional": "erpnext.regional.italy.utils.sales_invoice_validate",
	},
}

advance_against_voucher_types = ["Sales Order", "Purchase Order", "Proforma Invoice", "Employee Advance"]

accounting_dimension_doctypes = [
	"GL Entry",

	"Sales Invoice", "Sales Invoice Item",
	"Purchase Invoice", "Purchase Invoice Item",

	"POS Profile",
	"Opening Invoice Creation Tool", "Opening Invoice Creation Tool Item",

	"Delivery Note", "Delivery Note Item",
	"Purchase Receipt", "Purchase Receipt Item",
	"Sales Taxes and Charges", "Purchase Taxes and Charges",

	"Journal Entry", "Journal Entry Account",
	"Expense Entry", "Expense Entry Detail",
	"Payment Entry", "Payment Entry Deduction", "Advance Taxes and Charges",
	"Payment Request",

	"Stock Entry", "Stock Entry Detail",
	"Packing Slip", "Packing Slip Item", "Packing Slip Packaging Material",
	"Stock Reconciliation", "Stock Reconciliation Item",
	"Landed Cost Voucher", "Landed Cost Taxes and Charges",

	"Service Warranty",
	"Expense Claim", "Expense Claim Detail", "Expense Taxes and Charges",

	"Bank Deposit Tool", "Bank Deposit Adjustment",
	"Payment Reconciliation",

	"Loyalty Program", "Shipping Rule",
	"Asset", "Asset Value Adjustment",
	"Budget",
	"Payroll Entry",
	"Travel Request",
	"Subscription", "Subscription Plan",
]

# Fields website users may set through create_quotation
website_user_quotation_fields = ["transaction_type", "branch", "applies_to_item", "applies_to_serial_no"]

# ERPNext doctypes for Global Search
global_search_doctypes = {
	"Default": [
		{"doctype": "Customer", "index": 0},
		{"doctype": "Supplier", "index": 1},
		{"doctype": "Item", "index": 2},
		{"doctype": "Warehouse", "index": 3},
		{"doctype": "Account", "index": 4},
		{"doctype": "Employee", "index": 5},
		{"doctype": "BOM", "index": 6},
		{"doctype": "Sales Invoice", "index": 7},
		{"doctype": "Sales Order", "index": 8},
		{"doctype": "Quotation", "index": 9},
		{"doctype": "Work Order", "index": 10},
		{"doctype": "Purchase Receipt", "index": 11},
		{"doctype": "Purchase Invoice", "index": 12},
		{"doctype": "Delivery Note", "index": 13},
		{"doctype": "Stock Entry", "index": 14},
		{"doctype": "Material Request", "index": 15},
		{"doctype": "Delivery Trip", "index": 16},
		{"doctype": "Pick List", "index": 17},
		{"doctype": "Salary Slip", "index": 18},
		{"doctype": "Leave Application", "index": 19},
		{"doctype": "Expense Claim", "index": 20},
		{"doctype": "Payment Entry", "index": 21},
		{"doctype": "Purchase Taxes and Charges Template", "index": 22},
		{"doctype": "Sales Taxes and Charges", "index": 23},
		{"doctype": "Asset", "index": 24},
		{"doctype": "Project", "index": 25},
		{"doctype": "Task", "index": 26},
		{"doctype": "Timesheet", "index": 27},
		{"doctype": "Issue", "index": 28},
		{"doctype": "Serial No", "index": 29},
		{"doctype": "Batch", "index": 30},
		{"doctype": "Branch", "index": 31},
		{"doctype": "Department", "index": 32},
		{"doctype": "Employee Grade", "index": 33},
		{"doctype": "Designation", "index": 34},
		{"doctype": "Job Opening", "index": 35},
		{"doctype": "Job Applicant", "index": 36},
		{"doctype": "Job Offer", "index": 37},
		{"doctype": "Salary Structure Assignment", "index": 38},
		{"doctype": "Appraisal", "index": 39},
		{"doctype": "Loan", "index": 40},
		{"doctype": "Maintenance Schedule", "index": 41},
		{"doctype": "Maintenance Visit", "index": 42},
		{"doctype": "Warranty Claim", "index": 43},
	],
}
